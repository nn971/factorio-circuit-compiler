"""Fixture serialization for unattended Factorio acceptance scenarios."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, cast

SCHEMA = 1
BLUEPRINT_VERSION = 562949955518464


def signal_key(kind: str, name: str, quality: str = "normal") -> str:
    """Return the canonical JSON key for one concrete signal identity."""

    return f"{kind}:{name}:{quality}"


def parse_signal_key(key: str) -> tuple[str, str, str]:
    parts = key.split(":")
    if len(parts) != 3:
        raise ValueError(f"signal key must be kind:name:quality, got {key!r}")
    kind, name, quality = parts
    if not kind or not name or not quality:
        raise ValueError(f"signal key components must be non-empty, got {key!r}")
    return kind, name, quality


@dataclass(frozen=True, slots=True)
class SignalRef:
    """One concrete Factorio signal identity without its count."""

    kind: str
    name: str
    quality: str = "normal"

    @property
    def key(self) -> str:
        return signal_key(self.kind, self.name, self.quality)

    def to_json(self) -> dict[str, str]:
        return {"kind": self.kind, "name": self.name, "quality": self.quality}

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> SignalRef:
        return cls(
            kind=str(raw["kind"]),
            name=str(raw["name"]),
            quality=str(raw.get("quality", "normal")),
        )


@dataclass(frozen=True, slots=True)
class PortBinding:
    """One serialized physical port and how the scenario drives or observes it."""

    name: str
    direction: Literal["input", "output"]
    entity: int
    connector: int
    color: Literal["red", "green"]
    signal: SignalRef | None
    phase: int = 0

    @property
    def kind(self) -> Literal["scalar", "vector"]:
        return "scalar" if self.signal is not None else "vector"

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "direction": self.direction,
            "entity": self.entity,
            "connector": self.connector,
            "color": self.color,
            "signal": None if self.signal is None else self.signal.to_json(),
            "phase": self.phase,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> PortBinding:
        signal = raw.get("signal")
        return cls(
            name=str(raw["name"]),
            direction=cast(Literal["input", "output"], raw["direction"]),
            entity=int(cast(int, raw["entity"])),
            connector=int(cast(int, raw["connector"])),
            color=cast(Literal["red", "green"], raw["color"]),
            signal=SignalRef.from_mapping(cast(Mapping[str, object], signal))
            if signal is not None
            else None,
            phase=int(cast(int, raw.get("phase", 0))),
        )


@dataclass(frozen=True, slots=True)
class BlueprintEntityMetadata:
    entity_number: int
    name: str
    x: float
    y: float
    direction: int
    description: str | None

    def to_json(self) -> dict[str, object]:
        return {
            "entity_number": self.entity_number,
            "name": self.name,
            "position": {"x": self.x, "y": self.y},
            "direction": self.direction,
            "description": self.description,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> BlueprintEntityMetadata:
        position = cast(Mapping[str, object], raw["position"])
        description = raw.get("description")
        return cls(
            entity_number=int(cast(int, raw["entity_number"])),
            name=str(raw["name"]),
            x=float(cast(float, position["x"])),
            y=float(cast(float, position["y"])),
            direction=int(cast(int, raw.get("direction", 0))),
            description=str(description) if description is not None else None,
        )


@dataclass(frozen=True, slots=True)
class ProbeSpec:
    """Entity state recorded every tick for an independent observation.

    ``entity`` is a serialized blueprint entity number. ``fields`` names LuaEntity properties.
    ``inventories`` names inventories whose item stacks are recorded.
    """

    name: str
    entity: int
    fields: tuple[str, ...] = ()
    inventories: tuple[str, ...] = ()
    final_only: bool = False

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "entity": self.entity,
            "fields": list(self.fields),
            "inventories": list(self.inventories),
            "final_only": self.final_only,
        }


@dataclass(frozen=True, slots=True)
class FixtureAction:
    """One bounded setup action executed while the trace is running."""

    tick_index: int
    kind: str
    entity: int
    payload: Mapping[str, object] = field(default_factory=dict)

    def to_json(self) -> dict[str, object]:
        return {
            "tick_index": self.tick_index,
            "kind": self.kind,
            "entity": self.entity,
            "payload": dict(self.payload),
        }


@dataclass(frozen=True, slots=True)
class Fixture:
    schema: int
    case: str
    run_id: str
    engine_version: str
    blueprint: str
    entities: tuple[BlueprintEntityMetadata, ...]
    wires: tuple[tuple[int, int, int, int], ...]
    ports: tuple[PortBinding, ...]
    driven_ports: tuple[str, ...]
    schedule: tuple[Mapping[str, object], ...]
    record_rows: int
    deadline_ticks: int
    power: bool = True
    build_position: tuple[float, float] = (0.0, 0.0)
    probes: tuple[ProbeSpec, ...] = ()
    actions: tuple[FixtureAction, ...] = ()
    research: tuple[str, ...] = ()
    rounds: tuple[tuple[Mapping[str, int], ...], ...] = ()
    early_finish: bool = False
    round_settle_ticks: int = 0
    worker_count: int = 0
    round_slot_reuse: bool = False
    sparse_schedule: bool = False
    hold_schedule: bool = False
    stop_port: str | None = None
    stop_ticks: int = 0
    stop_after_tick: int = 0

    def input_ports(self) -> tuple[PortBinding, ...]:
        return tuple(port for port in self.ports if port.direction == "input")

    def output_ports(self) -> tuple[PortBinding, ...]:
        return tuple(port for port in self.ports if port.direction == "output")

    def port(self, name: str) -> PortBinding:
        matches = [port for port in self.ports if port.name == name]
        if len(matches) != 1:
            raise ValueError(f"expected exactly one port named {name!r}, found {len(matches)}")
        return matches[0]

    def to_json(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "case": self.case,
            "run_id": self.run_id,
            "engine_version": self.engine_version,
            "blueprint": self.blueprint,
            "entities": [entity.to_json() for entity in self.entities],
            "wires": [list(wire) for wire in self.wires],
            "ports": [port.to_json() for port in self.ports],
            "driven_ports": list(self.driven_ports),
            "schedule": [dict(row) for row in self.schedule],
            "record_rows": self.record_rows,
            "deadline_ticks": self.deadline_ticks,
            "power": self.power,
            "build_position": {"x": self.build_position[0], "y": self.build_position[1]},
            "probes": [probe.to_json() for probe in self.probes],
            "actions": [action.to_json() for action in self.actions],
            "research": list(self.research),
            "rounds": [[dict(offer) for offer in round_offers] for round_offers in self.rounds],
            "early_finish": self.early_finish,
            "round_settle_ticks": self.round_settle_ticks,
            "worker_count": self.worker_count,
            "round_slot_reuse": self.round_slot_reuse,
            "sparse_schedule": self.sparse_schedule,
            "hold_schedule": self.hold_schedule,
            "stop_port": self.stop_port,
            "stop_ticks": self.stop_ticks,
            "stop_after_tick": self.stop_after_tick,
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, object]) -> Fixture:
        build_position = cast(Mapping[str, object], raw.get("build_position", {"x": 0, "y": 0}))
        return cls(
            schema=int(cast(int, raw["schema"])),
            case=str(raw["case"]),
            run_id=str(raw["run_id"]),
            engine_version=str(raw["engine_version"]),
            blueprint=str(raw["blueprint"]),
            entities=tuple(
                BlueprintEntityMetadata.from_json(cast(Mapping[str, object], item))
                for item in cast(Sequence[object], raw["entities"])
            ),
            wires=tuple(
                cast(tuple[int, int, int, int], tuple(int(v) for v in cast(Sequence[object], wire)))
                for wire in cast(Sequence[object], raw["wires"])
            ),
            ports=tuple(
                PortBinding.from_json(cast(Mapping[str, object], item))
                for item in cast(Sequence[object], raw["ports"])
            ),
            driven_ports=tuple(str(name) for name in cast(Sequence[object], raw["driven_ports"])),
            schedule=tuple(
                cast(Mapping[str, object], row) for row in cast(Sequence[object], raw["schedule"])
            ),
            record_rows=int(cast(int, raw["record_rows"])),
            deadline_ticks=int(cast(int, raw["deadline_ticks"])),
            power=bool(raw.get("power", True)),
            build_position=(
                float(cast(float, build_position["x"])),
                float(cast(float, build_position["y"])),
            ),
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
                for probe in cast(Sequence[Mapping[str, object]], raw.get("probes", ()))
            ),
            actions=tuple(
                FixtureAction(
                    tick_index=int(cast(int, action["tick_index"])),
                    kind=str(action["kind"]),
                    entity=int(cast(int, action["entity"])),
                    payload=cast(Mapping[str, object], action.get("payload", {})),
                )
                for action in cast(Sequence[Mapping[str, object]], raw.get("actions", ()))
            ),
            research=tuple(str(name) for name in cast(Sequence[object], raw.get("research", ()))),
            rounds=tuple(
                tuple(
                    {
                        str(key): int(cast(int, count))
                        for key, count in cast(Mapping[str, object], offer).items()
                    }
                    for offer in cast(Sequence[object], round_offers)
                )
                for round_offers in cast(Sequence[object], raw.get("rounds", ()))
            ),
            early_finish=bool(raw.get("early_finish", False)),
            round_settle_ticks=int(cast(int, raw.get("round_settle_ticks", 0))),
            worker_count=int(cast(int, raw.get("worker_count", 0))),
            round_slot_reuse=bool(raw.get("round_slot_reuse", False)),
            sparse_schedule=bool(raw.get("sparse_schedule", False)),
            hold_schedule=bool(raw.get("hold_schedule", False)),
            stop_port=(None if raw.get("stop_port") is None else str(raw.get("stop_port"))),
            stop_ticks=int(cast(int, raw.get("stop_ticks", 0))),
            stop_after_tick=int(cast(int, raw.get("stop_after_tick", 0))),
        )


def validate_fixture(fixture: Fixture) -> None:
    """Reject malformed or ambiguous fixture contracts before invoking the engine."""

    if fixture.schema != SCHEMA:
        raise ValueError(f"unsupported fixture schema {fixture.schema}, expected {SCHEMA}")
    if not fixture.case or not fixture.run_id:
        raise ValueError("fixture case and run_id must be non-empty")
    if fixture.record_rows < 1:
        raise ValueError("fixture record_rows must be positive")
    names = [port.name for port in fixture.ports]
    if len(set(names)) != len(names):
        raise ValueError("fixture port names must be unique")
    input_names = {port.name for port in fixture.input_ports()}
    for name in fixture.driven_ports:
        if name not in input_names:
            raise ValueError(f"driven port {name!r} is not an input port")
    if len(set(fixture.driven_ports)) != len(fixture.driven_ports):
        raise ValueError("fixture driven_ports must be unique")
    for index, row in enumerate(fixture.schedule):
        extra = set(row) - set(fixture.driven_ports)
        if fixture.sparse_schedule:
            if extra:
                raise ValueError(f"schedule row {index} contains non-driven ports: {sorted(extra)}")
        else:
            missing = set(fixture.driven_ports) - set(row)
            if missing or extra:
                raise ValueError(
                    f"schedule row {index} must contain exactly the driven ports; "
                    f"missing={sorted(missing)} extra={sorted(extra)}"
                )
        for name, value in row.items():
            port = fixture.port(name)
            _validate_drive_value(port, value, index)
    for port in fixture.ports:
        if port.direction == "input" and port.signal is None and port.kind != "vector":
            raise ValueError(f"input port {port.name!r} has an invalid kind")
    entity_numbers = {entity.entity_number for entity in fixture.entities}
    for port in fixture.ports:
        if port.entity not in entity_numbers:
            raise ValueError(f"port {port.name!r} references missing entity {port.entity}")
    for probe in fixture.probes:
        if probe.entity not in entity_numbers:
            raise ValueError(f"probe {probe.name!r} references missing entity {probe.entity}")
    for action in fixture.actions:
        if action.entity not in entity_numbers:
            raise ValueError(f"action references missing entity {action.entity}")
        if action.tick_index < 0 or action.tick_index >= fixture.record_rows:
            raise ValueError(f"action tick index {action.tick_index} is outside the trace")
    if len(set(fixture.research)) != len(fixture.research):
        raise ValueError("fixture research technologies must be unique")
    if any(not name for name in fixture.research):
        raise ValueError("fixture research technology names must be non-empty")
    if fixture.round_settle_ticks < 0:
        raise ValueError("fixture round_settle_ticks must be non-negative")
    if fixture.worker_count < 0:
        raise ValueError("fixture worker_count must be non-negative")
    if fixture.rounds:
        if fixture.worker_count <= 0:
            raise ValueError("round scripts require worker_count > 0")
        if fixture.driven_ports:
            raise ValueError("round scripts drive request/offer/valid themselves")
        for name in ("request", "offer", "valid"):
            try:
                port = fixture.port(name)
            except ValueError as exc:
                raise ValueError(f"round script requires port {name!r}") from exc
            if port.direction != "input":
                raise ValueError(f"round script port {name!r} must be an input")
        for name in ("accepted", "available"):
            try:
                port = fixture.port(name)
            except ValueError as exc:
                raise ValueError(f"round script requires port {name!r}") from exc
            if port.direction != "output":
                raise ValueError(f"round script port {name!r} must be an output")
        for round_index, round_offers in enumerate(fixture.rounds):
            if not fixture.round_slot_reuse and len(round_offers) > fixture.worker_count:
                raise ValueError(f"round {round_index} has more offers than worker_count")
            for offer_index, offer in enumerate(round_offers):
                if not offer:
                    raise ValueError(f"round {round_index} offer {offer_index} must be non-empty")
                for key, count in offer.items():
                    parse_signal_key(key)
                    if type(count) is not int or count <= 0:
                        raise ValueError(
                            f"round {round_index} offer {offer_index} count for {key!r} "
                            "must be a positive integer"
                        )
    if fixture.early_finish and not (fixture.rounds or fixture.stop_port):
        raise ValueError("early_finish requires a round script or a stop port")
    if fixture.round_slot_reuse and not fixture.rounds:
        raise ValueError("round_slot_reuse requires a round script")
    if fixture.hold_schedule and not fixture.schedule:
        raise ValueError("hold_schedule requires at least one schedule row")
    if fixture.stop_ticks < 0:
        raise ValueError("stop_ticks must be non-negative")
    if fixture.stop_after_tick < 0:
        raise ValueError("stop_after_tick must be non-negative")
    if fixture.stop_after_tick > 0 and fixture.stop_port is None:
        raise ValueError("stop_after_tick requires a stop_port")
    if fixture.stop_port is not None:
        if fixture.stop_ticks <= 0:
            raise ValueError("stop_port requires positive stop_ticks")
        try:
            stop = fixture.port(fixture.stop_port)
        except ValueError as exc:
            raise ValueError(f"stop_port {fixture.stop_port!r} is not a port") from exc
        if stop.direction != "output" or stop.signal is None:
            raise ValueError("stop_port must name a scalar output port")


def _validate_drive_value(port: PortBinding, value: object, row_index: int) -> None:
    if port.signal is not None:
        if type(value) is not int:
            raise ValueError(
                f"schedule row {row_index} port {port.name!r} expects integer scalar, got {value!r}"
            )
        return
    if not isinstance(value, Mapping):
        raise ValueError(
            f"schedule row {row_index} vector port {port.name!r} expects signal map, got {value!r}"
        )
    for key, count in value.items():
        if not isinstance(key, str):
            raise ValueError(f"vector signal keys must be strings, got {key!r}")
        parse_signal_key(key)
        if type(count) is not int:
            raise ValueError(f"vector count for {key!r} must be an integer, got {count!r}")


def lua_string_module(fixture: Fixture) -> str:
    """Encode a fixture JSON payload as a safe scenario-local Lua data module."""

    payload = json.dumps(fixture.to_json(), ensure_ascii=False, separators=(",", ":"))
    delimiter = "="
    while f"]{delimiter}]" in payload:
        delimiter += "="
    return f"return {{ json = [{delimiter}[{payload}]{delimiter}] }}\n"


def fixture_json(fixture: Fixture) -> str:
    return json.dumps(fixture.to_json(), ensure_ascii=False, separators=(",", ":"))
