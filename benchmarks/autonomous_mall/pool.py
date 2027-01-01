"""Build a tileable autonomous worker pool blueprint with real assemblers and logistics.

The pool composes four kinds of independently compiled/typed artifacts:

* one shared periodic dispatcher module (four-phase grant + anonymous aggregates);
* one repeated periodic worker-control cell per slot, each wired to its own typed
  ``AssemblerDevice`` (split feeder/machine enable);
* one Event reporter module that tags each native finish pulse with the cell's recipe identity;
* one Event completion bus that keeps lossless per-worker and shared additive totals.

The blueprint also contains the logistic infrastructure needed for real robots: a roboport
stock reader, extra network roboports for coverage, storage chests for the declared starting
stock and requester chests configured to trash unrequested items.

All recipe choices, targets and scheduling policy remain outside this module.
"""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from math import floor, hypot

from factorio_circuit import compile_circuit
from factorio_circuit.devices import AssemblerDevice, RoboportStockReaderDevice
from factorio_circuit.devices._blueprint import encode_blueprint
from factorio_circuit.production import (
    DEFAULT_DRAIN_STEPS,
    DEFAULT_SETTLE_STEPS,
    WORKER_CELL_PLACEMENT,
    build_completion_bus,
    build_completion_reporters,
    build_worker_cell,
    build_worker_dispatcher,
)
from tools.factorio_test.fixture import PortBinding, SignalRef

from .assembly import (
    BlueprintBuilder,
    Module,
    ResolvedPort,
    compiled_module,
    device_module,
    module_bounds,
)

LINK_DISTANCE = 42.0
ROBOPORT_COVERAGE = 24.0


@dataclass(frozen=True, slots=True)
class WorkerPoolBlueprint:
    blueprint_string: str
    controller_ports: tuple[PortBinding, ...]
    diagnostic_ports: tuple[PortBinding, ...]
    machine_entities: tuple[int, ...]
    requester_entities: tuple[int, ...]
    provider_entities: tuple[int, ...]
    input_inserter_entities: tuple[int, ...]
    output_inserter_entities: tuple[int, ...]
    roboport_entity: int
    storage_entities: tuple[int, ...]
    extra_roboport_entities: tuple[int, ...]

    @property
    def all_ports(self) -> tuple[PortBinding, ...]:
        return (*self.controller_ports, *self.diagnostic_ports)


_MARKER_ANNOTATION = re.compile(
    r"^\[FCC #(?P<entity_id>[1-9][0-9]*) \| marker\] "
    r"(?P<direction>INPUT|OUTPUT) (?P<name>.+?) —(?P<rest>.*)$"
)


def _normalize_public_markers(
    builder: BlueprintBuilder,
    ports: Sequence[PortBinding],
) -> None:
    """Keep only the pool's exposed ports as blueprint public markers.

    Composed modules retain their own public markers. Internal module ports would otherwise
    collide in the flat blueprint namespace (for example every worker cell has a ``valid``
    input). Rename exposed markers to the pool's public port names and demote the rest to
    ordinary descriptions so the serialized public-port contract is unambiguous.
    """

    names: dict[int, str] = {}
    directions: dict[int, str] = {}
    for port in ports:
        existing = names.setdefault(port.entity, port.name)
        if existing != port.name:
            raise ValueError(
                f"entity {port.entity} cannot expose two public ports: "
                f"{existing!r} and {port.name!r}"
            )
        directions[port.entity] = port.direction
    for entity in builder.entities:
        description = entity.get("player_description")
        if not isinstance(description, str):
            continue
        match = _MARKER_ANNOTATION.match(description)
        if match is None:
            continue
        entity_id = int(match.group("entity_id"))
        if entity_id != int(str(entity["entity_number"])):
            raise ValueError(
                f"marker annotation entity {entity_id} does not match "
                f"entity {entity['entity_number']}"
            )
        rest = str(match.group("rest"))
        public = names.get(entity_id)
        if public is None:
            entity["player_description"] = f"internal port {match.group('name')} —{rest}"
            continue
        entity["player_description"] = (
            f"[FCC #{entity_id} | marker] {directions[entity_id].upper()} {public} —{rest}"
        )


