"""Fixture blueprint construction and serialized port binding."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import cast

from factorio_circuit.blueprint.connectivity_verify import (
    BlueprintPortDirection,
    BlueprintPublicPortExpectation,
    verify_blueprint_connectivity,
)
from factorio_circuit.blueprint.verify import (
    compiler_prototype_specs,
    decode_blueprint_string,
    verify_blueprint_structure,
)
from factorio_circuit.compiler import CompilationResult
from factorio_circuit.ir.physical import SignalId, WireColor
from tools.factorio_test.fixture import (
    BLUEPRINT_VERSION,
    BlueprintEntityMetadata,
    Fixture,
    PortBinding,
    SignalRef,
    signal_key,
)

_MARKER_PATTERN = re.compile(
    r"^\[FCC #(?P<entity_id>[1-9][0-9]*) \| marker\] "
    r"(?P<event>EVENT )?(?P<direction>INPUT|OUTPUT) (?P<name>.+?) —"
)


def blueprint_metadata(
    blueprint_string: str,
) -> tuple[tuple[BlueprintEntityMetadata, ...], tuple[tuple[int, int, int, int], ...]]:
    root = decode_blueprint_string(blueprint_string)
    blueprint = cast(Mapping[str, object], root["blueprint"])
    raw_entities = cast(Sequence[Mapping[str, object]], blueprint.get("entities", ()))
    entities: list[BlueprintEntityMetadata] = []
    for raw in raw_entities:
        position = cast(Mapping[str, object], raw["position"])
        description = raw.get("player_description")
        entities.append(
            BlueprintEntityMetadata(
                entity_number=int(cast(int, raw["entity_number"])),
                name=str(raw["name"]),
                x=float(cast(float, position["x"])),
                y=float(cast(float, position["y"])),
                direction=int(cast(int, raw.get("direction", 0))),
                description=str(description) if isinstance(description, str) else None,
            )
        )
    wires = tuple(
        cast(tuple[int, int, int, int], tuple(int(v) for v in cast(Sequence[object], wire)))
        for wire in cast(Sequence[Sequence[object]], blueprint.get("wires", ()))
    )
    return tuple(entities), wires


def discover_markers(
    entities: Sequence[BlueprintEntityMetadata],
) -> tuple[tuple[str, str, int], ...]:
    markers: list[tuple[str, str, int]] = []
    for entity in entities:
        if entity.description is None:
            continue
        match = _MARKER_PATTERN.match(entity.description)
        if match is None:
            continue
        if int(match.group("entity_id")) != entity.entity_number:
            raise ValueError(
                f"marker annotation id {match.group('entity_id')} != entity {entity.entity_number}"
            )
        markers.append(
            (match.group("name"), match.group("direction").lower(), entity.entity_number)
        )
    return tuple(markers)


def _standard_markers(
    entities: Sequence[BlueprintEntityMetadata],
) -> tuple[tuple[str, str, int], ...]:
    standard: list[tuple[str, str, int]] = []
    for entity in entities:
        if entity.description is None:
            continue
        match = _MARKER_PATTERN.match(entity.description)
        if match is None or match.group("event"):
            continue
        standard.append(
            (match.group("name"), match.group("direction").lower(), entity.entity_number)
        )
    return tuple(standard)


def verify_compiled_blueprint(
    blueprint_string: str,
    *,
    expected_markers: Sequence[tuple[str, str]] | None = None,
) -> None:
    specs = compiler_prototype_specs()
    verify_blueprint_structure(blueprint_string, prototype_specs=specs)
    entities, _wires = blueprint_metadata(blueprint_string)
    markers = _standard_markers(entities)
    if expected_markers is not None:
        for name, direction in expected_markers:
            if (name, direction) not in {(m[0], m[1]) for m in markers}:
                raise ValueError(f"serialized blueprint lacks public marker {direction} {name}")
    verify_blueprint_connectivity(
        blueprint_string,
        prototype_specs=specs,
        expected_public_ports=tuple(
            BlueprintPublicPortExpectation(
                name=name,
                direction=BlueprintPortDirection(direction),
            )
            for name, direction, _entity in markers
        ),
    )


def _port_color(result: CompilationResult, marker_entity: int) -> WireColor:
    colors = {
        connection.color
        for connection in result.physical_circuit.connections
        if connection.source.entity == marker_entity or connection.target.entity == marker_entity
    }
    if len(colors) != 1:
        raise ValueError(
            f"marker entity {marker_entity} must have exactly one wire colour, got {colors}"
        )
    return next(iter(colors))


def bind_compiled_ports(result: CompilationResult) -> tuple[PortBinding, ...]:
    entities, _wires = blueprint_metadata(result.blueprint_string)
    entity_by_number = {entity.entity_number: entity for entity in entities}
    bindings: list[PortBinding] = []
    for direction, ports in (
        ("input", result.physical_circuit.inputs),
        ("output", result.physical_circuit.outputs),
    ):
        for port in ports:
            marker = entity_by_number.get(port.marker_entity)
            if marker is None:
                raise ValueError(f"physical port {port.name!r} marker entity is missing")
            if marker.description is None:
                raise ValueError(f"physical port {port.name!r} marker has no annotation")
            match = _MARKER_PATTERN.match(marker.description)
            if match is None:
                raise ValueError(
                    f"physical port {port.name!r} marker annotation is malformed: "
                    f"{marker.description!r}"
                )
            if match.group("direction").lower() != direction or match.group("name") != port.name:
                raise ValueError(
                    f"marker {marker.entity_number} describes {match.group('direction')} "
                    f"{match.group('name')!r}, expected {direction} {port.name!r}"
                )
            connected = any(
                connection.source.entity == port.marker_entity
                or connection.target.entity == port.marker_entity
                for connection in result.physical_circuit.connections
            )
            if not connected:
                continue
            color = _port_color(result, port.marker_entity)
            connector = 1 if color is WireColor.RED else 2
            signal = (
                SignalRef(port.signal.kind, port.signal.name)
                if getattr(port, "signal", None) is not None
                else None
            )
            phase = int(getattr(port, "phase", 0))
            bindings.append(
                PortBinding(
                    name=port.name,
                    direction=direction,
                    entity=port.marker_entity,
                    connector=connector,
                    color=color.value,
                    signal=signal,
                    phase=phase,
                )
            )
    return tuple(bindings)


def make_fixture(
    *,
    case: str,
    run_id: str,
    engine_version: str,
    blueprint: str,
    ports: Sequence[PortBinding],
    driven_ports: Sequence[str],
    schedule: Sequence[Mapping[str, object]],
    record_rows: int | None = None,
    deadline_ticks: int | None = None,
    power: bool = True,
    build_position: tuple[float, float] = (0.0, 0.0),
    probes: Sequence[Mapping[str, object]] = (),
    actions: Sequence[Mapping[str, object]] = (),
    research: Sequence[str] = (),
    rounds: Sequence[Sequence[Mapping[str, int]]] = (),
    early_finish: bool = False,
    round_settle_ticks: int = 0,
    worker_count: int = 0,
    round_slot_reuse: bool = False,
    sparse_schedule: bool = False,
    hold_schedule: bool = False,
    stop_port: str | None = None,
    stop_ticks: int = 0,
    stop_after_tick: int = 0,
) -> Fixture:
    entities, wires = blueprint_metadata(blueprint)
    total_rows = record_rows if record_rows is not None else len(schedule) + 1
    deadline = deadline_ticks if deadline_ticks is not None else max(1000, total_rows + 100)
    from tools.factorio_test.fixture import FixtureAction, ProbeSpec

    fixture = Fixture(
        schema=1,
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        blueprint=blueprint,
        entities=entities,
        wires=wires,
        ports=tuple(ports),
        driven_ports=tuple(driven_ports),
        schedule=tuple(dict(row) for row in schedule),
        record_rows=total_rows,
        deadline_ticks=deadline,
        power=power,
        build_position=build_position,
        probes=tuple(
            ProbeSpec(
                name=str(probe["name"]),
                entity=int(cast(int, probe["entity"])),
                fields=tuple(str(v) for v in cast(Sequence[object], probe.get("fields", ()))),
                inventories=tuple(
                    str(v) for v in cast(Sequence[object], probe.get("inventories", ()))
                ),
                final_only=bool(probe.get("final_only", False)),
            )
            for probe in probes
        ),
        actions=tuple(
            FixtureAction(
                tick_index=int(cast(int, action["tick_index"])),
                kind=str(action["kind"]),
                entity=int(cast(int, action["entity"])),
                payload=cast(Mapping[str, object], action.get("payload", {})),
            )
            for action in actions
        ),
        research=tuple(research),
        rounds=tuple(tuple(dict(offer) for offer in round_offers) for round_offers in rounds),
        early_finish=early_finish,
        round_settle_ticks=round_settle_ticks,
        worker_count=worker_count,
        round_slot_reuse=round_slot_reuse,
        sparse_schedule=sparse_schedule,
        hold_schedule=hold_schedule,
        stop_port=stop_port,
        stop_ticks=stop_ticks,
        stop_after_tick=stop_after_tick,
    )
    return fixture


def _constant(
    number: int,
    x: float,
    y: float,
    description: str,
) -> dict[str, object]:
    return {
        "entity_number": number,
        "name": "constant-combinator",
        "position": {"x": x, "y": y},
        "player_description": description,
    }


def _marker(
    number: int, x: float, y: float, direction: str, name: str, extra: str
) -> dict[str, object]:
    return _constant(
        number,
        x,
        y,
        f"[FCC #{number} | marker] {direction} {name} — {extra}",
    )


def _arithmetic_delay(number: int, x: float, y: float) -> dict[str, object]:
    """One arithmetic stage that preserves payload while adding one tick of latency."""

    signal = {"type": "virtual", "name": "signal-A"}
    return {
        "entity_number": number,
        "name": "arithmetic-combinator",
        "position": {"x": x, "y": y},
        "direction": 4,
        "player_description": f"[FCC #{number} | arithmetic *]",
        "control_behavior": {
            "arithmetic_conditions": {
                "operation": "*",
                "first_signal": signal,
                "first_signal_networks": {"red": True, "green": False},
                "second_constant": 1,
                "second_signal_networks": {"red": True, "green": False},
                "output_signal": signal,
            }
        },
    }


def _encode(blueprint: Mapping[str, object]) -> str:
    from factorio_circuit.devices._blueprint import encode_blueprint

    return encode_blueprint(dict(blueprint))


def calibration_blueprint() -> tuple[str, tuple[PortBinding, ...]]:
    """Direct tap, one arithmetic stage, and two cascaded stages on separate outputs."""

    blue = {
        "item": "blueprint",
        "label": "calibration",
        "version": BLUEPRINT_VERSION,
        "entities": [
            _marker(1, 0.5, 0.5, "INPUT", "x", "calibration input"),
            _marker(2, 4.5, 0.5, "OUTPUT", "direct", "direct tap"),
            _arithmetic_delay(3, 3.0, 2.5),
            _marker(4, 6.5, 2.5, "OUTPUT", "one", "one arithmetic stage"),
            _arithmetic_delay(5, 7.0, 4.5),
            _marker(6, 10.5, 4.5, "OUTPUT", "two", "two cascaded stages"),
        ],
        "wires": [
            [1, 1, 2, 1],
            [1, 1, 3, 1],
            [3, 3, 4, 1],
            [3, 3, 5, 1],
            [5, 3, 6, 1],
        ],
    }
    encoded = _encode(blue)
    verify_blueprint_structure(encoded, prototype_specs=compiler_prototype_specs())
    signal = SignalRef("virtual", "signal-A")
    ports = (
        PortBinding("x", "input", 1, 1, "red", signal),
        PortBinding("direct", "output", 2, 1, "red", signal),
        PortBinding("one", "output", 4, 1, "red", signal),
        PortBinding("two", "output", 6, 1, "red", signal),
    )
    verify_blueprint_connectivity(
        encoded,
        prototype_specs=compiler_prototype_specs(),
        expected_public_ports=tuple(
            BlueprintPublicPortExpectation(port.name, BlueprintPortDirection(port.direction))
            for port in ports
        ),
    )
    return encoded, ports


def vector_color_blueprint() -> tuple[str, tuple[PortBinding, ...]]:
    """Red/green shared-signal passthroughs plus an independent 64-lane vector net."""

    blue = {
        "item": "blueprint",
        "label": "vector and color",
        "version": BLUEPRINT_VERSION,
        "entities": [
            _marker(1, 0.5, 0.5, "INPUT", "red_in", "red vector input"),
            _marker(2, 4.5, 0.5, "OUTPUT", "red_out", "red vector output"),
            _marker(3, 0.5, 4.5, "INPUT", "green_in", "green vector input"),
            _marker(4, 4.5, 4.5, "OUTPUT", "green_out", "green vector output"),
            _marker(5, 0.5, 8.5, "INPUT", "vec_in", "whole-vector input"),
            _marker(6, 4.5, 8.5, "OUTPUT", "vec_out", "whole-vector output"),
        ],
        "wires": [
            [1, 1, 2, 1],
            [3, 2, 4, 2],
            [5, 1, 6, 1],
        ],
    }
    encoded = _encode(blue)
    verify_blueprint_structure(encoded, prototype_specs=compiler_prototype_specs())
    ports = (
        PortBinding("red_in", "input", 1, 1, "red", None),
        PortBinding("red_out", "output", 2, 1, "red", None),
        PortBinding("green_in", "input", 3, 2, "green", None),
        PortBinding("green_out", "output", 4, 2, "green", None),
        PortBinding("vec_in", "input", 5, 1, "red", None),
        PortBinding("vec_out", "output", 6, 1, "red", None),
    )
    verify_blueprint_connectivity(
        encoded,
        prototype_specs=compiler_prototype_specs(),
        expected_public_ports=tuple(
            BlueprintPublicPortExpectation(port.name, BlueprintPortDirection(port.direction))
            for port in ports
        ),
    )
    return encoded, ports


def signal_map(*pairs: tuple[SignalId | SignalRef, int]) -> dict[str, int]:
    result: dict[str, int] = {}
    for signal, count in pairs:
        key = signal_key(signal.kind, signal.name) if isinstance(signal, SignalId) else signal.key
        if count != 0:
            result[key] = count
    return result


def vector_regression_lanes() -> tuple[SignalRef, ...]:
    from factorio_circuit.devices.lamp_screen import DISPLAY_VIRTUAL_SIGNAL_POOL

    return tuple(SignalRef(signal.kind, signal.name) for signal in DISPLAY_VIRTUAL_SIGNAL_POOL[:64])
