"""J3 assembler probe acceptance tests against the real Factorio engine."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

import pytest

from tests.in_game.j3_model import AssemblerTiming, predict_trial
from tests.in_game.j3_support import (
    CALIBRATION_LOW_ROWS,
    CONTROL_ROWS,
    DEMAND_KEY,
    IRON_GEAR_KEY,
    OBSERVATION_ROWS,
    RECIPE_KEY,
    VALIDATION_ENABLE_DELAY,
    DockSeries,
    check_recorder_replay,
    extract_dock_series,
    first_enable_index,
    gear_count,
    j3_fixture,
    j3_ports,
    measured_contract,
    plate_count,
)
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.compare import observed_port_map
from tools.factorio_test.fixture import PortBinding
from tools.factorio_test.launcher import new_run_id, run_fixture
from tools.factorio_test.records import RunArtifacts

pytestmark = pytest.mark.acceptance

IRON_PLATE = "iron-plate"
IRON_GEAR = "iron-gear-wheel"
READ_NAMES = (
    "working_tick",
    "working_total",
    "finished_tick",
    "finished_total",
    "provider_contents_tick",
)


def _inventory_entries(probe: Mapping[str, object], name: str) -> list[tuple[str, int]]:
    inventories = cast(Mapping[str, object], probe.get("inventories", {}))
    raw = inventories.get(name, ())
    entries: list[tuple[str, int]] = []
    if isinstance(raw, Mapping):
        for item, count in raw.items():
            entries.append((str(item), int(cast(int, count))))
        return entries
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        for entry in raw:
            if isinstance(entry, Mapping):
                item = entry.get("name")
                count = entry.get("count")
                if isinstance(item, str) and count is not None:
                    entries.append((item, int(cast(int, count))))
    return entries


def _inventory_map(entries: Sequence[tuple[str, int]]) -> dict[str, int]:
    return {f"item:{name}:normal": count for name, count in entries if count != 0}


def _requester_filters(requester_probe: Mapping[str, object]) -> list[tuple[str, int | None]]:
    fields = cast(Mapping[str, object], requester_probe.get("fields", {}))
    sections = fields.get("logistic_sections")
    if not isinstance(sections, Sequence) or isinstance(sections, str):
        return []
    result: list[tuple[str, int | None]] = []
    for section in sections:
        if not isinstance(section, Mapping):
            continue
        filters = section.get("filters", ())
        if isinstance(filters, Mapping):
            continue
        if not isinstance(filters, Sequence) or isinstance(filters, str):
            continue
        for item in filters:
            if isinstance(item, Mapping):
                name = item.get("name")
                minimum = item.get("min")
                if isinstance(name, str):
                    result.append((name, int(cast(int, minimum)) if minimum is not None else None))
    return result


def _assert_positive_trial(
    artifacts: RunArtifacts,
    ports: Sequence[PortBinding],
    *,
    expected_enable_index: int,
) -> tuple[DockSeries, int]:
    series = extract_dock_series(artifacts, ports)
    rows = artifacts.trace.rows
    enable_zero = first_enable_index(series.enable)
    assert enable_zero is not None
    assert enable_zero == expected_enable_index
    assert all(value == 0 for value in series.enable[:enable_zero])
    assert len(rows) - enable_zero >= OBSERVATION_ROWS
    assert all(value > 0 for value in series.enable[enable_zero:])

    contract = measured_contract()
    expected_readings = cast(Mapping[str, int], contract["measured_readings"])
    from tests.in_game.j3_support import analyze_positive

    readings = analyze_positive(series)
    assert readings.working_tick == expected_readings["working_tick"]
    assert readings.working_total == expected_readings["working_total"]
    assert readings.finished_tick == expected_readings["finished_tick"]
    assert readings.finished_total == expected_readings["finished_total"]
    assert readings.provider_contents_tick == expected_readings["provider_contents_tick"]
    assert readings.working_interval == (40, 64)
    assert readings.finished_pulses == (64,)
    assert readings.provider_first_tick == 77
    assert readings.settled_readings == dict(expected_readings)
    for name in READ_NAMES:
        values = series.read[name]
        assert values[-1] == values[-2] == expected_readings[name]
    last_read_change = max(
        index
        for name in READ_NAMES
        for index in range(1, len(series.read[name]))
        if series.read[name][index] != series.read[name][index - 1]
    )
    assert len(rows) - 1 - last_read_change >= 2

    # Disabled prefix: recipe and demand signals present, both plates inserted and observed,
    # provider empty, no craft yet.
    assert series.recipe[enable_zero] == {RECIPE_KEY: 1}
    assert series.requester_demand[enable_zero] == {DEMAND_KEY: 2}
    assert series.ingredients[enable_zero] == {DEMAND_KEY: 2}
    assert series.ingredients[-1] == {DEMAND_KEY: 2}
    assert series.recipe[-1] == {RECIPE_KEY: 1}
    assert series.requester_demand[-1] == {DEMAND_KEY: 2}
    first_row = rows[1]
    assert _inventory_entries(first_row.probes["requester"], "chest") == [(IRON_PLATE, 2)]
    assert plate_count(series.requester_contents[2]) == 2
    assert plate_count(series.requester_contents[enable_zero - 1]) == 2
    assert gear_count(series.provider_contents[enable_zero - 1]) == 0
    assert series.working[enable_zero - 1] == 0
    assert series.finished[enable_zero - 1] == 0
    prefix_machine = rows[enable_zero - 1].probes["machine"]
    prefix_fields = cast(Mapping[str, object], prefix_machine["fields"])
    assert prefix_fields.get("recipe") == IRON_GEAR
    assert prefix_fields.get("products_finished") == 0
    assert prefix_fields.get("crafting_progress") == 0
    assert _inventory_entries(rows[enable_zero - 1].probes["provider"], "chest") == []
    assert any(
        name == IRON_PLATE and minimum == 2
        for name, minimum in _requester_filters(rows[enable_zero - 1].probes["requester"])
    )

    # One craft, one gear, no leftover plates, no second craft.
    machine_fields = [cast(Mapping[str, object], row.probes["machine"]["fields"]) for row in rows]
    products = [int(cast(int, fields["products_finished"])) for fields in machine_fields]
    increments = sum(
        1 for index in range(1, len(products)) if products[index] != products[index - 1]
    )
    assert increments == 1
    assert products[-1] == 1
    assert all(int(cast(int, fields["products_finished"])) in (0, 1) for fields in machine_fields)
    progress = [float(cast(float, fields["crafting_progress"])) for fields in machine_fields]
    assert max(progress) > 0.0
    assert progress[-1] == 0.0
    assert all(fields.get("recipe") == IRON_GEAR for fields in machine_fields[2:])
    provider_counts = [gear_count(item) for item in series.provider_contents]
    assert max(provider_counts) == 1
    assert (
        sum(
            1
            for index in range(1, len(provider_counts))
            if provider_counts[index] > provider_counts[index - 1]
        )
        == 1
    )

    last_row = rows[-1]
    last_provider_inventory = _inventory_map(
        _inventory_entries(last_row.probes["provider"], "chest")
    )
    last_requester_inventory = _inventory_map(
        _inventory_entries(last_row.probes["requester"], "chest")
    )
    assert last_provider_inventory == {IRON_GEAR_KEY: 1}
    assert last_requester_inventory == {}
    assert (
        observed_port_map(last_row, "output", _port(ports, "provider_contents"))
        == last_provider_inventory
    )
    assert (
        observed_port_map(last_row, "output", _port(ports, "requester_contents"))
        == last_requester_inventory
    )
    assert _inventory_entries(last_row.probes["machine"], "crafter_input") == []
    assert _inventory_entries(last_row.probes["machine"], "crafter_output") == []
    assert series.working[-1] == 0
    assert series.finished[-1] == 0
    assert any(
        name == IRON_PLATE and minimum == 2
        for name, minimum in _requester_filters(last_row.probes["requester"])
    )

    # The real engine recorder's green outputs match a fresh Python recorder fed these dock rows.
    check_recorder_replay(artifacts, ports)
    return series, enable_zero


def _port(ports: Sequence[PortBinding], name: str) -> PortBinding:
    matches = [port for port in ports if port.name == name]
    assert len(matches) == 1
    return matches[0]


STOCK_ESTABLISHED_ROW = 2


def _assert_model_matches(series: DockSeries, enable_zero: int, timing: AssemblerTiming) -> None:
    # Start after the initial requester stock is observable at the dock, so the model validates
    # the whole disabled prefix as well as the post-enable observation window.
    window_start = STOCK_ESTABLISHED_ROW
    window_end = enable_zero + OBSERVATION_ROWS
    enable = series.enable[window_start:window_end]
    assert enable_zero > window_start
    assert len(enable) == window_end - window_start
    assert all(
        plate_count(series.requester_contents[index]) == 2
        for index in range(window_start, enable_zero)
    )
    prediction = predict_trial(enable, timing=timing)
    first_enabled_offset = enable_zero - window_start
    assert prediction.ticks[first_enabled_offset].enable == 1
    assert all(not tick.enable for tick in prediction.ticks[:first_enabled_offset])
    for offset, predicted in enumerate(prediction.ticks):
        index = window_start + offset
        observed = {
            "enable": series.enable[index],
            "requester_plates": plate_count(series.requester_contents[index]),
            "working": series.working[index],
            "finished": series.finished[index],
            "provider_gears": gear_count(series.provider_contents[index]),
        }
        expected = {
            "enable": predicted.enable,
            "requester_plates": predicted.requester_plates,
            "working": predicted.working,
            "finished": predicted.finished,
            "provider_gears": predicted.provider_gears,
        }
        assert observed == expected, (
            f"model dock mismatch at offset {offset}: expected {expected}, observed {observed}"
        )
    assert prediction.working_tick == first_enabled_offset + 40
    assert prediction.working_total == 24
    assert prediction.finished_tick == first_enabled_offset + 64
    assert prediction.finished_total == 1
    assert prediction.provider_contents_tick == first_enabled_offset + 77


def _run_trial(
    engine: EngineEnvironment,
    *,
    case: str,
    enable_low_rows: int,
    enable_high_rows: int,
):
    fixture = j3_fixture(
        case=case,
        run_id=new_run_id(case),
        engine_version=engine.version,
        enable_low_rows=enable_low_rows,
        enable_high_rows=enable_high_rows,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=120)
    return fixture, outcome


def test_j3_positive_calibration_trial(engine: EngineEnvironment) -> None:
    fixture, outcome = _run_trial(
        engine,
        case="j3_calibration",
        enable_low_rows=CALIBRATION_LOW_ROWS,
        enable_high_rows=OBSERVATION_ROWS,
    )
    ports = j3_ports(fixture.blueprint)
    series, enable_zero = _assert_positive_trial(
        outcome.artifacts,
        ports,
        expected_enable_index=CALIBRATION_LOW_ROWS + 1,
    )
    timing = AssemblerTiming.from_mapping(
        cast(Mapping[str, object], measured_contract()["measured_delay_ticks"])
    )
    _assert_model_matches(series, enable_zero, timing)


def test_j3_disabled_control_leaves_stock_untouched(engine: EngineEnvironment) -> None:
    fixture, outcome = _run_trial(
        engine,
        case="j3_control",
        enable_low_rows=CONTROL_ROWS,
        enable_high_rows=0,
    )
    ports = j3_ports(fixture.blueprint)
    series = extract_dock_series(outcome.artifacts, ports)
    rows = outcome.artifacts.trace.rows
    assert len(rows) == CONTROL_ROWS + 1
    assert max(series.enable) == 0
    assert max(series.working) == 0
    assert max(series.finished) == 0
    assert max(gear_count(item) for item in series.provider_contents) == 0
    for index in range(2, len(rows)):
        assert plate_count(series.requester_contents[index]) == 2
    assert all(plate_count(item) == 0 for item in series.requester_contents[:2])
    assert all(count == 0 for values in series.read.values() for count in values)
    assert series.recipe[-1] == {RECIPE_KEY: 1}
    assert series.requester_demand[-1] == {DEMAND_KEY: 2}
    assert series.ingredients[-1] == {DEMAND_KEY: 2}
    last_row = rows[-1]
    assert _inventory_entries(last_row.probes["requester"], "chest") == [(IRON_PLATE, 2)]
    assert _inventory_entries(last_row.probes["provider"], "chest") == []
    assert _inventory_entries(last_row.probes["machine"], "crafter_input") == []
    assert _inventory_entries(last_row.probes["machine"], "crafter_output") == []
    machine_fields = cast(Mapping[str, object], last_row.probes["machine"]["fields"])
    assert machine_fields.get("recipe") == IRON_GEAR
    assert machine_fields.get("products_finished") == 0
    assert machine_fields.get("crafting_progress") == 0
    assert any(
        name == IRON_PLATE and minimum == 2
        for name, minimum in _requester_filters(last_row.probes["requester"])
    )
    timing = AssemblerTiming.from_mapping(
        cast(Mapping[str, object], measured_contract()["measured_delay_ticks"])
    )
    prediction = predict_trial(series.enable[2:], timing=timing)
    for offset, predicted in enumerate(prediction.ticks):
        index = 2 + offset
        assert predicted.enable == 0
        assert predicted.requester_plates == plate_count(series.requester_contents[index]) == 2
        assert predicted.working == series.working[index] == 0
        assert predicted.finished == series.finished[index] == 0
        assert predicted.provider_gears == gear_count(series.provider_contents[index]) == 0


def test_j3_validation_run_with_enable_delayed_17_ticks(engine: EngineEnvironment) -> None:
    fixture, outcome = _run_trial(
        engine,
        case="j3_validation",
        enable_low_rows=CALIBRATION_LOW_ROWS + VALIDATION_ENABLE_DELAY,
        enable_high_rows=OBSERVATION_ROWS,
    )
    ports = j3_ports(fixture.blueprint)
    series, enable_zero = _assert_positive_trial(
        outcome.artifacts,
        ports,
        expected_enable_index=CALIBRATION_LOW_ROWS + VALIDATION_ENABLE_DELAY + 1,
    )
    assert enable_zero - (CALIBRATION_LOW_ROWS + 1) == VALIDATION_ENABLE_DELAY
    timing = AssemblerTiming.from_mapping(
        cast(Mapping[str, object], measured_contract()["measured_delay_ticks"])
    )
    _assert_model_matches(series, enable_zero, timing)