@cache
def _compiled_modules(
    worker_count: int,
    settle_steps: int,
    drain_steps: int,
) -> tuple[Module, Module, Module, Module, Module]:
    dispatcher = compiled_module(
        "dispatcher", compile_circuit(build_worker_dispatcher(worker_count))
    )
    cell = compiled_module(
        "cell-template",
        compile_circuit(
            build_worker_cell(
                settle_steps=settle_steps,
                drain_steps=drain_steps,
            ),
            placement=WORKER_CELL_PLACEMENT,
        ),
    )
    reporters = compiled_module(
        "reporters", compile_circuit(build_completion_reporters(worker_count))
    )
    bus = compiled_module("bus", compile_circuit(build_completion_bus(worker_count)))
    return dispatcher, cell, reporters, bus, cell


@cache
def _device_templates(
    separate_feed_enable: bool,
    trash_not_requested: bool,
    provider_prototype: str,
) -> tuple[Module, Module]:
    assembler = device_module(
        "assembler",
        AssemblerDevice(
            separate_feed_enable=separate_feed_enable,
            trash_not_requested=trash_not_requested,
            read_contents=True,
            read_feeder_hand=True,
            provider_prototype=provider_prototype,
        ).build(),
    )
    reader = device_module(
        "stock-reader",
        RoboportStockReaderDevice(label="Autonomous mall stock reader").build(),
    )
    return assembler, reader


def _named_module(template: Module, name: str) -> Module:
    return Module(name=name, blueprint=template.blueprint, ports=template.ports)


def _port_binding(
    port: ResolvedPort,
    *,
    name: str | None = None,
) -> PortBinding:
    signal = None if port.signal is None else SignalRef(port.signal[0], port.signal[1])
    return PortBinding(
        name=name or port.name,
        direction=port.direction,
        entity=port.entity,
        connector=port.connector,
        color=port.color,
        signal=signal,
    )


def _roboport_position(builder: BlueprintBuilder, entity_id: int) -> tuple[float, float]:
    for entity in builder.entities:
        if int(entity["entity_number"]) == entity_id:
            position = entity["position"]
            assert isinstance(position, dict)
            return (float(position["x"]), float(position["y"]))
    raise KeyError(entity_id)


def _connect_roboports(builder: BlueprintBuilder, roboports: list[int]) -> None:
    positions = {entity_id: _roboport_position(builder, entity_id) for entity_id in roboports}
    for _ in range(64):
        remaining = set(roboports)
        components: list[set[int]] = []
        while remaining:
            start = remaining.pop()
            component = {start}
            queue = deque([start])
            while queue:
                current = queue.popleft()
                current_position = positions[current]
                for candidate in list(remaining):
                    candidate_position = positions[candidate]
                    if (
                        hypot(
                            current_position[0] - candidate_position[0],
                            current_position[1] - candidate_position[1],
                        )
                        <= LINK_DISTANCE
                    ):
                        remaining.remove(candidate)
                        component.add(candidate)
                        queue.append(candidate)
            components.append(component)
        if len(components) == 1:
            return
        # Add one roboport near the closest pair between the two nearest components.
        best: tuple[float, int, int] | None = None
        for left_index, left in enumerate(components):
            for right in components[left_index + 1 :]:
                for a in left:
                    for b in right:
                        ax, ay = positions[a]
                        bx, by = positions[b]
                        distance = hypot(ax - bx, ay - by)
                        if best is None or distance < best[0]:
                            best = (distance, a, b)
        assert best is not None
        _distance, a, b = best
        ax, ay = positions[a]
        bx, by = positions[b]
        new_id = builder.add_roboport(
            near=((ax + bx) / 2.0, (ay + by) / 2.0),
            description="Autonomous mall network bridge roboport",
        )
        roboports.append(new_id)
        positions[new_id] = _roboport_position(builder, new_id)
    raise RuntimeError("could not connect all roboports")


