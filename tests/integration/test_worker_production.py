"""Logical and physical-simulator contracts for reusable production circuits."""

from __future__ import annotations

from functools import cache

from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.production import (
    WORKER_CELL_PLACEMENT,
    build_completion_bus,
    build_completion_reporters,
    build_worker_cell,
)
from factorio_circuit.simulate.physical import PhysicalSimulator, simulate_stream

RECIPE = SignalId("recipe", "copper-cable")
GEAR = SignalId("recipe", "iron-gear-wheel")
PLATE = SignalId("item", "copper-plate")
IRON = SignalId("item", "iron-plate")
PRODUCT = SignalId("item", "iron-gear-wheel")


@cache
def _cell():
    return compile_circuit(build_worker_cell(), placement=WORKER_CELL_PLACEMENT)


def _drive(
    result,
    *,
    job: dict[SignalId, int],
    completed: dict[SignalId, int] | None = None,
    ingredients: dict[SignalId, int] | None = None,
    working: int = 0,
    ticks: int = 160,
    selected: int = 1,
    valid: int = 1,
    remaining_count: int | None = None,
    feeder_contents: dict[SignalId, int] | None = None,
):
    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    rows = []
    if remaining_count is None:
        remaining_count = max(0, sum(job.values()) - sum((completed or {}).values()))
    for _tick in range(ticks):
        row = {
            "selected": selected,
            "valid": valid,
            "job": job,
            "completed": completed or {},
            "ingredients": ingredients or {PLATE: 1},
            "working": working,
            "remaining_count": remaining_count,
            "feeder_contents": feeder_contents or {},
        }
        rows.append(dict(zip(names, simulator.step(row), strict=True)))
    return rows


def _first_index(rows, predicate) -> int | None:
    for index, row in enumerate(rows):
        if predicate(row):
            return index
    return None


def test_worker_identity_is_one_hot_and_demand_matches_remaining_work() -> None:
    result = _cell()
    rows = _drive(result, job={RECIPE: 64})
    accepted = _first_index(rows, lambda row: row["accepted"] == 1)
    assert accepted is not None
    recipe_phase = next(
        port.phase for port in result.layout.circuit.outputs if port.name == "recipe"
    )
    accepted_phase = next(
        port.phase for port in result.layout.circuit.outputs if port.name == "accepted"
    )
    assert rows[accepted + recipe_phase - accepted_phase]["recipe"] == {RECIPE: 1}
    active = _first_index(rows, lambda row: row["demand"])
    assert active is not None
    assert rows[active]["demand"] == {PLATE: 64}
    assert rows[active]["enable"] == 1
    assert any(row["demand"] and row["feeder_enable"] for row in rows)
    assert rows[-1]["accepted"] == 1

    for crafts in (1, 2, 5, 8, 31, 32, 64):
        rows = _drive(result, job={RECIPE: crafts}, ticks=140)
        demand = next((row["demand"] for row in rows if row["demand"]), None)
        assert demand == {PLATE: crafts}, (crafts, demand)
    # Machine content observed after the per-craft latch is subtracted from the remaining
    # need; extra requester material is not pulled into the machine once it already covers the
    # remaining batch.
    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    observed = []
    for tick in range(320):
        ingredients = {PLATE: 1 if tick < 180 else 3}
        row = {
            "selected": 1,
            "valid": 1,
            "job": {RECIPE: 5},
            "completed": {},
            "ingredients": ingredients,
            "working": 0,
            "remaining_count": 5,
        }
        observed.append(dict(zip(names, simulator.step(row), strict=True)))
    assert observed[200]["demand"] == {PLATE: 3}
    assert observed[200]["feeder_enable"] == 1
    simulator = PhysicalSimulator(result.physical_circuit)
    observed = []
    for tick in range(320):
        ingredients = {PLATE: 1 if tick < 180 else 1 + 5}
        row = {
            "selected": 1,
            "valid": 1,
            "job": {RECIPE: 5},
            "completed": {},
            "ingredients": ingredients,
            "working": 0,
            "remaining_count": 5,
        }
        observed.append(dict(zip(names, simulator.step(row), strict=True)))
    assert all(not row["demand"] for row in observed[200:])
    assert all(row["feeder_enable"] == 0 for row in observed[200:])


