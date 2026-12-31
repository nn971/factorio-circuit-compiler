"""Fixture construction, trace extraction and recorder checks for the J3 device trial."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from examples.assembler_device_probe import (
    build_assembler_device_probe_blueprint,
    build_recorder,
)
from factorio_circuit.blueprint.connectivity_verify import verify_blueprint_connectivity
from factorio_circuit.blueprint.verify import (
    BlueprintPrototypeSpec,
    compiler_prototype_specs,
    verify_blueprint_structure,
)
from factorio_circuit.devices import AssemblerDevice
from factorio_circuit.devices._blueprint import encode_blueprint
from factorio_circuit.simulate.devices import DeviceTick, replay_trace, simulate_closed_loop
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import observed_port_map, scalar_value
from tools.factorio_test.fixture import Fixture, PortBinding, SignalRef, signal_key
from tools.factorio_test.records import RunArtifacts, TraceRow

IRON_PLATE_KEY = signal_key("item", "iron-plate")
IRON_GEAR_KEY = signal_key("item", "iron-gear-wheel")
RECIPE_KEY = IRON_GEAR_KEY
DEMAND_KEY = IRON_PLATE_KEY

ENABLE = SignalRef("virtual", "signal-E")
WORKING = SignalRef("virtual", "signal-W")
FINISHED = SignalRef("virtual", "signal-F")
TICK = SignalRef("virtual", "signal-T")

MEASURED_PATH = Path(__file__).parent / "j3_measured_timing.json"
CALIBRATION_LOW_ROWS = 20
VALIDATION_ENABLE_DELAY = 17
OBSERVATION_ROWS = 930
CONTROL_ROWS = 950


def j3_prototype_specs() -> dict[str, BlueprintPrototypeSpec]:
    specs = {
        name: BlueprintPrototypeSpec(
            spec.half_extent,
            spec.connector_ids,
            maximum_wire_span=9.0,
            rotates_half_extent=spec.rotates_half_extent,
        )
        for name, spec in compiler_prototype_specs().items()
    }
    for name, half_extent in {
        "assembling-machine-3": (1.5, 1.5),
        "requester-chest": (0.5, 0.5),
        "active-provider-chest": (0.5, 0.5),
        "bulk-inserter": (0.5, 0.5),
        "small-lamp": (0.5, 0.5),
    }.items():
        specs[name] = BlueprintPrototypeSpec(half_extent, frozenset({1, 2}), maximum_wire_span=9.0)
    return specs


def j3_blueprint() -> str:
    encoded = encode_blueprint(build_assembler_device_probe_blueprint())
    specs = j3_prototype_specs()
    verify_blueprint_structure(encoded, prototype_specs=specs)
    verify_blueprint_connectivity(encoded, prototype_specs=specs)
    return encoded


def j3_ports(blueprint: str | None = None) -> tuple[PortBinding, ...]:
    del blueprint  # the probe blueprint is the generated device + recorder artifact
    device = AssemblerDevice().build()
    ports: list[PortBinding] = []
    for protocol_port in device.protocol.ports:
        bound = device.port(protocol_port.name)
        endpoint = bound.endpoint
        signal = (
            SignalRef(protocol_port.signal.kind, protocol_port.signal.name)
            if protocol_port.signal is not None
            else None
        )
        ports.append(
            PortBinding(
                protocol_port.name,
                protocol_port.direction.value,
                endpoint.entity_number,
                endpoint.connector_id,
                endpoint.wire.value,
                signal,
            )
        )
    recorder = build_recorder(AssemblerDevice().build(), first_id=30).circuit
    for output in recorder.outputs:
        colors = {
            connection.color
            for connection in recorder.connections
            if connection.source.entity == output.marker_entity
            or connection.target.entity == output.marker_entity
        }
        if len(colors) != 1:
            raise ValueError(f"recorder output {output.name!r} must use one wire colour")
        color = next(iter(colors))
        connector = 1 if color.value == "red" else 2
        signal = (
            SignalRef(output.signal.kind, output.signal.name) if output.signal is not None else None
        )
        ports.append(
            PortBinding(
                output.name,
                "output",
                output.marker_entity,
                connector,
                color.value,
                signal,
                output.phase,
            )
        )
    return tuple(ports)


def j3_probes() -> list[dict[str, object]]:
    return [
        {
            "name": "machine",
            "entity": 5,
            "fields": ["recipe", "status", "crafting_progress", "products_finished"],
            "inventories": ["crafter_input", "crafter_output"],
        },
        {
            "name": "requester",
            "entity": 16,
            "fields": ["logistic_sections"],
            "inventories": ["chest"],
        },
        {"name": "provider", "entity": 19, "inventories": ["chest"]},
    ]


def j3_fixture(
    *,
    case: str,
    run_id: str,
    engine_version: str,
    enable_low_rows: int,
    enable_high_rows: int,
    deadline_ticks: int | None = None,
) -> Fixture:
    encoded = j3_blueprint()
    ports = j3_ports(encoded)
    schedule = [{"enable": 0} for _ in range(enable_low_rows)] + [
        {"enable": 1} for _ in range(enable_high_rows)
    ]
    return make_fixture(
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        blueprint=encoded,
        ports=ports,
        driven_ports=["enable"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=deadline_ticks if deadline_ticks is not None else len(schedule) + 400,
        probes=j3_probes(),
        actions=[
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": "iron-plate", "count": 2, "inventory": "chest"},
            }
        ],
    )


@dataclass(frozen=True, slots=True)
class DockSeries:
    enable: tuple[int, ...]
    requester_contents: tuple[dict[str, int], ...]
    provider_contents: tuple[dict[str, int], ...]
    ingredients: tuple[dict[str, int], ...]
    recipe: tuple[dict[str, int], ...]
    requester_demand: tuple[dict[str, int], ...]
    working: tuple[int, ...]
    finished: tuple[int, ...]
    read: Mapping[str, tuple[int, ...]]


def extract_dock_series(artifacts: RunArtifacts, ports: Sequence[PortBinding]) -> DockSeries:
    by_name = {port.name: port for port in ports}
    rows = artifacts.trace.rows

    def vector(name: str) -> tuple[dict[str, int], ...]:
        port = by_name[name]
        direction = "input" if port.direction == "input" else "output"
        return tuple(observed_port_map(row, direction, port) for row in rows)

    def scalar(name: str) -> tuple[int, ...]:
        port = by_name[name]
        direction = "input" if port.direction == "input" else "output"
        return tuple(scalar_value(observed_port_map(row, direction, port), port) for row in rows)

    read_names = (
        "working_tick",
        "working_total",
        "finished_tick",
        "finished_total",
        "provider_contents_tick",
    )
    return DockSeries(
        enable=scalar("enable"),
        requester_contents=vector("requester_contents"),
        provider_contents=vector("provider_contents"),
        ingredients=vector("ingredients"),
        recipe=vector("recipe"),
        requester_demand=vector("requester_demand"),
        working=scalar("working"),
        finished=scalar("finished"),
        read={name: scalar(name) for name in read_names},
    )


def first_enable_index(enable: Sequence[int]) -> int | None:
    return next((index for index, value in enumerate(enable) if value > 0), None)


def gear_count(signals: Mapping[str, int]) -> int:
    return int(signals.get(IRON_GEAR_KEY, 0))


def plate_count(signals: Mapping[str, int]) -> int:
    return int(signals.get(IRON_PLATE_KEY, 0))


def connected_intervals(flags: Sequence[bool]) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    start: int | None = None
    for index, flag in enumerate(flags):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            intervals.append((start, index))
            start = None
    if start is not None:
        intervals.append((start, len(flags)))
    return intervals


@dataclass(frozen=True, slots=True)
class J3Readings:
    working_tick: int | None
    working_total: int
    finished_tick: int | None
    finished_total: int
    provider_contents_tick: int | None
    settled_readings: dict[str, int]
    working_interval: tuple[int, int] | None
    finished_pulses: tuple[int, ...]
    provider_first_tick: int | None


def analyze_positive(series: DockSeries) -> J3Readings:
    enable_zero = first_enable_index(series.enable)
    if enable_zero is None:
        raise AssertionError("positive run never observed a high enable dock")
    window_enable = series.enable[enable_zero:]
    if any(value <= 0 for value in window_enable):
        raise AssertionError("enable was not held high throughout the observation window")
    working = series.working[enable_zero:]
    finished = series.finished[enable_zero:]
    provider_gears = tuple(gear_count(item) for item in series.provider_contents[enable_zero:])
    working_flags = [value > 0 for value in working]
    intervals = connected_intervals(working_flags)
    if len(intervals) != 1:
        raise AssertionError(f"expected one working interval, got {intervals}")
    working_start, working_end = intervals[0]
    if any(value not in (0, 1) for value in working):
        raise AssertionError("working dock carried values other than 0/1")
    pulse_ticks = tuple(index for index, value in enumerate(finished) if value != 0)
    if any(finished[index] != 1 for index in pulse_ticks):
        raise AssertionError("finished dock pulse was not exactly 1")
    provider_first = next((index for index, count in enumerate(provider_gears) if count > 0), None)
    settled = {name: values[-1] for name, values in series.read.items()}
    return J3Readings(
        working_tick=working_start,
        working_total=sum(1 for value in working if value > 0),
        finished_tick=pulse_ticks[0] if pulse_ticks else None,
        finished_total=len(pulse_ticks),
        provider_contents_tick=provider_first,
        settled_readings=settled,
        working_interval=(working_start, working_end),
        finished_pulses=pulse_ticks,
        provider_first_tick=provider_first,
    )


def check_recorder_replay(artifacts: RunArtifacts, ports: Sequence[PortBinding]) -> None:
    """Feed recorded device docks into a fresh Python recorder and compare its outputs."""

    recorder = build_recorder(AssemblerDevice().build(), first_id=30).circuit
    by_name = {port.name: port for port in ports}
    rows = artifacts.trace.rows
    recorded_inputs: list[dict[str, object]] = []
    recorded_outputs: list[dict[str, object]] = []
    for row in rows:
        enable = scalar_value(observed_port_map(row, "input", by_name["enable"]), by_name["enable"])
        provider = gear_count(observed_port_map(row, "output", by_name["provider_contents"]))
        finished = scalar_value(
            observed_port_map(row, "output", by_name["finished"]), by_name["finished"]
        )
        working = scalar_value(
            observed_port_map(row, "output", by_name["working"]), by_name["working"]
        )
        recorded_inputs.append(
            {
                "enable": enable,
                "provider_contents": provider,
                "finished": finished,
                "working": working,
            }
        )
        recorded_outputs.append(
            {
                "working_tick": scalar_value(
                    observed_port_map(row, "output", by_name["working_tick"]),
                    by_name["working_tick"],
                ),
                "working_total": scalar_value(
                    observed_port_map(row, "output", by_name["working_total"]),
                    by_name["working_total"],
                ),
                "finished_tick": scalar_value(
                    observed_port_map(row, "output", by_name["finished_tick"]),
                    by_name["finished_tick"],
                ),
                "finished_total": scalar_value(
                    observed_port_map(row, "output", by_name["finished_total"]),
                    by_name["finished_total"],
                ),
                "provider_contents_tick": scalar_value(
                    observed_port_map(row, "output", by_name["provider_contents_tick"]),
                    by_name["provider_contents_tick"],
                ),
            }
        )
    simulated = simulate_closed_loop(
        recorder,
        lambda tick, _previous: recorded_inputs[tick],
        ticks=len(rows),
    )
    for tick, (expected_row, tick_result) in enumerate(
        zip(recorded_outputs, simulated, strict=True)
    ):
        if tick_result.outputs != expected_row:
            raise AssertionError(
                f"Python recorder mismatch at tick {tick}: expected {expected_row}, "
                f"got {tick_result.outputs}"
            )
    trace = tuple(
        DeviceTick(inputs=recorded_inputs[tick], outputs=recorded_outputs[tick])
        for tick in range(len(rows))
    )
    replay_trace(recorder, trace)


def measured_contract() -> dict[str, object]:
    return cast(dict[str, object], json.loads(MEASURED_PATH.read_text(encoding="utf-8")))


def trace_row_value(row: TraceRow, port: PortBinding) -> dict[str, int]:
    direction = "input" if port.direction == "input" else "output"
    return observed_port_map(row, direction, port)