def _ensure_chest_coverage(
    builder: BlueprintBuilder,
    roboports: list[int],
    chests: list[int],
) -> None:
    positions = {entity_id: _roboport_position(builder, entity_id) for entity_id in roboports}
    chest_positions = {entity_id: _roboport_position(builder, entity_id) for entity_id in chests}
    for cx, cy in chest_positions.values():
        if any(hypot(cx - rx, cy - ry) <= ROBOPORT_COVERAGE for rx, ry in positions.values()):
            continue
        new_id = builder.add_roboport(
            near=(cx, cy),
            description="Autonomous mall coverage roboport",
        )
        roboports.append(new_id)
        positions[new_id] = _roboport_position(builder, new_id)
    _connect_roboports(builder, roboports)


def _entity_center(entity: Mapping[str, object]) -> tuple[float, float]:
    position = entity["position"]
    assert isinstance(position, Mapping)
    return (float(position["x"]), float(position["y"]))


def _nearest_free_source(
    builder: BlueprintBuilder,
    center: tuple[float, float],
) -> tuple[float, float] | None:
    """Find the nearest free half-grid energy-interface centre within supply reach.

    The substation supply area is a nine-tile square. Factorio accepts a 2x2 hidden
    electric-energy-interface on the half-tile grid, so half-tile centres give the dense
    worker layouts enough free sites; one in-range source may feed several substations.
    """

    offsets: list[tuple[float, float, float]] = []
    steps = 18
    for ix in range(-steps, steps + 1):
        for iy in range(-steps, steps + 1):
            dx = ix * 0.5
            dy = iy * 0.5
            if abs(dx) > 9.0 or abs(dy) > 9.0:
                continue
            if abs(dx) < 1.8 and abs(dy) < 1.8:
                # The upcoming substation occupies this neighbourhood.
                continue
            offsets.append((dx * dx + dy * dy, dx, dy))
    offsets.sort()
    for _distance, dx, dy in offsets:
        position = (center[0] + dx, center[1] + dy)
        if builder.position_is_free(position, half=(0.9, 0.9)):
            return position
    return None


