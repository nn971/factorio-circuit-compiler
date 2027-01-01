"""Autonomous worker control, dispatch, completion reporting and additive completion bus.

The design separates two clock disciplines that the current physical Event lowerer cannot
mix inside one module:

* :func:`build_worker_cell` and :func:`build_worker_dispatcher` are periodic Level modules.
  They own the four-phase dispatch/capture transport, the recipe identity, the requester
  setpoint and the local stop/rearm interlock.
* :func:`build_completion_reporters` and :func:`build_completion_bus` are Event modules.
  They turn each native machine finish pulse into a tagged additive recipe report and keep
  lossless per-worker and shared cumulative totals.

The periodic cell reads only the *Level* cumulative completion vector exported by the bus.
The Event reporter reads only the *Level* recipe identity exported by the cell.  Consumers
wire those open-vector ports together; no scalar signal-lane assumptions cross the module
boundary.

Accounting uses Signal lanes plus one explicit scalar derivation:

* the captured job vector has one recipe lane whose count is the assignment craft count;
* the recipe identity is ``job - (job - 1).positive()``. For a lane count ``n >= 1`` the
  positive remainder keeps ``n - 1``, so the difference is exactly one; zero lanes stay zero;
* the reporter emits ``identity * finished`` for every native finish occurrence;
* the bus accumulates that report in the same recipe lane;
* remaining work is ``(job - (completed - baseline)).positive()``;
* the pool derives ``remaining_count`` from that open vector with a single ``each + 0``
  arithmetic stage, the one general Factorio operation that sums all vector lanes into one
  scalar signal.

No per-worker product table and no transmitted ingredient vector are required. The worker
reads the configured assembler's sanitized ingredient readback, which with ``read_contents``
enabled is the per-craft recipe vector plus the actual machine contents. The worker latches
the per-craft vector once after recipe settle and meters the requester with

```text
contents = ingredients_readback - per_craft
demand   = (per_craft * remaining_count - contents).positive()
```

The feeder is enabled only while that deficit is positive. Material already in the machine
therefore counts against the remaining batch, in-transit extra deliveries are left in the
requester for trash handling rather than pulled into the machine, and the machine cannot
retain hidden surplus ingredients at the target.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from factorio_circuit import Circuit, OutputMaterializationPolicy, SignalId, SignalsExpr
from factorio_circuit.protocols import capture_packet, first_ready, hold_grant
from factorio_circuit.synthesis.placement import PlacementOptions

DEFAULT_SETTLE_STEPS: int = 4
DEFAULT_DRAIN_STEPS: int = 8

#: Measured placement settings for the standalone worker cell. The clean/rearm state machine is
#: dense enough that the default annealed packing attempt can spend unbounded time in relay
#: negotiation; this more conservative fill keeps compilation deterministic and bounded while
#: preserving the compiled circuit semantics. Benchmark generators that compile the cell directly
#: use the same setting so costs and acceptance evidence match.
WORKER_CELL_PLACEMENT: PlacementOptions = PlacementOptions(
    iterations=2048,
    restarts=1,
    target_fill=0.70,
)

#: Two unrelated one-tick Event sources can activate on adjacent ticks; their additive merge
#: therefore advertises a one-tick minimum separation. The completion bus preserves that
#: contract instead of assuming a worker's single-machine spacing.
COMPLETION_BUS_SUPPORTED_MIN_SEPARATION: int = 1

_BUSY: SignalId = SignalId("virtual", "signal-B")
_TIMER: SignalId = SignalId("virtual", "signal-T")
_QUIET: SignalId = SignalId("virtual", "signal-Q")
_CLEANUP: SignalId = SignalId("virtual", "signal-C")
_LATCH: SignalId = SignalId("virtual", "signal-L")
_CLEAN_SEEN: SignalId = SignalId("virtual", "signal-K")
_EMPTY: tuple[tuple[SignalId, int], ...] = ()


def _positive(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("worker timing and window parameters must be positive integers")
    return value


def build_worker_cell(
    *,
    settle_steps: int = DEFAULT_SETTLE_STEPS,
    drain_steps: int = DEFAULT_DRAIN_STEPS,
    name: str = "worker_cell",
) -> Circuit:
    """Build one anonymous worker control cell with explicit Level ports.

    Logical ports:

    ``selected`` input
        One-hot transport selection. Together with ``valid`` this is exactly the capture
        condition from :func:`factorio_circuit.protocols.capture_packet`.
    ``job`` input
        Sparse recipe vector. Its single nonzero lane carries the assigned craft count.
    ``valid`` input
        Stable offer flag held through capture and release.
    ``completed`` input
        Cumulative additive recipe report vector from this worker's completion bus.
    ``ingredients`` input
        Assembler sanitized readback (per-craft recipe vector plus machine contents when
        the assembler is configured with ``read_contents``).
    ``working`` input
        Assembler working Level.
    ``feeder_contents`` input
        Requester-to-assembler inserter hand contents (Level, RED, hold mode). A held old
        ingredient can still be dropped after the feeder's enable is withdrawn, so cleanup
        waits for this vector to clear before clearing the recipe and latching.
    ``remaining_count`` input
        Scalar sum of the ``remaining_work`` vector, derived outside the cell by one
        ``each + 0`` arithmetic stage.

    ``accepted`` output
        Held receipt for exactly one capture, cleared only after selection and valid fall.
    ``ready`` output
        Local slot can capture a new job and the previous receipt was released.
    ``recipe`` output
        Normalized one-hot recipe identity driven to the assembler.
    ``enable`` output
        Assembler machine enable. It is low during recipe settling and after completion.
    ``feeder_enable`` output
        Requester-to-machine feeder enable. It is withdrawn as soon as work remains zero, so
        the machine can drain only material already in the requester/machine/inserter path
        before the worker is declared idle.
    ``demand`` output
        Exact remaining ingredient deficit after subtracting actual machine contents.
    ``remaining_work`` output
        Open recipe-lane vector of remaining crafts (the source for ``remaining_count``).
    """

    settle_steps = _positive(settle_steps)
    drain_steps = _positive(drain_steps)

    circuit = Circuit(name)
    selected = circuit.input("selected")
    job = circuit.signals("job")
    valid = circuit.input("valid")
    completed = circuit.signals("completed")
    ingredients = circuit.signals("ingredients")
    working = circuit.input("working")
    feeder_contents = circuit.signals("feeder_contents")
    remaining_count = circuit.input("remaining_count")

    busy = circuit.freeze("busy")
    timer = circuit.freeze("timer")
    quiet = circuit.freeze("quiet")
    baseline = circuit.freeze("baseline")
    recipe_ingredients = circuit.freeze("recipe_ingredients")
    trusted_recipe = circuit.freeze("trusted_recipe")
    cleanup = circuit.freeze("cleanup")
    latch = circuit.freeze("latch")
    clean_seen = circuit.freeze("clean_seen")

    # Reject zero, empty and non-positive offers at the worker boundary as well as at the
    # controller: an invalid job must not even produce a capture receipt.
    capture_selected = (selected != 0) & job.positive().any()
    packet = capture_packet(circuit, capture_selected, [(job, valid)])
    ack = packet.acknowledged
    stored = packet.fields[0]
    take = capture_selected & (valid != 0) & (ack == 0)

    busy_on = busy.sample().signal(_BUSY) != 0
    timer_signal = timer.sample().signal(_TIMER)
    quiet_signal = quiet.sample().signal(_QUIET)
    per_craft = recipe_ingredients.sample()
    trusted = trusted_recipe.sample()
    cleanup_value = cleanup.sample().signal(_CLEANUP)
    cleanup_on = cleanup_value != 0
    # Cleanup register encoding: 0 normal, 1 switch cleanup (old recipe still commanded),
    # 2 autonomously cleared and awaiting a clean re-latch, 3 switch evacuation (recipe cleared).
    recipe_cleared = cleanup_value > 1
    autonomous_clear = cleanup_value == 2
    latch_on = latch.sample().signal(_LATCH) != 0
    clean_seen_on = clean_seen.sample().signal(_CLEAN_SEEN) != 0

    # Normalize every populated recipe lane to exactly one. ``positive()`` preserves the
    # original count, so subtract the positive ``count - 1`` remainder: a lane with count
    # n >= 1 becomes n - (n - 1) = 1 and an absent lane stays absent.
    identity = stored - (stored - 1).positive()
    offered_identity = job - (job - 1).positive()
    offered_different = (offered_identity - trusted).any()
    trusted_any = trusted.any()
    remaining = (stored - (completed - baseline.sample())).positive()
    remaining_any = remaining.any()
    settled = timer_signal <= 0
    contents = ingredients - per_craft
    contents_any = contents.any()
    feeder_hand_empty = feeder_contents.any().logical_not()
    # A complete old-recipe set means another old craft can start while the machine is enabled.
    # Otherwise only a partial residual (or output product) remains, which cannot start a craft;
    # clearing the recipe lets Factorio move that material to the output path instead of
    # requiring missing ingredients to complete it.
    can_start_another_craft = (per_craft - contents).positive().any().logical_not()

    # A new recipe must not inherit the previous recipe's ingredients or products. Keep the
    # trusted recipe and ingredient vectors through cleanup. Full old-recipe sets may craft as
    # correctly attributed extras; a partial residual cannot craft and is never topped up from
    # outside. Instead, once no complete old-recipe set can start and no craft is in progress,
    # the cell clears the machine recipe. Factorio returns the residual input material to the
    # output path/provider on the recipe change, and the assembler's ingredient readback becomes
    # content-only while no recipe is set. This escapes cleanup ingredient dependencies: a
    # missing old ingredient can never hold the worker indefinitely.
    residual_present = contents_any | feeder_contents.any()
    need_clean = take & trusted_any & offered_different & residual_present
    # An autonomous evacuation leaves the cleanup register at value 2 with the recipe command
    # empty. Even a repeated recipe then needs a fresh clean latch: the ingredient readback is
    # content-only while no recipe is set.
    need_latch = trusted_any.logical_not() | offered_different | autonomous_clear
    evacuate_trigger = (
        busy_on
        & cleanup_on
        & settled
        & recipe_cleared.logical_not()
        & (working == 0)
        & feeder_hand_empty
        & contents_any
        & can_start_another_craft.logical_not()
    )
    clean_condition_old = (
        busy_on
        & cleanup_on
        & recipe_cleared.logical_not()
        & settled
        & contents_any.logical_not()
        & (working == 0)
        & feeder_hand_empty
    )
    clean_condition_evacuated = (
        busy_on
        & cleanup_on
        & recipe_cleared
        & settled
        & ingredients.any().logical_not()
        & (working == 0)
        & feeder_hand_empty
    )
    clean_condition = clean_condition_old | clean_condition_evacuated
    clean_done = clean_condition & clean_seen_on
    latch_start = (take & need_latch & need_clean.logical_not()) | clean_done
    latch_done = busy_on & (timer_signal == 1) & latch_on & cleanup_on.logical_not()
    settle_start = (take & need_clean.logical_not()) | clean_done

    idle = busy_on & settled & remaining_any.logical_not() & (working == 0)
    work = busy_on & settled & (remaining_any | (working != 0))
    drain_done = idle & (quiet_signal == 1)
    # After the finite drain a worker that still holds residual material evacuates it without
    # waiting for another offer. Clearing the recipe needs the feeder hand empty so an item
    # already picked up cannot cross the recipe boundary. The recipe stays cleared through the
    # clean observations and the rearmed interval; the next offer, even a repeated recipe, then
    # commands the recipe and latches a fresh per-craft vector after its clean settle.
    autonomous_evac = drain_done & (cleanup_value == 0) & contents_any & feeder_hand_empty
    clear_busy_fast = drain_done & (cleanup_value == 0) & residual_present.logical_not()
    # ``latch`` is set by clean_done and cannot commit while the recipe is cleared. A worker that
    # cleanly evacuated with cleanup value 2 therefore has latch_on together with
    # autonomous_clear; that shallow registered condition releases busy and drops the stale
    # per-craft vector without lengthening the state timing path.
    rearm_clean = latch_on & autonomous_clear

    decrement = busy_on & (timer_signal > 0) & take.logical_not()
    timer.set(
        circuit.constant_signals({_TIMER: settle_steps}) * settle_start
        + (timer.sample() - circuit.constant_signals({_TIMER: 1})) * decrement,
        when=take | clean_done | decrement,
    )
    cleanup.set(
        circuit.constant_signals({_CLEANUP: 1}) * need_clean
        + circuit.constant_signals({_CLEANUP: 3}) * evacuate_trigger
        + circuit.constant_signals({_CLEANUP: 2})
        * (autonomous_evac | (autonomous_clear & take.logical_not())),
        when=take | clean_done | evacuate_trigger | autonomous_evac,
    )
    latch.set(
        circuit.constant_signals({_LATCH: 1}) * latch_start,
        when=take | clean_done | latch_done,
    )
    clean_seen.set(
        circuit.constant_signals({_CLEAN_SEEN: 1}) * (clean_condition & clean_done.logical_not()),
        when=take | cleanup_on | clean_condition | clean_done,
    )
    # Trust the ingredient vector only at a clean settle. With read_contents the assembler
    # exposes recipe ingredients plus actual machine contents; the clean phase has removed
    # contents and the recipe has settled, so the readback is the recipe-only vector. An
    # autonomous evacuation clears the recipe and drops the per-craft vector when the slot
    # rearms: while no recipe is commanded the readback is content-only, so machine contents are
    # read without subtracting the old ingredient vector. The next offer latches a fresh vector.
    recipe_ingredients.set(
        ingredients.gate(latch_done),
        when=latch_done | rearm_clean,
    )
    trusted_recipe.set(identity, when=latch_done)

    start_drain = idle & (quiet_signal == 0)
    quiet_decrement = idle & (quiet_signal > 0)
    quiet.set(
        circuit.constant_signals({_QUIET: drain_steps}) * start_drain
        + (quiet.sample() - circuit.constant_signals({_QUIET: 1})) * quiet_decrement,
        when=take | work | start_drain | quiet_decrement,
    )

    clear_busy = clear_busy_fast | rearm_clean
    busy.set(circuit.constant_signals({_BUSY: 1}) * take, when=take | clear_busy)
    baseline.set(completed, when=take)

    # The machine keeps running through drain so no craft is left paused mid-cycle. Only the
    # feeder stops at the target; buffered ingredients finish and are reported under the old
    # identity before the worker can rearm. A pending recipe change keeps the trusted recipe
    # commanded until a partial residual can no longer form a craft, then clears the recipe to
    # evacuate that residual through the output path without requesting missing ingredients.
    enable = busy_on & settled
    # A feed inserter may already hold an item that it will drop after its enable falls. Count
    # the held hand with the machine contents so the request does not replace that item and
    # leave an extra recipe behind at the end of a batch.
    available_contents = contents + feeder_contents
    deficit = per_craft * remaining_count - available_contents
    normal_demand = deficit.positive().gate(busy_on & settled & cleanup_on.logical_not())
    demand = normal_demand
    feeder_enable = demand.any()
    ready = busy_on.logical_not() & (ack == 0)
    recipe_out = trusted.gate(cleanup_on & recipe_cleared.logical_not()) + identity.gate(
        cleanup_on.logical_not()
    )

    circuit.output("accepted", ack)
    circuit.output("ready", ready)
    circuit.output("recipe", recipe_out)
    circuit.output("report_recipe", trusted)
    circuit.output("enable", enable)
    circuit.output("feeder_enable", feeder_enable)
    circuit.output("demand", demand)
    circuit.output("remaining_work", remaining)
    return circuit


def build_worker_dispatcher(
    worker_count: int,
    *,
    name: str = "worker_dispatcher",
) -> Circuit:
    """Build the shared four-phase arbiter and anonymous availability/receipt aggregates."""

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")

    circuit = Circuit(name)
    request = circuit.input("request")
    valid = circuit.input("valid")
    offer = circuit.signals("offer")
    ready = [circuit.input(f"ready_{index}") for index in range(worker_count)]
    accepted = [circuit.input(f"accepted_{index}") for index in range(worker_count)]
    owner = hold_grant(circuit, request, first_ready(ready))

    circuit.output("owner", owner)
    for index in range(worker_count):
        circuit.output(f"selected_{index}", owner == index + 1)
    circuit.output("offer_out", offer)
    circuit.output("valid_out", valid)

    total_accepted: Any = accepted[0]
    total_available: Any = ready[0]
    for item in accepted[1:]:
        total_accepted = total_accepted + item
    for item in ready[1:]:
        total_available = total_available + item
    circuit.output("accepted", total_accepted)
    circuit.output("available", total_available)
    return circuit


def build_completion_reporters(
    worker_count: int,
    *,
    name: str = "worker_reporters",
) -> Circuit:
    """Build the Event module that tags each native finish with the worker's recipe identity."""

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")

    circuit = Circuit(name)
    for index in range(worker_count):
        identity = circuit.signals(f"identity_{index}")
        finished = circuit.event(f"finished_{index}", guaranteed_min_separation=1)
        # The identity is a one-hot recipe vector whose lane count is one. Applying the native
        # finish count reports the actual crafts in this occurrence and never the saved batch.
        report = cast(SignalsExpr, circuit.sample_on(identity, finished) * finished)
        circuit.output(
            f"report_{index}",
            report,
            policy=OutputMaterializationPolicy.VALID,
        )
    return circuit