def test_worker_counts_feeder_hand_against_remaining_need() -> None:
    result = _cell()
    # A held plate has already left the requester/chest and will be dropped into the machine.
    # It must count against the batch need; replacing it would leave an extra recipe behind.
    rows = _drive(result, job={RECIPE: 2}, ticks=160)
    assert rows[-1]["demand"] == {PLATE: 2}
    rows = _drive(result, job={RECIPE: 2}, ticks=160, feeder_contents={PLATE: 1})
    assert rows[-1]["demand"] == {PLATE: 1}
    assert rows[-1]["feeder_enable"] == 1
    rows = _drive(
        result,
        job={RECIPE: 2},
        ticks=160,
        feeder_contents={PLATE: 2},
    )
    assert rows[-1]["demand"] == {}
    assert rows[-1]["feeder_enable"] == 0


def test_worker_rejects_empty_zero_and_negative_offers() -> None:
    result = _cell()
    for job in ({}, {RECIPE: 0}, {RECIPE: -3}):
        rows = _drive(result, job=job, ticks=140)
        assert all(row["accepted"] == 0 for row in rows)
        assert all(row["enable"] == 0 for row in rows)
        assert all(row["feeder_enable"] == 0 for row in rows)
        assert all(not row["demand"] for row in rows)
        assert all(not row["recipe"] for row in rows)


def test_worker_ready_requires_release_and_captures_once() -> None:
    result = _cell()
    rows = _drive(result, job={RECIPE: 2}, ticks=160)
    # Selection and valid stay high: the receipt is held and ready falls until release.
    accepted = _first_index(rows, lambda row: row["accepted"] == 1)
    assert accepted is not None
    assert rows[-1]["accepted"] == 1
    assert rows[-1]["ready"] == 0
    assert sum(1 for row in rows if row["accepted"] == 1) == len(rows) - accepted

    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    seen_accepted = False
    ready_after_release = False
    for tick in range(500):
        selected = 1 if tick < 80 else 0
        row = {
            "selected": selected,
            "valid": selected,
            "job": {RECIPE: 2} if selected else {},
            "completed": {RECIPE: 2} if tick >= 70 else {},
            "ingredients": {PLATE: 1},
            "working": 0,
            "remaining_count": max(0, 2 - (2 if tick >= 70 else 0)),
        }
        out = dict(zip(names, simulator.step(row), strict=True))
        if out["accepted"]:
            seen_accepted = True
        if seen_accepted and tick >= 80 and out["accepted"] == 0 and out["ready"] == 1:
            ready_after_release = True
            break
    assert seen_accepted and ready_after_release


def _simulate_counted_batch(
    result,
    *,
    crafts: int,
    service: int = 24,
    feed_period: int = 24,
    capacity: int = 2,
    hold_valid_through_craft: bool = False,
    max_ticks: int = 4_000,
):
    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    completed: dict[SignalId, int] = {}
    working = 0
    craft_left = 0
    craft_identity: SignalId | None = None
    buffer = 0
    feed_timer = 0
    phase = "offer"
    captured = False
    completions: list[SignalId] = []
    ready_returned = False
    enable_prev = 0
    feeder_prev = 0
    for _tick in range(max_ticks):
        if feeder_prev:
            feed_timer += 1
            if feed_timer >= feed_period and buffer < capacity:
                feed_timer = 0
                buffer += 1
        else:
            feed_timer = 0
        if craft_left > 0:
            craft_left -= 1
            working = 1
            if craft_left == 0:
                working = 0
                assert craft_identity is not None
                completions.append(craft_identity)
                completed[craft_identity] = completed.get(craft_identity, 0) + 1
        elif enable_prev and craft_identity is not None and buffer > 0:
            buffer -= 1
            craft_left = service
            working = 1
        else:
            working = 0
        selected = 1 if phase in ("offer", "hold") else 0
        remaining_count = max(0, crafts - len(completions))
        row = {
            "selected": selected,
            "valid": selected,
            "job": {RECIPE: crafts} if selected else {},
            "completed": dict(completed),
            "ingredients": (
                {PLATE: 1 + buffer + (1 if craft_left > 0 else 0)} if craft_identity else {}
            ),
            "working": working,
            "remaining_count": remaining_count,
        }
        out = dict(zip(names, simulator.step(row), strict=True))
        enable_prev = out["enable"]
        feeder_prev = out["feeder_enable"]
        if phase == "offer" and out["accepted"]:
            captured = True
            craft_identity = RECIPE
            phase = "hold" if hold_valid_through_craft else "release"
        elif phase == "hold":
            if len(completions) >= crafts and out["ready"] == 0 and out["enable"] == 0:
                # Ready is held low by the receipt; let the drain finish then release.
                phase = "release"
        elif phase == "release" and out["accepted"] == 0:
            phase = "released"
        if phase == "released" and out["ready"] == 1:
            ready_returned = True
            break
    assert captured
    return completions, ready_returned, buffer


