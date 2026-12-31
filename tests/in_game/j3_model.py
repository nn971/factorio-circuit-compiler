"""Small deterministic assembler-trial model for J3.

This model is intentionally independent of the engine artifacts. It derives dock predictions from
the input stock, the observed enable sequence and the known recipe, using explicit timing parameters
measured once from the clean calibration run frozen in ``j3_measured_timing.json``.

Assumed rules (not fitted per run):
- one enabled assembler-3 with no modules and no logistics coverage;
- recipe ``iron-gear-wheel`` consumes 2 ``iron-plate`` and produces 1 gear per craft;
- the requester starts with exactly two plates and the provider with none;
- the input inserter moves plates only while enable is high, one item per measured pickup period;
- one craft starts once both plates have reached the machine and runs for the measured duration;
- the output inserter moves the single gear to the provider once.

The model supports only this single-craft protocol: exactly two initial plates, binary enable
values, and at most one sustained enable interval (an optional disabled prefix followed by enable
held high). Interrupted or repeated enable intervals are rejected explicitly rather than
approximated.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

RECIPE = "iron-gear-wheel"
PLATE = "iron-plate"
GEAR = "iron-gear-wheel"
RECIPE_PLATES = 2


@dataclass(frozen=True, slots=True)
class AssemblerTiming:
    """Measured delay parameters in physical ticks relative to the enable dock observation."""

    requester_first_pickup: int
    pickup_period: int
    requester_dock_delay: int
    inserter_delivery_delay: int
    craft_ticks: int
    working_dock_delay: int
    finished_dock_delay: int
    output_insertion_delay: int
    provider_dock_delay: int

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> AssemblerTiming:
        return cls(
            requester_first_pickup=int(raw["requester_first_pickup"]),
            pickup_period=int(raw["pickup_period"]),
            requester_dock_delay=int(raw["requester_dock_delay"]),
            inserter_delivery_delay=int(raw["inserter_delivery_delay"]),
            craft_ticks=int(raw["craft_ticks"]),
            working_dock_delay=int(raw["working_dock_delay"]),
            finished_dock_delay=int(raw["finished_dock_delay"]),
            output_insertion_delay=int(raw["output_insertion_delay"]),
            provider_dock_delay=int(raw["provider_dock_delay"]),
        )


@dataclass(frozen=True, slots=True)
class PredictedTick:
    enable: int
    requester_plates: int
    working: int
    finished: int
    provider_gears: int


@dataclass(frozen=True, slots=True)
class PredictedTrial:
    ticks: tuple[PredictedTick, ...]
    working_tick: int | None
    working_total: int
    finished_tick: int | None
    finished_total: int
    provider_contents_tick: int | None


def predict_trial(
    enable: Sequence[int],
    *,
    timing: AssemblerTiming,
    initial_requester_plates: int = RECIPE_PLATES,
) -> PredictedTrial:
    """Predict dock values for each tick of an observed-enable window.

    Tick indices and predicted readings are relative to the supplied enable window.
    """

    if initial_requester_plates != RECIPE_PLATES:
        raise ValueError(
            "the J3 model supports only the single-craft protocol with exactly "
            f"{RECIPE_PLATES} initial plates, got {initial_requester_plates}"
        )
    values = [int(value) for value in enable]
    for index, value in enumerate(values):
        if value not in (0, 1):
            raise ValueError(
                f"enable values must be binary 0/1; got {value!r} at window index {index}"
            )
    first_enabled = next((index for index, value in enumerate(values) if value > 0), None)
    if first_enabled is not None and any(value == 0 for value in values[first_enabled + 1 :]):
        raise ValueError(
            "the J3 model does not support interrupted enable schedules; enable must remain "
            "high after the disabled prefix"
        )
    pickup_times: list[int] = []
    craft_start: int | None = None
    craft_end: int | None = None
    if first_enabled is not None:
        for index in range(RECIPE_PLATES):
            pickup_times.append(
                first_enabled + timing.requester_first_pickup + index * timing.pickup_period
            )
        arrivals = [
            pickup + timing.inserter_delivery_delay for pickup in pickup_times[:RECIPE_PLATES]
        ]
        craft_start = max(arrivals)
        craft_end = craft_start + timing.craft_ticks
    working_tick: int | None = None
    finished_tick: int | None = None
    provider_tick: int | None = None
    if craft_start is not None and craft_end is not None:
        working_tick = craft_start + timing.working_dock_delay
        finished_tick = craft_end + timing.finished_dock_delay
        provider_tick = craft_end + timing.output_insertion_delay + timing.provider_dock_delay

    ticks: list[PredictedTick] = []
    for index, enable_value in enumerate(values):
        pickups_visible = sum(
            1 for pickup in pickup_times if pickup + timing.requester_dock_delay <= index
        )
        requester_plates = max(0, initial_requester_plates - pickups_visible)
        working = (
            1
            if working_tick is not None
            and craft_end is not None
            and working_tick <= index < craft_end + timing.working_dock_delay
            else 0
        )
        finished = 1 if finished_tick is not None and index == finished_tick else 0
        provider_gears = 1 if provider_tick is not None and index >= provider_tick else 0
        ticks.append(
            PredictedTick(
                enable=int(enable_value),
                requester_plates=requester_plates,
                working=working,
                finished=finished,
                provider_gears=provider_gears,
            )
        )
    working_total = sum(tick.working for tick in ticks)
    finished_total = sum(tick.finished for tick in ticks)
    return PredictedTrial(
        ticks=tuple(ticks),
        working_tick=working_tick,
        working_total=working_total,
        finished_tick=finished_tick,
        finished_total=finished_total,
        provider_contents_tick=provider_tick,
    )
