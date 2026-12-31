"""Compose independently compiled modules and typed devices into one blueprint.

The compiler owns timing, signal-lane allocation and geometry *inside* each module. This helper
joins those finished artifacts without reaching back into lowering, placement or routing:

* modules keep their internal entities, wires and marker annotations;
* each requested cross-module connection is made with an explicit signal/color adapter when the
  two ports do not already share a lane and wire colour;
* cross-module wire segments are reach-safe routed with the existing blank-relay router, keeping
  all module entities and adapters in the forbidden geometry;
* Event payload/valid pairs receive equal adapter latency so their physical phase stays aligned.

It is intentionally a test/benchmark composition boundary, not a compiler primitive.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal

from factorio_circuit.blueprint.routing import route_wires
from factorio_circuit.blueprint.verify import compiler_prototype_specs
from factorio_circuit.devices.protocol import ExternalDeviceBlueprint
from factorio_circuit.ir.physical import (
    ArithmeticCombinator,
    Connector,
    ConstantCombinator,
    DeciderCombinator,
    Operand,
    PhysicalCircuit,
    SignalId,
    WireColor,
    WireConnection,
    WireEndpoint,
)
from factorio_circuit.ir.semantic import PayloadShape
from tools.factorio_test.blueprints import bind_compiled_ports
from tools.factorio_test.fixture import PortBinding, SignalRef

Pin = Literal["constant", "input", "output"]

_ENTITY_ANNOTATION = re.compile(r"^\[FCC #(?P<entity_id>[1-9][0-9]*) \|")

_SAFE_SPAN = 7.0
_RELAY_SEARCH_LIMIT = 400_000
_HALF_EXTENTS: dict[str, tuple[float, float]] = {
    "assembling-machine-3": (1.5, 1.5),
    "roboport": (2.0, 2.0),
    "substation": (0.8, 0.8),
    "electric-energy-interface": (1.0, 1.0),
    "requester-chest": (0.5, 0.5),
    "active-provider-chest": (0.5, 0.5),
    "passive-provider-chest": (0.5, 0.5),
    "storage-chest": (0.5, 0.5),
    "bulk-inserter": (0.5, 0.5),
    "constant-combinator": (0.5, 0.5),
    "arithmetic-combinator": (1.0, 0.5),
    "decider-combinator": (1.0, 0.5),
    "selector-combinator": (1.0, 0.5),
    "small-lamp": (0.5, 0.5),
}


def _half_extent(entity: Mapping[str, object]) -> tuple[float, float]:
    name = str(entity["name"])
    if name in _HALF_EXTENTS:
        return _HALF_EXTENTS[name]
    spec = compiler_prototype_specs().get(name)
    if spec is not None:
        return spec.half_extent
    raise ValueError(f"unknown prototype geometry for {name!r}")


def _entity_position(entity: Mapping[str, object]) -> tuple[float, float]:
    position = entity["position"]
    assert isinstance(position, Mapping)
    return (float(position["x"]), float(position["y"]))


def _entity_box(entity: Mapping[str, object]) -> tuple[float, float, float, float]:
    x, y = _entity_position(entity)
    hx, hy = _half_extent(entity)
    return (x - hx, y - hy, x + hx, y + hy)


def _boxes_overlap(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> bool:
    return left[0] < right[2] and left[2] > right[0] and left[1] < right[3] and left[3] > right[1]


@dataclass(frozen=True, slots=True)
class Port:
    """One logical port of a module before composition."""

    name: str
    direction: Literal["input", "output"]
    entity: int
    connector: int
    color: Literal["red", "green"]
    signal: tuple[str, str] | None
    shape: Literal["scalar", "vector"]
    modality: Literal["level", "event"] = "level"

    @property
    def is_event_valid(self) -> bool:
        return self.name.endswith("__valid")


@dataclass(frozen=True, slots=True)
class Module:
    name: str
    blueprint: Mapping[str, object]
    ports: Mapping[str, Port]

    def port(self, name: str) -> Port:
        return self.ports[name]


def compiled_module(name: str, result: Any) -> Module:
    blueprint = deepcopy(result.blueprint_json["blueprint"])
    ports: dict[str, Port] = {}
    for binding in bind_compiled_ports(result):
        signal = None if binding.signal is None else (binding.signal.kind, binding.signal.name)
        ports[binding.name] = Port(
            name=binding.name,
            direction=binding.direction,
            entity=binding.entity,
            connector=binding.connector,
            color=binding.color,
            signal=signal,
            shape="scalar" if signal is not None else "vector",
            modality="event" if binding.name.endswith("__valid") else "level",
        )
    return Module(name, blueprint, ports)


def device_module(name: str, device: ExternalDeviceBlueprint) -> Module:
    blueprint = deepcopy(device.blueprint)
    ports: dict[str, Port] = {}
    for bound in device.ports:
        spec = bound.spec
        endpoint = bound.endpoint
        signal = None if spec.signal is None else (spec.signal.kind, spec.signal.name)
        ports[spec.name] = Port(
            name=spec.name,
            direction=spec.direction.value,
            entity=endpoint.entity_number,
            connector=endpoint.connector_id,
            color=endpoint.wire.value,
            signal=signal,
            shape=("vector" if spec.payload_shape is PayloadShape.VECTOR else "scalar"),
            modality=spec.modality.value,
        )
    return Module(name, blueprint, ports)


def module_bounds(module: Module) -> tuple[float, float, float, float]:
    entities = module.blueprint.get("entities", ())
    boxes = [_entity_box(entity) for entity in entities]  # type: ignore[arg-type]
    if not boxes:
        raise ValueError(f"module {module.name!r} has no entities")
    return (
        min(box[0] for box in boxes),
        min(box[1] for box in boxes),
        max(box[2] for box in boxes),
        max(box[3] for box in boxes),
    )


@dataclass(frozen=True, slots=True)
class ResolvedPort:
    name: str
    module: str
    direction: Literal["input", "output"]
    entity: int
    connector: int
    color: Literal["red", "green"]
    signal: tuple[str, str] | None
    shape: Literal["scalar", "vector"]
    modality: Literal["level", "event"]
    position: tuple[float, float]

    def ref(self) -> PortBinding:
        return PortBinding(
            name=self.name,
            direction=self.direction,
            entity=self.entity,
            connector=self.connector,
            color=self.color,
            signal=None if self.signal is None else SignalRef(self.signal[0], self.signal[1]),
        )


@dataclass(frozen=True, slots=True)
class WirePoint:
    entity: int
    pin: Pin
    position: tuple[float, float]

    def endpoint(self) -> WireEndpoint:
        if self.pin == "constant":
            connector = Connector.SINGLE
        elif self.pin == "input":
            connector = Connector.INPUT
        else:
            connector = Connector.OUTPUT
        return WireEndpoint(self.entity, connector)


@dataclass(frozen=True, slots=True)
class Adapter:
    entity: int
    kind: Literal["arithmetic", "decider"]
    position: tuple[float, float]

    def input(self) -> WirePoint:
        return WirePoint(self.entity, "input", self.position)

    def output(self) -> WirePoint:
        return WirePoint(self.entity, "output", self.position)


@dataclass
class BlueprintBuilder:
    entities: list[dict[str, object]] = field(default_factory=list)
    wires: list[list[int]] = field(default_factory=list)
    ports: dict[tuple[str, str], ResolvedPort] = field(default_factory=dict)
    _next_id: int = 1
    _port_by_entity: dict[int, dict[str, ResolvedPort]] = field(default_factory=dict)
    module_entity_maps: dict[str, dict[int, int]] = field(default_factory=dict)

    def module_size(self, module: Module) -> tuple[float, float]:
        left, top, right, bottom = module_bounds(module)
        return (right - left, bottom - top)

    def add_module(
        self,
        module: Module,
        origin: tuple[float, float],
    ) -> dict[str, ResolvedPort]:
        left, top, _right, _bottom = module_bounds(module)
        dx = origin[0] - left
        dy = origin[1] - top
        id_map: dict[int, int] = {}
        entities = module.blueprint.get("entities", ())
        for raw in entities:  # type: ignore[assignment]
            entity = deepcopy(raw)
            old_id = int(entity["entity_number"])
            new_id = self._next_id
            self._next_id += 1
            id_map[old_id] = new_id
            entity["entity_number"] = new_id
            description = entity.get("player_description")
            if isinstance(description, str):
                match = _ENTITY_ANNOTATION.match(description)
                if match is not None:
                    entity["player_description"] = f"[FCC #{new_id} |{description[match.end() :]}"
            position = entity["position"]
            assert isinstance(position, dict)
            position["x"] = float(position["x"]) + dx
            position["y"] = float(position["y"]) + dy
            self.entities.append(entity)
        wires = module.blueprint.get("wires", ())
        for wire in wires:  # type: ignore[assignment]
            a, ac, b, bc = (int(value) for value in wire)
            self.wires.append([id_map[a], ac, id_map[b], bc])
        resolved: dict[str, ResolvedPort] = {}
        by_entity: dict[int, ResolvedPort] = {}
        for port in module.ports.values():
            new_entity = id_map[port.entity]
            position = next(
                _entity_position(entity)
                for entity in self.entities
                if int(entity["entity_number"]) == new_entity
            )
            item = ResolvedPort(
                name=port.name,
                module=module.name,
                direction=port.direction,
                entity=new_entity,
                connector=port.connector,
                color=port.color,
                signal=port.signal,
                shape=port.shape,
                modality=port.modality,
                position=position,
            )
            resolved[port.name] = item
            by_entity[port.name] = item
            self.ports[(module.name, port.name)] = item
        self._port_by_entity[id(next(iter(resolved.values())).entity)] = by_entity
        self.module_entity_maps[module.name] = id_map
        return resolved

    def module_entity(self, module: str, local_id: int) -> int:
        return self.module_entity_maps[module][local_id]

    def free_position(
        self,
        anchor: tuple[float, float],
        *,
        half: tuple[float, float],
        max_radius: float = 24.0,
    ) -> tuple[float, float]:
        return self._free_position(anchor, half=half, max_radius=max_radius)

    def free_integer_position(
        self,
        anchor: tuple[float, float],
        *,
        half: tuple[float, float],
        max_radius: float = 24.0,
    ) -> tuple[float, float]:
        """Find the nearest free 2x2-style centre on the integer tile grid."""

        base_x = round(anchor[0])
        base_y = round(anchor[1])
        steps = int(max_radius) + 1
        candidates: list[tuple[float, int, int]] = []
        for ix in range(-steps, steps + 1):
            for iy in range(-steps, steps + 1):
                x = base_x + ix
                y = base_y + iy
                distance = (x - anchor[0]) ** 2 + (y - anchor[1]) ** 2
                candidates.append((distance, x, y))
        candidates.sort()
        for _distance, x, y in candidates:
            if self.position_is_free((float(x), float(y)), half=half):
                return (float(x), float(y))
        raise ValueError("no free integer-grid position near anchor")

    def position_is_free(
        self,
        position: tuple[float, float],
        *,
        half: tuple[float, float],
    ) -> bool:
        box = (
            position[0] - half[0],
            position[1] - half[1],
            position[0] + half[0],
            position[1] + half[1],
        )
        return not any(_boxes_overlap(box, other) for other in self._occupied())

    def add_roboport(
        self,
        *,
        near: tuple[float, float],
        description: str,
    ) -> int:
        position = self.free_integer_position(near, half=(2.0, 2.0))
        entity_id = self._next_id
        self._next_id += 1
        self.entities.append(
            {
                "entity_number": entity_id,
                "name": "roboport",
                "position": {"x": position[0], "y": position[1]},
                "player_description": description,
            }
        )
        return entity_id

    def add_storage_chest(
        self,
        *,
        near: tuple[float, float],
        description: str,
    ) -> int:
        position = self._free_position(near, half=(0.5, 0.5))
        entity_id = self._next_id
        self._next_id += 1
        self.entities.append(
            {
                "entity_number": entity_id,
                "name": "storage-chest",
                "position": {"x": position[0], "y": position[1]},
                "player_description": description,
            }
        )
        return entity_id

    def port(self, module: str, name: str) -> ResolvedPort:
        return self.ports[(module, name)]

    def add_raw_entity(
        self,
        entity: Mapping[str, object],
    ) -> int:
        item = deepcopy(dict(entity))
        new_id = self._next_id
        self._next_id += 1
        item["entity_number"] = new_id
        self.entities.append(item)
        return new_id

    def _forbidden(self) -> tuple[tuple[float, float, float, float], ...]:
        boxes = []
        for entity in self.entities:
            left, top, right, bottom = _entity_box(entity)
            # The relay router consumes (left, right, top, bottom).
            boxes.append((left - 0.12, right + 0.12, top - 0.12, bottom + 0.12))
        return tuple(boxes)

    def _occupied(self) -> list[tuple[float, float, float, float]]:
        return [_entity_box(entity) for entity in self.entities]

    def _free_position(
        self,
        anchor: tuple[float, float],
        *,
        half: tuple[float, float],
        max_radius: float = 24.0,
    ) -> tuple[float, float]:
        occupied = self._occupied()
        # Arithmetic and decider combinators are 2x1 horizontal, so candidate centres use an
        # integer x and half-integer y. Search rings outward from the target marker.
        candidates: list[tuple[float, float, float]] = []
        steps = int(max_radius * 2) + 1
        for ix in range(-steps, steps + 1):
            for iy in range(-steps, steps + 1):
                x = round(anchor[0]) + ix
                y = round(anchor[1] - 0.5) + 0.5 + iy
                distance = (x - anchor[0]) ** 2 + (y - anchor[1]) ** 2
                candidates.append((distance, float(x), float(y)))
        candidates.sort()
        for _distance, x, y in candidates:
            box = (x - half[0], y - half[1], x + half[0], y + half[1])
            if any(_boxes_overlap(box, other) for other in occupied):
                continue
            return (x, y)
        raise ValueError("no free adapter position near anchor")

    def add_arithmetic(
        self,
        *,
        anchor: tuple[float, float],
        description: str,
        first_signal: tuple[str, str] | None,
        second_constant: int,
        output_signal: tuple[str, str] | None,
    ) -> Adapter:
        position = self._free_position(anchor, half=(1.0, 0.5))
        entity_id = self._next_id
        self._next_id += 1
        first: dict[str, str]
        if first_signal is None:
            first = {"type": "virtual", "name": "signal-each"}
        else:
            first = {"type": first_signal[0], "name": first_signal[1]}
        output: dict[str, str]
        if output_signal is None:
            output = {"type": "virtual", "name": "signal-each"}
        else:
            output = {"type": output_signal[0], "name": output_signal[1]}
        self.entities.append(
            {
                "entity_number": entity_id,
                "name": "arithmetic-combinator",
                "position": {"x": position[0], "y": position[1]},
                "direction": 4,
                "player_description": description,
                "control_behavior": {
                    "arithmetic_conditions": {
                        "operation": "+",
                        "first_signal": first,
                        "second_constant": second_constant,
                        "output_signal": output,
                    }
                },
            }
        )
        return Adapter(entity_id, "arithmetic", position)

    def add_valid_decider(
        self,
        *,
        anchor: tuple[float, float],
        description: str,
        first_signal: tuple[str, str],
        output_signal: tuple[str, str],
    ) -> Adapter:
        position = self._free_position(anchor, half=(1.0, 0.5))
        entity_id = self._next_id
        self._next_id += 1
        self.entities.append(
            {
                "entity_number": entity_id,
                "name": "decider-combinator",
                "position": {"x": position[0], "y": position[1]},
                "direction": 4,
                "player_description": description,
                "control_behavior": {
                    "decider_conditions": {
                        "conditions": [
                            {
                                "comparator": ">",
                                "first_signal": {
                                    "type": first_signal[0],
                                    "name": first_signal[1],
                                },
                                "constant": 0,
                            }
                        ],
                        "outputs": [
                            {
                                "signal": {
                                    "type": output_signal[0],
                                    "name": output_signal[1],
                                },
                                "copy_count_from_input": False,
                                "constant": 1,
                            }
                        ],
                    }
                },
            }
        )
        return Adapter(entity_id, "decider", position)

    def _synthetic_entity(self, point: WirePoint) -> object:
        if point.pin == "constant":
            return ConstantCombinator(point.entity)
        if point.pin == "input":
            return ArithmeticCombinator(
                point.entity, "+", Operand(constant=0), Operand(constant=0), False
            )
        return ArithmeticCombinator(
            point.entity, "+", Operand(constant=0), Operand(constant=0), False
        )

    def _synthetic_entity_for_adapter(self, adapter: Adapter) -> object:
        if adapter.kind == "arithmetic":
            return ArithmeticCombinator(
                adapter.entity, "+", Operand(constant=0), Operand(constant=0), False
            )
        return DeciderCombinator(
            adapter.entity,
            ">",
            Operand(constant=0),
            Operand(constant=0),
            SignalId("virtual", "signal-A"),
        )

    def route(
        self,
        source: WirePoint,
        target: WirePoint,
        color: Literal["red", "green"],
        *,
        source_adapter: Adapter | None = None,
        target_adapter: Adapter | None = None,
    ) -> None:
        entities: dict[int, object] = {}
        positions: dict[int, tuple[float, float]] = {}
        for point, adapter in ((source, source_adapter), (target, target_adapter)):
            if adapter is not None:
                entities[adapter.entity] = self._synthetic_entity_for_adapter(adapter)
            else:
                entities[point.entity] = self._synthetic_entity(point)
            positions[point.entity] = point.position
        circuit = PhysicalCircuit("compose")
        circuit.entities = list(entities.values())  # type: ignore[assignment]
        circuit.connections = [
            WireConnection(
                source.endpoint(),
                target.endpoint(),
                WireColor(color),
            )
        ]
        plan = route_wires(
            circuit,
            positions,
            safe_span=_SAFE_SPAN,
            relay_forbidden_areas=self._forbidden(),
            search_expansion_limit=_RELAY_SEARCH_LIMIT,
        )
        relay_map: dict[int, int] = {}
        for relay in plan.relays:
            new_id = self._next_id
            self._next_id += 1
            relay_map[relay.entity_id] = new_id
            self.entities.append(
                {
                    "entity_number": new_id,
                    "name": "constant-combinator",
                    "position": {
                        "x": relay.position[0],
                        "y": relay.position[1],
                    },
                    "player_description": relay.description,
                }
            )
        for wire in plan.wires:
            self._append_wire(
                relay_map.get(wire.source_entity, wire.source_entity),
                wire.source_connector_id,
                relay_map.get(wire.target_entity, wire.target_entity),
                wire.target_connector_id,
            )

    def _append_wire(self, a: int, ac: int, b: int, bc: int) -> None:
        if a > b:
            a, b = b, a
            ac, bc = bc, ac
        entry = [a, ac, b, bc]
        if entry not in self.wires:
            self.wires.append(entry)

    def _adapter_point(self, adapter: Adapter, pin: Pin) -> WirePoint:
        assert pin in ("input", "output")
        return WirePoint(adapter.entity, pin, adapter.position)

    def _wire_point(self, port: ResolvedPort) -> WirePoint:
        return WirePoint(port.entity, "constant", port.position)

    def _adapter_for_vector(
        self,
        *,
        near: tuple[float, float],
        description: str,
    ) -> Adapter:
        return self.add_arithmetic(
            anchor=near,
            description=description,
            first_signal=None,
            second_constant=0,
            output_signal=None,
        )

    def _adapter_for_scalar(
        self,
        *,
        near: tuple[float, float],
        description: str,
        source_signal: tuple[str, str],
        target_signal: tuple[str, str],
    ) -> Adapter:
        return self.add_arithmetic(
            anchor=near,
            description=description,
            first_signal=source_signal,
            second_constant=0,
            output_signal=target_signal,
        )

    def connect_level(
        self,
        source: ResolvedPort,
        target: ResolvedPort,
        *,
        description: str,
    ) -> None:
        """Connect one Level port to another, preserving shape and mapped signal lane."""

        if source.direction != "output" or target.direction != "input":
            raise ValueError("level connection requires an output and an input")
        if source.shape != target.shape:
            raise ValueError("level connection shape mismatch")
        source_point = self._wire_point(source)
        target_point = self._wire_point(target)
        if source.shape == "vector":
            if source.color == target.color:
                self.route(source_point, target_point, target.color)
                return
            adapter = self._adapter_for_vector(
                near=target.position,
                description=f"compose vector transfer {description}",
            )
            self.route(
                source_point,
                self._adapter_point(adapter, "input"),
                source.color,
                target_adapter=adapter,
            )
            self.route(self._adapter_point(adapter, "output"), target_point, target.color)
            return
        if source.signal is None or target.signal is None:
            raise ValueError("scalar level connection requires both signals")
        if source.signal == target.signal and source.color == target.color:
            self.route(source_point, target_point, target.color)
            return
        adapter = self._adapter_for_scalar(
            near=target.position,
            description=f"compose scalar transfer {description}",
            source_signal=source.signal,
            target_signal=target.signal,
        )
        self.route(
            source_point,
            self._adapter_point(adapter, "input"),
            source.color,
            target_adapter=adapter,
        )
        self.route(self._adapter_point(adapter, "output"), target_point, target.color)

    def connect_vector_total(
        self,
        source: ResolvedPort,
        target: ResolvedPort,
        *,
        description: str,
    ) -> None:
        """Sum an open vector into one scalar target lane with a single ``each + 0`` stage."""

        if source.direction != "output" or target.direction != "input":
            raise ValueError("vector total requires an output and an input")
        if source.shape != "vector" or target.shape != "scalar" or target.signal is None:
            raise ValueError("vector total requires a vector source and scalar target")
        adapter = self.add_arithmetic(
            anchor=target.position,
            description=f"compose vector total {description}",
            first_signal=None,
            second_constant=0,
            output_signal=target.signal,
        )
        self.route(
            self._wire_point(source),
            self._adapter_point(adapter, "input"),
            source.color,
            target_adapter=adapter,
        )
        self.route(
            self._adapter_point(adapter, "output"),
            self._wire_point(target),
            target.color,
        )

    def connect_event_pair(
        self,
        source_payload: ResolvedPort,
        source_valid: ResolvedPort | None,
        target_payload: ResolvedPort,
        target_valid: ResolvedPort,
        *,
        description: str,
        valid_generated_from_payload: bool = False,
    ) -> None:
        """Connect an Event payload/valid pair with equal adapter latency.

        When ``valid_generated_from_payload`` is true the source has only a native payload pulse;
        an occurrence token ``payload > 0`` is generated from it. Payload mapping and token
        generation both pay one adapter gate, so the pair stays aligned.
        """

        if (
            source_payload.shape != "vector" or target_payload.shape != "vector"
        ) and source_payload.shape != target_payload.shape:
            raise ValueError("event payload shapes differ")
        payload_point = self._wire_point(source_payload)
        target_payload_point = self._wire_point(target_payload)
        target_valid_point = self._wire_point(target_valid)

        payload_latency = 0
        valid_latency = 0
        payload_adapter: Adapter | None = None
        valid_adapter: Adapter | None = None
        vector_payload = source_payload.shape == "vector"
        if vector_payload:
            if source_payload.color != target_payload.color:
                payload_latency = 1
        else:
            if (
                source_payload.signal != target_payload.signal
                or source_payload.color != target_payload.color
            ):
                payload_latency = 1
        if valid_generated_from_payload:
            valid_latency = 1
            if source_payload.signal is None or target_valid.signal is None:
                raise ValueError("generated event valid requires scalar payload and valid lanes")
            valid_adapter = self.add_valid_decider(
                anchor=target_valid.position,
                description=f"compose event valid {description}",
                first_signal=source_payload.signal,
                output_signal=target_valid.signal,
            )
        else:
            if source_valid is None:
                raise ValueError("event connection requires a valid source")
            if (
                source_valid.signal != target_valid.signal
                or source_valid.color != target_valid.color
            ):
                valid_latency = 1

        latency = max(payload_latency, valid_latency)
        if payload_latency < latency:
            if vector_payload:
                payload_adapter = self._adapter_for_vector(
                    near=target_payload.position,
                    description=f"compose event payload delay {description}",
                )
            else:
                if source_payload.signal is None or target_payload.signal is None:
                    raise ValueError("scalar event payload requires signal lanes")
                payload_adapter = self._adapter_for_scalar(
                    near=target_payload.position,
                    description=f"compose event payload delay {description}",
                    source_signal=source_payload.signal,
                    target_signal=target_payload.signal,
                )
        elif payload_latency and payload_adapter is None:
            if vector_payload:
                payload_adapter = self._adapter_for_vector(
                    near=target_payload.position,
                    description=f"compose event payload {description}",
                )
            else:
                assert source_payload.signal is not None and target_payload.signal is not None
                payload_adapter = self._adapter_for_scalar(
                    near=target_payload.position,
                    description=f"compose event payload {description}",
                    source_signal=source_payload.signal,
                    target_signal=target_payload.signal,
                )

        if valid_latency < latency and valid_adapter is None:
            assert source_valid is not None and source_valid.signal is not None
            assert target_valid.signal is not None
            valid_adapter = self._adapter_for_scalar(
                near=target_valid.position,
                description=f"compose event valid delay {description}",
                source_signal=source_valid.signal,
                target_signal=target_valid.signal,
            )
        elif valid_latency and valid_adapter is None:
            assert source_valid is not None and source_valid.signal is not None
            assert target_valid.signal is not None
            valid_adapter = self._adapter_for_scalar(
                near=target_valid.position,
                description=f"compose event valid {description}",
                source_signal=source_valid.signal,
                target_signal=target_valid.signal,
            )

        if payload_adapter is not None:
            self.route(
                payload_point,
                self._adapter_point(payload_adapter, "input"),
                source_payload.color,
                target_adapter=payload_adapter,
            )
            self.route(
                self._adapter_point(payload_adapter, "output"),
                target_payload_point,
                target_payload.color,
            )
        else:
            self.route(payload_point, target_payload_point, target_payload.color)

        if valid_generated_from_payload:
            assert valid_adapter is not None
            self.route(
                payload_point,
                self._adapter_point(valid_adapter, "input"),
                source_payload.color,
                target_adapter=valid_adapter,
            )
            self.route(
                self._adapter_point(valid_adapter, "output"),
                target_valid_point,
                target_valid.color,
            )
        elif valid_adapter is not None:
            assert source_valid is not None
            self.route(
                self._wire_point(source_valid),
                self._adapter_point(valid_adapter, "input"),
                source_valid.color,
                target_adapter=valid_adapter,
            )
            self.route(
                self._adapter_point(valid_adapter, "output"),
                target_valid_point,
                target_valid.color,
            )
        else:
            assert source_valid is not None
            self.route(self._wire_point(source_valid), target_valid_point, target_valid.color)

    def blueprint(self, label: str) -> dict[str, object]:
        wires = sorted({tuple(wire) for wire in self.wires})
        inner: dict[str, object] = {
            "item": "blueprint",
            "label": label,
            "version": 562949955518464,
            "entities": self.entities,
        }
        if wires:
            inner["wires"] = [list(wire) for wire in wires]
        return inner