def _add_power_infrastructure(builder: BlueprintBuilder) -> None:
    """Cover every declared entity with deterministic substations and local energy sources."""

    entities = list(builder.entities)
    if not entities:
        return
    positions = {int(entity["entity_number"]): _entity_center(entity) for entity in entities}
    min_x = min(x for x, _y in positions.values())
    max_x = max(x for x, _y in positions.values())
    min_y = min(y for _x, y in positions.values())
    max_y = max(y for _x, y in positions.values())

    candidates: list[tuple[tuple[float, float], frozenset[int]]] = []
    for x in range(floor(min_x) - 8, math.ceil(max_x) + 9):
        for y in range(math.floor(min_y) - 8, math.ceil(max_y) + 9):
            for offset in (0.0,):
                center = (x + offset, y + offset)
                if not builder.position_is_free(center, half=(0.7, 0.7)):
                    continue
                covered = frozenset(
                    entity_id
                    for entity_id, (ex, ey) in positions.items()
                    if abs(ex - center[0]) <= 8.5 and abs(ey - center[1]) <= 8.5
                )
                if covered:
                    candidates.append((center, covered))

    # Composed modules may already carry their own power infrastructure. Seed coverage and
    # sources from existing substations so added hardware only needs incremental power rather
    # than a duplicate grid over already-powered modules.
    existing_substations = [
        int(entity["entity_number"]) for entity in entities if entity.get("name") == "substation"
    ]
    existing_sources = [
        _entity_center(entity)
        for entity in entities
        if entity.get("name") == "electric-energy-interface"
    ]
    covered = {
        entity_id
        for substation_id in existing_substations
        for entity_id, (ex, ey) in positions.items()
        if abs(ex - positions[substation_id][0]) <= 8.5
        and abs(ey - positions[substation_id][1]) <= 8.5
    }
    substations: list[int] = list(existing_substations)
    while len(covered) < len(positions):
        best_index = -1
        best_gain = 0
        best_coverage: frozenset[int] = frozenset()
        for index, (_center, candidate_coverage) in enumerate(candidates):
            gain = len(candidate_coverage - covered)
            if gain > best_gain:
                best_index = index
                best_gain = gain
                best_coverage = candidate_coverage
        if best_index >= 0 and best_gain > 0:
            center, _coverage = candidates[best_index]
        else:
            # Integer-grid sites can be exhausted in a dense cell. Substations are accepted
            # on the half-tile grid, so use the best free half-grid site around the first
            # uncovered entity instead of failing the whole pool.
            missing = next(entity_id for entity_id in positions if entity_id not in covered)
            tx, ty = positions[missing]
            best_center: tuple[float, float] | None = None
            best_fallback_gain = 0
            best_fallback_coverage: frozenset[int] = frozenset()
            for ix in range(math.floor((tx - 8.5) * 2), math.ceil((tx + 8.5) * 2) + 1):
                for iy in range(math.floor((ty - 8.5) * 2), math.ceil((ty + 8.5) * 2) + 1):
                    candidate_center = (ix * 0.5, iy * 0.5)
                    if not builder.position_is_free(candidate_center, half=(0.7, 0.7)):
                        continue
                    candidate_coverage = frozenset(
                        entity_id
                        for entity_id, (ex, ey) in positions.items()
                        if abs(ex - candidate_center[0]) <= 8.5
                        and abs(ey - candidate_center[1]) <= 8.5
                    )
                    gain = len(candidate_coverage - covered)
                    if gain > best_fallback_gain:
                        best_center = candidate_center
                        best_fallback_gain = gain
                        best_fallback_coverage = candidate_coverage
            if best_center is None or best_fallback_gain <= 0:
                raise RuntimeError(
                    f"could not place a substation covering entity {missing} at "
                    f"{positions[missing]}"
                )
            center = best_center
            best_coverage = best_fallback_coverage
        entity_id = builder.add_raw_entity(
            {
                "name": "substation",
                "position": {"x": center[0], "y": center[1]},
                "player_description": "Autonomous mall power substation",
            }
        )
        substations.append(entity_id)
        covered.update(best_coverage)
        new_box = (center[0] - 0.7, center[1] - 0.7, center[0] + 0.7, center[1] + 0.7)
        candidates = [
            (candidate_center, candidate_coverage)
            for candidate_center, candidate_coverage in candidates
            if not (
                candidate_center[0] + 0.7 > new_box[0]
                and candidate_center[0] - 0.7 < new_box[2]
                and candidate_center[1] + 0.7 > new_box[1]
                and candidate_center[1] - 0.7 < new_box[3]
            )
        ]

    sources: list[tuple[float, float]] = list(existing_sources)
    for substation in substations:
        substation_position = _entity_center(
            next(
                entity for entity in builder.entities if int(entity["entity_number"]) == substation
            )
        )
        if any(
            abs(source[0] - substation_position[0]) <= 9.0
            and abs(source[1] - substation_position[1]) <= 9.0
            for source in sources
        ):
            # A source inside the measured supply square feeds every substation whose square
            # contains it; dense layouts need not pay for one source per substation.
            continue
        position = _nearest_free_source(builder, substation_position)
        if position is None:
            raise RuntimeError(
                "energy interface cannot be placed within substation supply area near "
                f"{substation_position}"
            )
        builder.add_raw_entity(
            {
                "name": "electric-energy-interface",
                "position": {"x": position[0], "y": position[1]},
                "player_description": "Autonomous mall power source",
            }
        )
        sources.append(position)