def test_worker_counts_batches_stops_promptly_and_rearms() -> None:
    result = _cell()
    for crafts in (1, 2, 5):
        completions, ready_returned, buffer = _simulate_counted_batch(result, crafts=crafts)
        assert len(completions) == crafts
        assert ready_returned
        assert buffer == 0
    for crafts in (10, 15):
        completions, ready_returned, buffer = _simulate_counted_batch(result, crafts=crafts)
        assert crafts <= len(completions) <= crafts + 1
        assert ready_returned
        assert buffer == 0
    completions, ready_returned, _buffer = _simulate_counted_batch(
        result, crafts=3, hold_valid_through_craft=True
    )
    assert len(completions) == 3
    assert ready_returned


def test_completion_reporters_tag_occurrences_and_bus_sums_them() -> None:
    report_result = compile_circuit(build_completion_reporters(2))
    rows = [
        {
            "identity_0": {GEAR: 1},
            "identity_1": {RECIPE: 1},
            "finished_0": 1,
            "finished_0__valid": 1,
            "finished_1": 0,
            "finished_1__valid": 0,
        },
        {
            "identity_0": {GEAR: 1},
            "identity_1": {RECIPE: 1},
            "finished_0": 0,
            "finished_0__valid": 0,
            "finished_1": 1,
            "finished_1__valid": 1,
        },
        {
            "identity_0": {GEAR: 1},
            "identity_1": {RECIPE: 1},
            "finished_0": 1,
            "finished_0__valid": 1,
            "finished_1": 1,
            "finished_1__valid": 1,
        },
        {
            "identity_0": {GEAR: 1},
            "identity_1": {RECIPE: 1},
            "finished_0": 0,
            "finished_0__valid": 0,
            "finished_1": 0,
            "finished_1__valid": 0,
        },
    ]
    rows += [
        {
            "identity_0": {},
            "identity_1": {},
            "finished_0": 0,
            "finished_0__valid": 0,
            "finished_1": 0,
            "finished_1__valid": 0,
        }
    ] * 8
    trace = simulate_stream(report_result.physical_circuit, rows)
    names = [port.name for port in report_result.physical_circuit.outputs]
    observed = [dict(zip(names, row, strict=True)) for row in trace]
    report0 = [
        (index, row["report_0"]) for index, row in enumerate(observed) if row["report_0__valid"]
    ]
    report1 = [
        (index, row["report_1"]) for index, row in enumerate(observed) if row["report_1__valid"]
    ]
    assert [payload for _index, payload in report0] == [{GEAR: 1}, {GEAR: 1}]
    assert [payload for _index, payload in report1] == [{RECIPE: 1}, {RECIPE: 1}]
    # Adjacent occurrences stay separate; simultaneous occurrences stay two present Events.
    assert report0[0][0] + 1 == report1[0][0]
    assert report0[1][0] == report1[1][0]

    bus_result = compile_circuit(build_completion_bus(2))
    bus_rows = [
        {
            "report_0": {GEAR: 1},
            "report_0__valid": 1,
            "report_1": {},
            "report_1__valid": 0,
        },
        {
            "report_0": {},
            "report_0__valid": 0,
            "report_1": {RECIPE: 1},
            "report_1__valid": 1,
        },
        {
            "report_0": {GEAR: 1},
            "report_0__valid": 1,
            "report_1": {RECIPE: 1},
            "report_1__valid": 1,
        },
        {
            "report_0": {},
            "report_0__valid": 0,
            "report_1": {},
            "report_1__valid": 0,
        },
    ] + [{"report_0": {}, "report_0__valid": 0, "report_1": {}, "report_1__valid": 0}] * 12
    bus_trace = simulate_stream(bus_result.physical_circuit, bus_rows)
    bus_names = [port.name for port in bus_result.physical_circuit.outputs]
    bus_observed = [dict(zip(bus_names, row, strict=True)) for row in bus_trace]
    finished = [
        (index, row["finished"]) for index, row in enumerate(bus_observed) if row["finished__valid"]
    ]
    assert [payload for _index, payload in finished] == [
        {GEAR: 1},
        {RECIPE: 1},
        {GEAR: 1, RECIPE: 1},
    ]
    assert finished[0][0] + 1 == finished[1][0]
    assert bus_observed[-1]["finished_total"] == {GEAR: 2, RECIPE: 2}
    assert bus_observed[-1]["completed_0"] == {GEAR: 2}
    assert bus_observed[-1]["completed_1"] == {RECIPE: 2}


