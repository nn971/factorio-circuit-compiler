"""Pure-Python checks for the frozen J3 device timing model."""

from __future__ import annotations

import pytest

from tests.in_game.j3_model import AssemblerTiming, predict_trial
from tests.in_game.j3_support import measured_contract


def _timing() -> AssemblerTiming:
    contract = measured_contract()
    return AssemblerTiming.from_mapping(contract["measured_delay_ticks"])  # type: ignore[arg-type]


def test_model_matches_frozen_clean_calibration_readings() -> None:
    trial = predict_trial([1] * 120, timing=_timing())
    contract = measured_contract()
    readings = contract["measured_readings"]
    assert trial.working_tick == readings["working_tick"]  # type: ignore[index]
    assert trial.working_total == readings["working_total"]
    assert trial.finished_tick == readings["finished_tick"]  # type: ignore[index]
    assert trial.finished_total == readings["finished_total"]
    assert trial.provider_contents_tick == readings["provider_contents_tick"]
    assert trial.working_total == 24
    assert trial.working_tick == 40
    assert trial.finished_tick == 64
    assert trial.provider_contents_tick == 77


def test_model_requester_dock_drops_at_measured_pickup_times() -> None:
    trial = predict_trial([1] * 40, timing=_timing())
    assert [tick.requester_plates for tick in trial.ticks[:5]] == [2, 2, 2, 2, 1]
    assert trial.ticks[28].requester_plates == 0
    assert trial.ticks[27].requester_plates == 1


def test_model_disabled_control_keeps_stock_and_produces_nothing() -> None:
    trial = predict_trial([0] * 100, timing=_timing())
    assert all(tick.requester_plates == 2 for tick in trial.ticks)
    assert trial.working_total == 0
    assert trial.finished_total == 0
    assert trial.provider_contents_tick is None
    assert all(tick.provider_gears == 0 for tick in trial.ticks)


def test_model_delayed_enable_shifts_all_transitions_by_same_offset() -> None:
    timing = _timing()
    base = predict_trial([1] * 100, timing=timing)
    delayed = predict_trial([0] * 17 + [1] * 100, timing=timing)
    assert base.working_tick is not None and delayed.working_tick is not None
    assert delayed.working_tick - base.working_tick == 17
    assert delayed.finished_tick is not None and base.finished_tick is not None
    assert delayed.finished_tick - base.finished_tick == 17
    assert delayed.provider_contents_tick is not None
    assert base.provider_contents_tick is not None
    assert delayed.provider_contents_tick - base.provider_contents_tick == 17
    assert delayed.working_total == base.working_total
    assert delayed.finished_total == base.finished_total


def test_model_rejects_interrupted_enable_schedules() -> None:
    with pytest.raises(ValueError, match="interrupted enable"):
        predict_trial([0, 0, 1, 1, 0, 1], timing=_timing())
    with pytest.raises(ValueError, match="interrupted enable"):
        predict_trial([1, 0, 0], timing=_timing())


def test_model_rejects_non_single_craft_stock() -> None:
    with pytest.raises(ValueError, match="single-craft protocol"):
        predict_trial([1] * 10, timing=_timing(), initial_requester_plates=4)


def test_model_rejects_non_binary_enable_values() -> None:
    with pytest.raises(ValueError, match="binary"):
        predict_trial([0, 2, 1], timing=_timing())


def test_model_accepts_disabled_prefix_before_sustained_enable() -> None:
    timing = _timing()
    window = predict_trial([0] * 19 + [1] * 100, timing=timing)
    first_enabled = 19
    assert all(not tick.enable for tick in window.ticks[:first_enabled])
    assert all(tick.requester_plates == 2 for tick in window.ticks[:first_enabled])
    assert all(tick.working == 0 for tick in window.ticks[:first_enabled])
    assert window.working_tick == first_enabled + 40
    assert window.finished_tick == first_enabled + 64
    assert window.provider_contents_tick == first_enabled + 77
