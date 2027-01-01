"""Compose the compiled mall controller, shared recipe reader and worker pool.

The closed-loop generator treats the reviewed worker pool as one rigid module, compiles the M
controller and a shared powered recipe-reader assembler as separate modules, wires their public
Level ports through the existing reach-safe composition helper, and adds power and logistic
coverage for the added hardware. No offer sequence, target, stock or case-specific constant is
embedded in the generated circuit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from factorio_circuit import compile_circuit
from factorio_circuit.devices import AssemblerDevice
from factorio_circuit.devices._blueprint import decode_blueprint
from factorio_circuit.production import WORKER_CELL_PLACEMENT  # noqa: F401
from factorio_circuit.synthesis.placement import PlacementOptions
from tools.factorio_test.fixture import PortBinding

from .assembly import BlueprintBuilder, Module, Port, module_bounds
from .controller import (
    DEFAULT_BATCH_CRAFT_CAP,
    DEFAULT_SETTLE_WINDOW,
    CatalogueMetadata,
    build_catalogue_metadata,
    build_mall_controller,
)
from .fast_splitter import CATALOG
from .pool import (
    WorkerPoolBlueprint,
    _add_power_infrastructure,
    _ensure_chest_coverage,
    _port_binding,
    build_worker_pool,
    pool_prototype_specs,
)


def controller_compile_placement() -> PlacementOptions:
    """Conservative placement for the controller circuit (bounded relay search)."""
    return PlacementOptions(iterations=0, restarts=1, target_fill=0.5)


@dataclass(frozen=True, slots=True)
class ClosedLoopBlueprint:
    blueprint_string: str
    public_ports: tuple[PortBinding, ...]
    trace_ports: tuple[PortBinding, ...]
    worker_pool: WorkerPoolBlueprint
    pool_entity_map: Mapping[int, int]
    reader_entity: int
    machine_entities: tuple[int, ...]
    requester_entities: tuple[int, ...]
    provider_entities: tuple[int, ...]
    storage_entities: tuple[int, ...]
    input_inserter_entities: tuple[int, ...]
    output_inserter_entities: tuple[int, ...]
    extra_roboport_entities: tuple[int, ...]
    roboport_entity: int
    metadata: CatalogueMetadata
    worker_count: int
    max_batch_crafts: int
    settle_window: int


def _module_port_from_binding(binding: PortBinding) -> Port:
    signal = None if binding.signal is None else (binding.signal.kind, binding.signal.name)
    return Port(
        name=binding.name,
        direction=binding.direction,
        entity=binding.entity,
        connector=binding.connector,
        color=binding.color,
        signal=signal,
        shape="scalar" if signal is not None else "vector",
        modality="event" if binding.name in {"finished", "finished_valid"} else "level",
    )


def _pool_module(pool: WorkerPoolBlueprint) -> Module:
    blueprint = decode_blueprint(pool.blueprint_string)
    ports = {binding.name: _module_port_from_binding(binding) for binding in pool.all_ports}
    return Module(name="pool", blueprint=blueprint, ports=ports)


def _reader_device() -> AssemblerDevice:
    return AssemblerDevice(
        label="Mall recipe reader",
        separate_feed_enable=False,
        read_contents=True,
        trash_not_requested=True,
        provider_prototype="passive-provider-chest",
    )


def _reader_module() -> Module:
    from .assembly import device_module

    return device_module("reader", _reader_device().build())


def build_controller_compiled(
    metadata: CatalogueMetadata,
    *,
    worker_count: int,
    max_batch_crafts: int = DEFAULT_BATCH_CRAFT_CAP,
    settle_window: int = DEFAULT_SETTLE_WINDOW,
):
    """Compile the standalone controller circuit and return its result and composed module."""

    from .assembly import compiled_module

    circuit = build_mall_controller(
        metadata,
        worker_count=worker_count,
        max_batch_crafts=max_batch_crafts,
        settle_window=settle_window,
    )
    result = compile_circuit(circuit, optimize=False, placement=controller_compile_placement())
    return result, compiled_module("controller", result)


def build_closed_loop_blueprint(
    *,
    catalog=CATALOG,
    raw_items: frozenset[str] = frozenset({"iron-plate", "copper-plate"}),
    worker_count: int = 2,
    max_batch_crafts: int = DEFAULT_BATCH_CRAFT_CAP,
    settle_window: int = DEFAULT_SETTLE_WINDOW,
    max_target_count: int | None = None,
    label: str | None = None,
    controller_module: Module | None = None,
) -> ClosedLoopBlueprint:
    """Generate the composed autonomous mall blueprint and its public port bindings."""

    metadata = build_catalogue_metadata(
        catalog,
        raw_items=raw_items,
        worker_count=worker_count,
        max_batch_crafts=max_batch_crafts,
    )
    pool = build_worker_pool(worker_count)
    if controller_module is None:
        _result, controller_module = build_controller_compiled(
            metadata,
            worker_count=worker_count,
            max_batch_crafts=max_batch_crafts,
            settle_window=settle_window,
        )
    controller = controller_module
    reader = _reader_module()
    pool_module = _pool_module(pool)

    builder = BlueprintBuilder()
    controller_size = module_bounds(controller)
    reader_size = module_bounds(reader)
    controller_w = controller_size[2] - controller_size[0]
    controller_h = controller_size[3] - controller_size[1]
    reader_h = reader_size[3] - reader_size[1]
    gap = 12.0

    controller_origin = (0.0, 0.0)
    reader_origin = (controller_w + gap, 0.0)
    top_height = max(controller_h, reader_h)
    pool_origin = (0.0, top_height + gap)
    builder.add_module(controller, controller_origin)
    builder.add_module(reader, reader_origin)
    builder.add_module(pool_module, pool_origin)

    def controller_port(name: str):
        return builder.port("controller", name)

    def pool_port(name: str):
        return builder.port("pool", name)

    def reader_port(name: str):
        return builder.port("reader", name)

    # Keep the complete logistics network covering the added reader chests. The pool already
    # contains its worker chests and roboports.
    roboports = [
        int(entity["entity_number"])
        for entity in builder.entities
        if entity.get("name") == "roboport"
    ]
    chests = [
        builder.module_entity("pool", entity_id)
        for entity_id in (
            *pool.requester_entities,
            *pool.provider_entities,
            *pool.storage_entities,
        )
    ]
    chests.extend(
        (
            builder.module_entity("reader", 16),
            builder.module_entity("reader", 19),
        )
    )
    _ensure_chest_coverage(builder, roboports, chests)
    _add_power_infrastructure(builder)

    # Controller -> pool four-phase sender interface and observation returns.
    for source, target in (
        ("request", "request"),
        ("offer", "offer"),
        ("valid", "valid"),
    ):
        builder.connect_level(
            controller_port(source),
            pool_port(target),
            description=f"controller {source} to pool dispatcher",
        )
    for source, target in (
        ("accepted", "accepted"),
        ("available", "available"),
        ("finished_total", "finished_total"),
        ("stock", "stock"),
        ("robots", "robots"),
    ):
        builder.connect_level(
            pool_port(source),
            controller_port(target),
            description=f"pool {source} observation to controller",
        )
    # Shared reader assembler: controller selects a recipe and reads the ingredient vector.
    builder.connect_level(
        controller_port("reader_recipe"),
        reader_port("recipe"),
        description="controller selects reader recipe",
    )
    builder.connect_level(
        reader_port("ingredients"),
        controller_port("ingredients"),
        description="reader ingredients to controller",
    )

    # Inter-module routing adds relay constant combinators after the first power pass. Cover
    # those new consumers too; otherwise their circuit wires can be unpowered even though the
    # module entities themselves are covered.
    _add_power_infrastructure(builder)

    # Public ports: operator target/enable, protocol and pool observations, controller status
    # and diagnostic ports, and per-worker diagnostics used by the independent audit.
    public: list[PortBinding] = [
        _port_binding(controller_port("target"), name="target"),
        _port_binding(controller_port("enable"), name="enable"),
    ]
    for name in (
        "request",
        "offer",
        "valid",
        "reader_recipe",
        "settled",
        "blocked",
        "fault",
        "phase",
        "pending_offer",
        "budget",
        "planned",
        "accepted_crafts",
        "actual_crafts",
        "shortage",
        "blocked_reason",
    ):
        public.append(_port_binding(controller_port(name), name=name))
    for source, name in (
        ("accepted", "accepted"),
        ("available", "available"),
        ("finished", "finished"),
        ("finished_valid", "finished_valid"),
        ("finished_total", "finished_total"),
        ("stock", "stock"),
        ("robots", "robots"),
    ):
        public.append(_port_binding(pool_port(source), name=name))
    public.append(_port_binding(reader_port("ingredients"), name="reader_ingredients"))
    # Tap the controller input nets after any composition adapters. These are observed as
    # output ports so the engine can record the exact Level values the controller decision
    # logic sees; the independent replay drives a fresh controller module with these rows.
    for source, name in (
        ("stock", "controller_stock"),
        ("finished_total", "controller_finished_total"),
        ("ingredients", "controller_ingredients"),
        ("accepted", "controller_accepted"),
        ("available", "controller_available"),
        ("robots", "controller_robots"),
    ):
        public.append(_port_binding(controller_port(source), name=name))
    public.append(_port_binding(pool_port("owner"), name="owner"))
    for index in range(worker_count):
        for prefix in (
            "ready",
            "accepted",
            "recipe",
            "remaining_work",
            "completed",
            "enable",
            "feeder_enable",
            "demand",
            "working",
            "requester_contents",
            "provider_contents",
        ):
            public.append(
                _port_binding(
                    pool_port(f"{prefix}_{index}"),
                    name=f"{prefix}_{index}",
                )
            )

    from .pool import _normalize_public_markers

    _normalize_public_markers(builder, public)
    inner = builder.blueprint(label or f"Autonomous mall closed loop — {worker_count} workers")
    from factorio_circuit.devices._blueprint import encode_blueprint

    entity_map = dict(builder.module_entity_maps["pool"])
    return ClosedLoopBlueprint(
        blueprint_string=encode_blueprint(inner),
        public_ports=tuple(public),
        trace_ports=tuple(public),
        worker_pool=pool,
        pool_entity_map=entity_map,
        reader_entity=builder.module_entity("reader", 5),
        machine_entities=tuple(entity_map[entity_id] for entity_id in pool.machine_entities),
        requester_entities=tuple(entity_map[entity_id] for entity_id in pool.requester_entities),
        provider_entities=tuple(entity_map[entity_id] for entity_id in pool.provider_entities),
        storage_entities=tuple(entity_map[entity_id] for entity_id in pool.storage_entities),
        input_inserter_entities=tuple(
            entity_map[entity_id] for entity_id in pool.input_inserter_entities
        ),
        output_inserter_entities=tuple(
            entity_map[entity_id] for entity_id in pool.output_inserter_entities
        ),
        extra_roboport_entities=tuple(
            entity_map[entity_id] for entity_id in pool.extra_roboport_entities
        ),
        roboport_entity=entity_map[pool.roboport_entity],
        metadata=metadata,
        worker_count=worker_count,
        max_batch_crafts=max_batch_crafts,
        settle_window=settle_window,
    )


def port_map_json(blueprint: ClosedLoopBlueprint) -> dict[str, object]:
    """Serialize the composed blueprint's public ports and deterministic entity map."""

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
        "worker_count": blueprint.worker_count,
        "max_batch_crafts": blueprint.max_batch_crafts,
        "settle_window": blueprint.settle_window,
        "public_ports": {port.name: binding(port) for port in blueprint.public_ports},
        "trace_ports": [port.name for port in blueprint.trace_ports],
        "machine_entities": list(blueprint.machine_entities),
        "requester_entities": list(blueprint.requester_entities),
        "provider_entities": list(blueprint.provider_entities),
        "storage_entities": list(blueprint.storage_entities),
        "input_inserter_entities": list(blueprint.input_inserter_entities),
        "output_inserter_entities": list(blueprint.output_inserter_entities),
        "roboport_entity": blueprint.roboport_entity,
        "extra_roboport_entities": list(blueprint.extra_roboport_entities),
        "reader_entity": blueprint.reader_entity,
        "catalogue": {
            "recipe_ranks": dict(sorted(blueprint.metadata.recipe_ranks.items())),
            "recipe_yields": dict(sorted(blueprint.metadata.recipe_yields.items())),
        },
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Generate the composed autonomous mall closed-loop blueprint."
    )
    parser.add_argument(
        "--workers", type=int, default=2, help="number of anonymous workers (1, 2 or 4)"
    )
    parser.add_argument("--output", type=Path, help="write the blueprint string to this file")
    parser.add_argument("--port-map", type=Path, help="write the public port map JSON to this file")
    parser.add_argument("--label", help="optional blueprint label")
    args = parser.parse_args(argv)
    blueprint = build_closed_loop_blueprint(
        worker_count=args.workers,
        label=args.label,
    )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(blueprint.blueprint_string + "\n", encoding="utf-8")
    if args.port_map is not None:
        args.port_map.parent.mkdir(parents=True, exist_ok=True)
        args.port_map.write_text(
            json.dumps(port_map_json(blueprint), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    if args.output is None:
        print(blueprint.blueprint_string)
    if args.port_map is not None:
        print(
            f"{args.workers}-worker closed loop: blueprint={args.output} port_map={args.port_map}",
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ClosedLoopBlueprint",
    "build_closed_loop_blueprint",
    "build_controller_compiled",
    "controller_compile_placement",
    "main",
    "port_map_json",
    "pool_prototype_specs",
]