def test_native_finish_count_multiplies_one_hot_identity() -> None:
    report_result = compile_circuit(build_completion_reporters(1))
    rows = [
        {
            "identity_0": {GEAR: 1},
            "finished_0": 2,
            "finished_0__valid": 1,
        },
        {"identity_0": {GEAR: 1}, "finished_0": 0, "finished_0__valid": 0},
    ] + [{"identity_0": {GEAR: 1}, "finished_0": 0, "finished_0__valid": 0}] * 6
    trace = simulate_stream(report_result.physical_circuit, rows)
    names = [port.name for port in report_result.physical_circuit.outputs]
    observed = [dict(zip(names, row, strict=True)) for row in trace]
    reports = [row["report_0"] for row in observed if row["report_0__valid"]]
    assert reports == [{GEAR: 2}]


def _rearm_observations(
    result,
    *,
    residual_plates: int,
    retained_product: bool,
    shift: int = 0,
):
    """Model an idle worker whose machine still holds residual material after a batch.

    The host mirrors measured Factorio behavior: the sanitized readback is the current recipe
    ingredients plus actual machine contents, and clearing the recipe ejects those contents to
    the output path (here the recovered/public bucket). A second offer is presented only after
    the cell has returned ready, so the test exercises the autonomous evacuation and the clean
    latch bound to the next offer rather than a capture during the drain.
    """

    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    machine_recipe: SignalId | None = None
    machine_contents: dict[SignalId, int] = {}
    recovered: dict[SignalId, int] = {}
    remaining = 0
    rows = []
    first_offer = (2 + shift, 34 + shift)
    complete_tick = 140 + shift
    inject_tick = 150 + shift
    second_start: int | None = None
    second_end: int | None = None
    captured = False
    busy_seen = False
    second_captured = False
    for tick in range(1400 + shift):
        if tick == inject_tick:
            assert machine_recipe == GEAR
            _add_items(machine_contents, {IRON: residual_plates})
            if retained_product:
                _add_items(machine_contents, {PRODUCT: 1})
        selected = first_offer[0] <= tick < first_offer[1] or (
            second_start is not None
            and second_end is not None
            and second_start <= tick < second_end
        )
        readback = dict(_RECIPE_INGREDIENTS.get(machine_recipe, {}))
        _add_items(readback, machine_contents)
        out = dict(
            zip(
                names,
                simulator.step(
                    {
                        "job": {GEAR: 1} if selected else {},
                        "valid": selected,
                        "selected": selected,
                        "ingredients": readback,
                        "remaining_count": remaining,
                        "completed": {GEAR: 1} if tick >= complete_tick else {},
                        "working": 0,
                        "feeder_contents": {},
                    }
                ),
                strict=True,
            )
        )
        output_recipe = _recipe_identity(out["recipe"])
        if output_recipe != machine_recipe:
            _add_items(recovered, machine_contents)
            machine_contents.clear()
            machine_recipe = output_recipe
        remaining = sum(out["remaining_work"].values())
        rows.append(out)
        if out["accepted"]:
            captured = True
            if second_start is not None and tick >= second_start:
                second_captured = True
        if captured and second_start is None:
            if out["ready"] == 0:
                busy_seen = True
            elif busy_seen and out["ready"] == 1:
                second_start = tick + 1
                second_end = second_start + 120
        if second_captured and second_end is not None and tick > second_end + 40:
            break
    assert second_start is not None, "worker never returned ready for the next offer"
    return rows, recovered