@cache
def build_worker_pool(
    worker_count: int,
    *,
    settle_steps: int = DEFAULT_SETTLE_STEPS,
    drain_steps: int = DEFAULT_DRAIN_STEPS,
    separate_feed_enable: bool = True,
    trash_not_requested: bool = True,
    provider_prototype: str = "passive-provider-chest",
    label: str | None = None,
) -> WorkerPoolBlueprint:
    """Compose one, two or four workers into a single importable blueprint."""

    if isinstance(worker_count, bool) or not isinstance(worker_count, int) or worker_count <= 0:
        raise ValueError("worker_count must be a positive integer")
    dispatcher, cell_template, reporters, bus, _unused = _compiled_modules(
        worker_count, settle_steps, drain_steps
    )
    assembler_template, reader = _device_templates(
        separate_feed_enable, trash_not_requested, provider_prototype
    )

    builder = BlueprintBuilder()
    dispatcher_size = module_bounds(dispatcher)
    reporter_size = module_bounds(reporters)
    bus_size = module_bounds(bus)
    cell_size = module_bounds(cell_template)
    assembler_size = module_bounds(assembler_template)
    reader_size = module_bounds(reader)

    disp_w = dispatcher_size[2] - dispatcher_size[0]
    disp_h = dispatcher_size[3] - dispatcher_size[1]
    rep_w = reporter_size[2] - reporter_size[0]
    rep_h = reporter_size[3] - reporter_size[1]
    bus_w = bus_size[2] - bus_size[0]
    bus_h = bus_size[3] - bus_size[1]
    reader_w = reader_size[2] - reader_size[0]
    reader_h = reader_size[3] - reader_size[1]

    builder.add_module(dispatcher, (0.0, 0.0))
    reporter_origin = (disp_w + 14.0, 0.0)
    builder.add_module(reporters, reporter_origin)
    bus_origin = (reporter_origin[0] + rep_w + 14.0, 0.0)
    builder.add_module(bus, bus_origin)
    reader_origin = (bus_origin[0] + bus_w + 14.0, 0.0)
    builder.add_module(reader, reader_origin)
    stock_reader_roboport = builder.module_entity("stock-reader", 2)

    # A second roboport in the same network publishes robot statistics through its own dock.
    # The public controller can therefore tell when all logistic robots are idle and public
    # stock/inventory visibility has settled, without inspecting private worker state.
    robots_anchor = (reader_origin[0] + reader_w + 6.0, 0.5)
    robots_roboport_position = builder.free_position(robots_anchor, half=(2.0, 2.0))
    robots_roboport = builder.add_raw_entity(
        {
            "name": "roboport",
            "position": {
                "x": robots_roboport_position[0],
                "y": robots_roboport_position[1],
            },
            "player_description": "Autonomous mall robot statistics roboport",
            "control_behavior": {
                "output_networks": {"red": True, "green": False},
                "read_items_mode": 0,
                "read_robot_stats": True,
                "available_logistic_output_signal": {
                    "type": "virtual",
                    "name": "signal-A",
                },
                "total_logistic_output_signal": {
                    "type": "virtual",
                    "name": "signal-B",
                },
                "available_construction_output_signal": {
                    "type": "virtual",
                    "name": "signal-C",
                },
                "total_construction_output_signal": {
                    "type": "virtual",
                    "name": "signal-D",
                },
            },
        }
    )
    robots_dock_position = builder.free_position(
        (robots_roboport_position[0] + 3.5, robots_roboport_position[1] + 0.5),
        half=(0.5, 0.5),
    )
    robots_dock = builder.add_raw_entity(
        {
            "name": "constant-combinator",
            "position": {"x": robots_dock_position[0], "y": robots_dock_position[1]},
            "player_description": "Autonomous mall robot statistics output dock",
        }
    )
    builder._append_wire(robots_dock, 1, robots_roboport, 1)

    top_height = max(disp_h, rep_h, bus_h, reader_h)
    cell_w = cell_size[2] - cell_size[0]
    cell_h = cell_size[3] - cell_size[1]
    asm_w = assembler_size[2] - assembler_size[0]
    asm_h = assembler_size[3] - assembler_size[1]
    cell_device_gap = 6.0
    block_width = cell_w + cell_device_gap + asm_w
    block_height = max(cell_h, asm_h)
    columns = min(worker_count, 2)
    horizontal_gap = 8.0
    vertical_gap = 16.0
    first_row_y = top_height + 36.0

    cell_names = [f"worker{index}" for index in range(worker_count)]
    assembler_names = [f"assembler{index}" for index in range(worker_count)]
    roboports: list[int] = [stock_reader_roboport, robots_roboport]
    chest_ids: list[int] = []
    storage_entities: list[int] = []
    extra_roboports: list[int] = []
    machine_entities: list[int] = []
    requester_entities: list[int] = []
    provider_entities: list[int] = []
    input_inserter_entities: list[int] = []
    output_inserter_entities: list[int] = []

    for index in range(worker_count):
        column = index % columns
        row = index // columns
        block_x = column * (block_width + horizontal_gap)
        block_y = first_row_y + row * (block_height + vertical_gap)
        cell = _named_module(cell_template, cell_names[index])
        assembler = _named_module(assembler_template, assembler_names[index])
        # Alternate the control/device order so neighbouring workers' logistics hardware stays
        # adjacent; this shortens robot travel within the tileable pool.
        if index % 2 == 0:
            cell_origin = (block_x, block_y)
            assembler_origin = (block_x + cell_w + cell_device_gap, block_y)
        else:
            assembler_origin = (block_x, block_y)
            cell_origin = (block_x + asm_w + cell_device_gap, block_y)
        builder.add_module(cell, cell_origin)
        builder.add_module(assembler, assembler_origin)
        machine_entities.append(builder.module_entity(assembler_names[index], 5))
        requester_entities.append(builder.module_entity(assembler_names[index], 16))
        provider_entities.append(builder.module_entity(assembler_names[index], 19))
        input_inserter_entities.append(builder.module_entity(assembler_names[index], 17))
        output_inserter_entities.append(builder.module_entity(assembler_names[index], 18))
        chest_ids.extend((requester_entities[-1], provider_entities[-1]))
        # Local network coverage near the machine's logistic chests.
        device_x = assembler_origin[0] + (assembler_size[0] + assembler_size[2]) / 2.0
        device_y = assembler_origin[1] + (assembler_size[1] + assembler_size[3]) / 2.0
        roboport = builder.add_roboport(
            near=(device_x, device_y - asm_h / 2.0 - 2.0),
            description=f"Autonomous mall cell {index} roboport",
        )
        roboports.append(roboport)
        extra_roboports.append(roboport)
        storage = builder.add_storage_chest(
            near=(device_x, device_y + asm_h / 2.0 + 2.0),
            description=f"Autonomous mall cell {index} storage chest",
        )
        storage_entities.append(storage)

    _ensure_chest_coverage(builder, roboports, chest_ids)

    # Place power before inter-module signal wiring. Compiler placement reserves 2x2 corridor
    # footprints for substations; claiming those sites first keeps dense modules powered while
    # route relays use the remaining working space.
    _add_power_infrastructure(builder)

    # Internal signal wiring.
    for index in range(worker_count):
        cell_name = cell_names[index]
        assembler_name = assembler_names[index]
        builder.connect_level(
            builder.port("dispatcher", f"selected_{index}"),
            builder.port(cell_name, "selected"),
            description=f"worker {index} selection",
        )
        builder.connect_level(
            builder.port("dispatcher", "offer_out"),
            builder.port(cell_name, "job"),
            description=f"worker {index} job",
        )
        builder.connect_level(
            builder.port("dispatcher", "valid_out"),
            builder.port(cell_name, "valid"),
            description=f"worker {index} valid",
        )
        builder.connect_level(
            builder.port(cell_name, "accepted"),
            builder.port("dispatcher", f"accepted_{index}"),
            description=f"worker {index} receipt",
        )
        builder.connect_level(
            builder.port(cell_name, "ready"),
            builder.port("dispatcher", f"ready_{index}"),
            description=f"worker {index} readiness",
        )
        builder.connect_level(
            builder.port(cell_name, "recipe"),
            builder.port(assembler_name, "recipe"),
            description=f"worker {index} recipe",
        )
        builder.connect_level(
            builder.port(cell_name, "report_recipe"),
            builder.port("reporters", f"identity_{index}"),
            description=f"worker {index} report identity",
        )
        builder.connect_level(
            builder.port(cell_name, "enable"),
            builder.port(assembler_name, "enable"),
            description=f"worker {index} machine enable",
        )
        if separate_feed_enable:
            builder.connect_level(
                builder.port(cell_name, "feeder_enable"),
                builder.port(assembler_name, "feeder_enable"),
                description=f"worker {index} feeder enable",
            )
        builder.connect_level(
            builder.port(cell_name, "demand"),
            builder.port(assembler_name, "requester_demand"),
            description=f"worker {index} requester demand",
        )
        builder.connect_level(
            builder.port(assembler_name, "ingredients"),
            builder.port(cell_name, "ingredients"),
            description=f"worker {index} ingredient readback",
        )
        builder.connect_level(
            builder.port(assembler_name, "working"),
            builder.port(cell_name, "working"),
            description=f"worker {index} working",
        )
        builder.connect_level(
            builder.port(assembler_name, "feeder_contents"),
            builder.port(cell_name, "feeder_contents"),
            description=f"worker {index} feeder hand",
        )
        builder.connect_vector_total(
            builder.port(cell_name, "remaining_work"),
            builder.port(cell_name, "remaining_count"),
            description=f"worker {index} remaining craft count",
        )
        builder.connect_event_pair(
            builder.port(assembler_name, "finished"),
            None,
            builder.port("reporters", f"finished_{index}"),
            builder.port("reporters", f"finished_{index}__valid"),
            description=f"worker {index} native finish",
            valid_generated_from_payload=True,
        )
        builder.connect_event_pair(
            builder.port("reporters", f"report_{index}"),
            builder.port("reporters", f"report_{index}__valid"),
            builder.port("bus", f"report_{index}"),
            builder.port("bus", f"report_{index}__valid"),
            description=f"worker {index} completion report",
        )
        builder.connect_level(
            builder.port("bus", f"completed_{index}"),
            builder.port(cell_name, "completed"),
            description=f"worker {index} completed total",
        )

    # Internal signal wiring adds relay constant combinators after the first power pass. Cover
    # those new consumers too; otherwise their circuit wires can be unpowered even though the
    # module hardware itself is covered.
    _add_power_infrastructure(builder)

    controller_ports: list[PortBinding] = [
        _port_binding(builder.port("dispatcher", "request"), name="request"),
        _port_binding(builder.port("dispatcher", "offer"), name="offer"),
        _port_binding(builder.port("dispatcher", "valid"), name="valid"),
        _port_binding(builder.port("dispatcher", "accepted"), name="accepted"),
        _port_binding(builder.port("dispatcher", "available"), name="available"),
        _port_binding(builder.port("bus", "finished"), name="finished"),
        _port_binding(builder.port("bus", "finished__valid"), name="finished_valid"),
        _port_binding(builder.port("bus", "finished_total"), name="finished_total"),
        _port_binding(builder.port("stock-reader", "stock"), name="stock"),
        PortBinding(
            name="robots",
            direction="output",
            entity=robots_dock,
            connector=1,
            color="red",
            signal=None,
        ),
    ]
    diagnostic_ports: list[PortBinding] = [
        _port_binding(builder.port("dispatcher", "owner"), name="owner"),
    ]
    for index in range(worker_count):
        cell_name = cell_names[index]
        assembler_name = assembler_names[index]
        diagnostic_ports.extend(
            [
                _port_binding(builder.port(cell_name, "ready"), name=f"ready_{index}"),
                _port_binding(builder.port(cell_name, "accepted"), name=f"accepted_{index}"),
                _port_binding(builder.port(cell_name, "recipe"), name=f"recipe_{index}"),
                _port_binding(builder.port(cell_name, "enable"), name=f"enable_{index}"),
                _port_binding(
                    builder.port(cell_name, "feeder_enable"),
                    name=f"feeder_enable_{index}",
                ),
                _port_binding(builder.port(cell_name, "demand"), name=f"demand_{index}"),
                _port_binding(
                    builder.port(cell_name, "remaining_work"),
                    name=f"remaining_work_{index}",
                ),
                _port_binding(builder.port("bus", f"completed_{index}"), name=f"completed_{index}"),
                _port_binding(
                    builder.port(assembler_name, "requester_contents"),
                    name=f"requester_contents_{index}",
                ),
                _port_binding(
                    builder.port(assembler_name, "provider_contents"),
                    name=f"provider_contents_{index}",
                ),
                _port_binding(
                    builder.port(assembler_name, "working"),
                    name=f"working_{index}",
                ),
            ]
        )

    _normalize_public_markers(builder, (*controller_ports, *diagnostic_ports))

    inner = builder.blueprint(label or f"Autonomous worker pool — {worker_count} workers")
    return WorkerPoolBlueprint(
        blueprint_string=encode_blueprint(inner),
        controller_ports=tuple(controller_ports),
        diagnostic_ports=tuple(diagnostic_ports),
        machine_entities=tuple(machine_entities),
        requester_entities=tuple(requester_entities),
        provider_entities=tuple(provider_entities),
        input_inserter_entities=tuple(input_inserter_entities),
        output_inserter_entities=tuple(output_inserter_entities),
        roboport_entity=stock_reader_roboport,
        storage_entities=tuple(storage_entities),
        extra_roboport_entities=tuple(extra_roboports),
    )