@dataclass(frozen=True, slots=True)
class ReporterInputs:
    """The logical identity and finish Event inputs of one compiled reporter module."""

    identity: str
    finished: str


def reporter_inputs(worker_count: int) -> tuple[ReporterInputs, ...]:
    return tuple(
        ReporterInputs(f"identity_{index}", f"finished_{index}") for index in range(worker_count)
    )


def build_completion_bus(
    worker_count: int,
    *,
    name: str = "completion_bus",
) -> Circuit:
    """Build the lossless additive completion bus and per-worker cumulative totals.

    Every report source is a declared Event input, so the additive union is the compiler's
    ordinary ``event_merge``. Adjacent ticks remain separate occurrences and simultaneous
    reports coalesce by payload addition. Each per-worker accumulator observes its own
    report, which the periodic worker cell subtracts from its captured job baseline.
    """

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")

    circuit = Circuit(name)
    reports = [
        circuit.signal_event(
            f"report_{index}",
            guaranteed_min_separation=COMPLETION_BUS_SUPPORTED_MIN_SEPARATION,
        )
        for index in range(worker_count)
    ]
    merged = circuit.event_merge(*reports) if worker_count > 1 else reports[0]
    empty = circuit.constant_signals({})
    for index, report in enumerate(reports):
        total = circuit.accumulator(f"completed_{index}")
        total.add(cast(SignalsExpr, report + empty))
        circuit.output(f"completed_{index}", total.sample())
    circuit.output("finished", merged, policy=OutputMaterializationPolicy.VALID)
    grand = circuit.accumulator("finished_total")
    grand.add(cast(SignalsExpr, merged + empty))
    circuit.output("finished_total", grand.sample())
    return circuit


__all__ = [
    "COMPLETION_BUS_SUPPORTED_MIN_SEPARATION",
    "DEFAULT_DRAIN_STEPS",
    "DEFAULT_SETTLE_STEPS",
    "ReporterInputs",
    "build_completion_bus",
    "build_completion_reporters",
    "build_worker_cell",
    "build_worker_dispatcher",
    "reporter_inputs",
]