def test_worker_evacuates_idle_residual_then_clean_latches_repeated_recipe() -> None:
    result = _cell()
    cases = [
        (0, False),
        (1, False),
        (0, True),
        (1, True),
    ]
    for residual, retained in cases:
        rows, recovered = _rearm_observations(
            result,
            residual_plates=residual,
            retained_product=retained,
        )
        expected_recovered: dict[SignalId, int] = {}
        if residual:
            expected_recovered[IRON] = residual
        if retained:
            expected_recovered[PRODUCT] = 1
        assert recovered == expected_recovered, (residual, retained, recovered)
        has_residual = bool(residual or retained)
        cleared = [row for row in rows if row["recipe"] == {} and row["report_recipe"] == {GEAR: 1}]
        if has_residual:
            # The recipe clears and the item is recovered while the trusted reporting identity
            # stays on the old recipe and no new ingredient demand is issued.
            assert cleared, (residual, retained)
            assert all(not row["demand"] for row in cleared), (residual, retained)
            # Readiness is only restored with the recipe still cleared, i.e. after the clean
            # observations and not before the residual was evacuated.
            assert any(
                row["recipe"] == {} and row["ready"] == 1 and row["accepted"] == 0 for row in rows
            ), (residual, retained)
        else:
            # The clean fast path leaves the already-latched recipe in place.
            assert not cleared, (residual, retained)
        # The repeated recipe received a fresh clean latch after the offered job.
        assert rows[-1]["recipe"] == {GEAR: 1}
        assert rows[-1]["report_recipe"] == {GEAR: 1}
        assert rows[-1]["demand"] == {IRON: 2}, (residual, retained, rows[-1]["demand"])


def test_worker_autonomous_evacuation_latch_is_independent_of_worker_clock_phase() -> None:
    result = _cell()
    period = result.state_timing.uniform_period
    assert period > 0
    for shift in range(period):
        for residual, retained in (
            (1, False),
            (0, True),
            (1, True),
        ):
            rows, recovered = _rearm_observations(
                result,
                residual_plates=residual,
                retained_product=retained,
                shift=shift,
            )
            expected_recovered: dict[SignalId, int] = {}
            if residual:
                expected_recovered[IRON] = residual
            if retained:
                expected_recovered[PRODUCT] = 1
            assert recovered == expected_recovered, (shift, residual, retained, recovered)
            assert all(
                not row["demand"]
                for row in rows
                if row["recipe"] == {} and row["report_recipe"] == {GEAR: 1}
            ), (shift, residual, retained)
            assert rows[-1]["demand"] == {IRON: 2}, (shift, residual, retained, rows[-1]["demand"])
            assert rows[-1]["recipe"] == {GEAR: 1}


BELT = SignalId("recipe", "transport-belt")

_RECIPE_INGREDIENTS = {
    GEAR: {IRON: 2},
    BELT: {IRON: 1, GEAR: 1},
}


def _add_items(target: dict[SignalId, int], source: dict[SignalId, int]) -> None:
    for item, count in source.items():
        target[item] = target.get(item, 0) + count
        if target[item] == 0:
            del target[item]


def _recipe_identity(recipe: dict[SignalId, int]) -> SignalId | None:
    if not recipe:
        return None
    assert len(recipe) == 1, recipe
    signal, count = next(iter(recipe.items()))
    assert count == 1, recipe
    return signal


def _cleanup_observations(
    result,
    *,
    shift: int,
    hand_hold_tick: int | None = None,
    hand_drop_tick: int | None = None,
):
    """Model the lossless recipe-clear path used to evacuate partial residuals.

    The host models the measured Factorio behavior: a recipe change or clear ejects residual
    machine contents to the output path, and with no recipe the assembler's ingredient readback
    is content-only. The first job latches the legacy recipe; a residual plate is then present
    when a different recipe is offered. The worker must not request the missing old ingredient,
    must clear the machine recipe, recover the residual plate, then latch and demand the new
    recipe. The host deliberately supplies no ingredients during cleanup, so an unavailable old
    ingredient would deadlock the old top-up policy.
    """

    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    machine_recipe: SignalId | None = None
    machine_contents: dict[SignalId, int] = {}
    recovered: dict[SignalId, int] = {}
    remaining = 0
    rows = []
    first_offer = (2, 32)
    second_offer = 700 + shift
    complete_tick = 200 + shift
    inject_tick = 450 + shift
    total = 1150 + shift
    if hand_hold_tick is not None:
        assert hand_drop_tick is not None and hand_hold_tick < hand_drop_tick
    for tick in range(total):
        if hand_drop_tick is not None and tick == hand_drop_tick and machine_recipe == GEAR:
            # The held feeder item has now dropped into the old-recipe machine.
            _add_items(machine_contents, {IRON: 1})
        hand = (
            {IRON: 1}
            if hand_hold_tick is not None
            and hand_drop_tick is not None
            and hand_hold_tick <= tick < hand_drop_tick
            else {}
        )
        first = first_offer[0] <= tick < first_offer[1]
        second = tick >= second_offer
        selected = int(first or second)
        job = {GEAR: 1} if first else {BELT: 1} if second else {}
        completed = {GEAR: 1} if tick >= complete_tick else {}
        readback = dict(_RECIPE_INGREDIENTS.get(machine_recipe, {}))
        _add_items(readback, machine_contents)
        out = dict(
            zip(
                names,
                simulator.step(
                    {
                        "job": job,
                        "valid": selected,
                        "selected": selected,
                        "ingredients": readback,
                        "remaining_count": remaining,
                        "completed": completed,
                        "working": 0,
                        "feeder_contents": hand,
                    }
                ),
                strict=True,
            )
        )
        # The machine sees the cell's recipe command on the following tick. A recipe change
        # ejects residual input material to the output path instead of destroying it.
        output_recipe = _recipe_identity(out["recipe"])
        if output_recipe != machine_recipe:
            _add_items(recovered, machine_contents)
            machine_contents.clear()
            machine_recipe = output_recipe
        if tick == inject_tick and hand_hold_tick is None:
            assert machine_recipe == GEAR
            _add_items(machine_contents, {IRON: 1})
        remaining = sum(out["remaining_work"].values())
        rows.append(out)
    return rows, recovered