def pool_prototype_specs():
    """Explicit prototype geometry for independent checks of a composed pool."""

    from factorio_circuit.blueprint.verify import BlueprintPrototypeSpec, compiler_prototype_specs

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
        "passive-provider-chest": (0.5, 0.5),
        "storage-chest": (0.5, 0.5),
        "bulk-inserter": (0.5, 0.5),
        "roboport": (2.0, 2.0),
        "substation": (0.7, 0.7),
        "electric-energy-interface": (0.9, 0.9),
        "small-lamp": (0.5, 0.5),
    }.items():
        specs[name] = BlueprintPrototypeSpec(half_extent, frozenset({1, 2}), maximum_wire_span=9.0)
    return specs


def port_map_json(pool: WorkerPoolBlueprint) -> dict[str, object]:
    def binding(port: PortBinding) -> dict[str, object]:
        return {
            "direction": port.direction,
            "entity": port.entity,
            "connector": port.connector,
            "color": port.color,
            "signal": None if port.signal is None else port.signal.key,
            "shape": "scalar" if port.signal is not None else "vector",
        }

    return {
        "controller": {port.name: binding(port) for port in pool.controller_ports},
        "diagnostic": {port.name: binding(port) for port in pool.diagnostic_ports},
        "machine_entities": list(pool.machine_entities),
        "requester_entities": list(pool.requester_entities),
        "provider_entities": list(pool.provider_entities),
        "storage_entities": list(pool.storage_entities),
        "roboport_entity": pool.roboport_entity,
        "extra_roboport_entities": list(pool.extra_roboport_entities),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Generate a tileable autonomous worker pool blueprint."
    )
    parser.add_argument(
        "--workers", type=int, default=2, help="number of anonymous workers (1, 2 or 4)"
    )
    parser.add_argument("--output", type=Path, help="write the blueprint string to this file")
    parser.add_argument("--port-map", type=Path, help="write the public port map JSON to this file")
    args = parser.parse_args(argv)
    pool = build_worker_pool(args.workers)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(pool.blueprint_string + "\n", encoding="utf-8")
    if args.port_map is not None:
        args.port_map.parent.mkdir(parents=True, exist_ok=True)
        args.port_map.write_text(
            json.dumps(port_map_json(pool), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if args.output is None:
        print(pool.blueprint_string)
    if args.port_map is not None:
        print(
            f"{args.workers}-worker pool: blueprint={args.output} port_map={args.port_map}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