def test_worker_evacuates_partial_residual_without_missing_ingredients() -> None:
    rows, recovered = _cleanup_observations(_cell(), shift=0)
    # The trusted/reporting identity remains the old recipe through evacuation and settle.
    old_identity = [index for index, row in enumerate(rows) if row["report_recipe"] == {GEAR: 1}]
    assert old_identity
    first_old = old_identity[0]
    evacuated = [
        index
        for index, row in enumerate(rows)
        if index > first_old and row["report_recipe"] == {GEAR: 1} and row["recipe"] == {}
    ]
    assert evacuated, "worker never cleared the recipe to evacuate the partial residual"
    assert recovered == {IRON: 1}
    # The new recipe is offered while the old one is still trusted. No cleanup demand is
    # issued: in particular the missing iron plate for an extra old craft is never requested.
    second_offer = 700
    new_identity = next(
        index
        for index, row in enumerate(rows)
        if index >= second_offer and row["report_recipe"] == {BELT: 1}
    )
    cleanup_rows = rows[second_offer:new_identity]
    assert all(not row["demand"] for row in cleanup_rows), (second_offer, new_identity)
    assert any(row["recipe"] == {} for row in cleanup_rows)
    assert all(row["report_recipe"] == {GEAR: 1} for row in cleanup_rows)
    assert rows[new_identity]["recipe"] == {BELT: 1}
    assert rows[-1]["recipe"] == {BELT: 1}
    assert rows[-1]["report_recipe"] == {BELT: 1}
    # Only after the new recipe has latched and settled does the new job request its inputs.
    assert rows[-1]["demand"] == {IRON: 1, GEAR: 1}


def test_worker_waits_for_feeder_hand_before_evacuating_a_partial_residual() -> None:
    rows, recovered = _cleanup_observations(
        _cell(),
        shift=0,
        hand_hold_tick=450,
        hand_drop_tick=850,
    )
    second_offer = 700
    held = rows[second_offer:850]
    # While the old ingredient is still in the feeder hand, the old recipe stays commanded and
    # no cleanup demand is issued; the hand must drop before the recipe can be cleared.
    assert held
    assert all(row["recipe"] == {GEAR: 1} for row in held)
    assert all(not row["demand"] for row in held)
    assert any(row["recipe"] == {} for row in rows[850:])
    assert recovered == {IRON: 1}
    assert rows[-1]["recipe"] == {BELT: 1}
    assert rows[-1]["report_recipe"] == {BELT: 1}
    assert rows[-1]["demand"] == {IRON: 1, GEAR: 1}


def test_worker_cleanup_is_independent_of_worker_clock_phase() -> None:
    result = _cell()
    period = result.state_timing.uniform_period
    assert period > 0
    # Sweep every phase of the actual worker period (re-measured after each worker change).
    for shift in range(period):
        rows, recovered = _cleanup_observations(result, shift=shift)
        assert recovered == {IRON: 1}, shift
        second_offer = 700 + shift
        new_identity = next(
            index
            for index, row in enumerate(rows)
            if index >= second_offer and row["report_recipe"] == {BELT: 1}
        )
        assert all(not row["demand"] for row in rows[second_offer:new_identity]), shift
        assert any(
            row["report_recipe"] == {GEAR: 1} and row["recipe"] == {}
            for row in rows[second_offer:new_identity]
        ), shift
        assert rows[-1]["recipe"] == {BELT: 1}
        assert rows[-1]["report_recipe"] == {BELT: 1}
        assert rows[-1]["demand"] == {IRON: 1, GEAR: 1}
