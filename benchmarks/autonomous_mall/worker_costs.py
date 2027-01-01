"""Report separated physical costs for one-, two- and four-worker pools."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from time import perf_counter
from typing import Any

from benchmarks.autonomous_mall.pool import build_worker_pool, pool_prototype_specs
from factorio_circuit import compile_circuit
from factorio_circuit.devices import AssemblerDevice
from factorio_circuit.devices.roboport_stock_reader import RoboportStockReaderDevice
from factorio_circuit.production import (
    WORKER_CELL_PLACEMENT,
    build_completion_bus,
    build_completion_reporters,
    build_worker_cell,
    build_worker_dispatcher,
)
from tools.factorio_test.blueprints import blueprint_metadata

_COMBINATOR_PROTOTYPES = {
    "arithmetic-combinator",
    "decider-combinator",
    "selector-combinator",
    "constant-combinator",
}


def _layout_counts(result) -> dict[str, int]:
    return {
        **_layout_categories(result),
        "relays": len(result.layout.relays),
        "entities": len(result.layout.circuit.entities) + len(result.layout.relays),
        "wires": len(result.layout.wires),
    }


def _layout_categories(result) -> dict[str, int]:
    """Split a compiled module into implementation logic, alignment and port markers."""

    timing = 0
    markers = 0
    for entity in result.layout.circuit.entities:
        description = (getattr(entity, "description", None) or "").lower()
        if getattr(entity, "annotation_only", False):
            markers += 1
        elif "phase alignment" in description:
            timing += 1
    implementation = result.layout.combinator_count
    return {
        "implementation_combinators": implementation,
        "functional_combinators": implementation - timing,
        "timing_alignment_combinators": timing,
        "port_marker_entities": markers,
    }


def _device_categories(blueprint: dict[str, object]) -> dict[str, int]:
    categories: Counter[str] = Counter()
    entities = blueprint.get("entities", [])
    if not isinstance(entities, list):
        raise ValueError("device blueprint entities must be a list")
    for entity in entities:
        if not isinstance(entity, dict):
            raise ValueError("device blueprint entity must be an object")
        name = str(entity.get("name"))
        if name in ("arithmetic-combinator", "decider-combinator", "selector-combinator"):
            categories["conditioning_combinators"] += 1
        elif name == "constant-combinator":
            categories["port_marker_entities"] += 1
        elif name in _COMBINATOR_PROTOTYPES:
            categories["other_combinators"] += 1
        else:
            categories["hardware_entities"] += 1
    wires = blueprint.get("wires", [])
    return {
        "conditioning_combinators": categories.get("conditioning_combinators", 0),
        "port_marker_entities": categories.get("port_marker_entities", 0),
        "other_combinators": categories.get("other_combinators", 0),
        "hardware_entities": categories.get("hardware_entities", 0),
        "entities": len(entities),
        "wires": len(wires) if isinstance(wires, list) else 0,
        "relays": 0,
    }


def _device_prototypes(blueprint: dict[str, object]) -> dict[str, int]:
    entities = blueprint.get("entities", [])
    if not isinstance(entities, list):
        raise ValueError("device blueprint entities must be a list")
    names = Counter(
        str(entity["name"]) for entity in entities if isinstance(entity, dict) and "name" in entity
    )
    return dict(sorted(names.items()))


def _assembler_blueprint():
    return (
        AssemblerDevice(
            separate_feed_enable=True,
            trash_not_requested=True,
            read_contents=True,
            read_feeder_hand=True,
            provider_prototype="passive-provider-chest",
        )
        .build()
        .blueprint
    )


def _stock_reader_blueprint():
    return RoboportStockReaderDevice(label="Autonomous mall stock reader").build().blueprint


def _pool_metrics(
    count: int,
    shared: dict[str, dict[str, int]],
    cell: dict[str, int],
    assembler_categories: dict[str, int],
    stock_reader_categories: dict[str, int],
) -> dict[str, Any]:
    started = perf_counter()
    pool = build_worker_pool(count)
    build_seconds = perf_counter() - started
    entities, wires = blueprint_metadata(pool.blueprint_string)
    specs = pool_prototype_specs()
    names = Counter(entity.name for entity in entities)
    descriptions = [entity.description or "" for entity in entities]
    relays = sum("relay" in description.lower() for description in descriptions)
    adapters = sum(description.lower().startswith("compose ") for description in descriptions)
    phase_alignment = sum("phase alignment" in description.lower() for description in descriptions)
    hardware_entities = sum(
        amount for name, amount in names.items() if name not in _COMBINATOR_PROTOTYPES
    )
    left = min(entity.x for entity in entities)
    top = min(entity.y for entity in entities)
    right = max(entity.x for entity in entities)
    bottom = max(entity.y for entity in entities)
    for entity in entities:
        half_x, half_y = (
            specs[entity.name].half_extent_for_direction(entity.direction)
            if entity.name in specs
            else (0.5, 0.5)
        )
        left = min(left, entity.x - half_x)
        right = max(right, entity.x + half_x)
        top = min(top, entity.y - half_y)
        bottom = max(bottom, entity.y + half_y)

    assembler_hardware = assembler_categories["hardware_entities"] * count
    stock_reader_hardware = stock_reader_categories["hardware_entities"]
    infrastructure_hardware = hardware_entities - assembler_hardware - stock_reader_hardware
    module_entities = (
        cell["entities"] * count
        + shared["dispatcher"]["entities"]
        + shared["reporters"]["entities"]
        + shared["bus"]["entities"]
        + assembler_categories["entities"] * count
        + stock_reader_categories["entities"]
    )
    module_relays = (
        cell["relays"] * count
        + shared["dispatcher"]["relays"]
        + shared["reporters"]["relays"]
        + shared["bus"]["relays"]
    )
    module_wires = (
        cell["wires"] * count
        + shared["dispatcher"]["wires"]
        + shared["reporters"]["wires"]
        + shared["bus"]["wires"]
        + assembler_categories["wires"] * count
        + stock_reader_categories["wires"]
    )
    port_markers = (
        cell["port_marker_entities"] * count
        + shared["dispatcher"]["port_marker_entities"]
        + shared["reporters"]["port_marker_entities"]
        + shared["bus"]["port_marker_entities"]
        + assembler_categories["port_marker_entities"] * count
        + stock_reader_categories["port_marker_entities"]
    )
    timing_alignment = (
        cell["timing_alignment_combinators"] * count
        + shared["dispatcher"]["timing_alignment_combinators"]
        + shared["reporters"]["timing_alignment_combinators"]
        + shared["bus"]["timing_alignment_combinators"]
    )
    return {
        "workers": count,
        "pool_entities": len(entities),
        "pool_wires": len(wires),
        "pool_relays": relays,
        "compose_adapters": adapters,
        "footprint": {
            "width": round(right - left, 2),
            "height": round(bottom - top, 2),
            "area": round((right - left) * (bottom - top), 2),
        },
        "prototypes": dict(sorted(names.items())),
        "build_seconds": round(build_seconds, 3),
        "categories": {
            "worker_functional_combinators": cell["functional_combinators"] * count,
            "dispatch_functional_combinators": shared["dispatcher"]["functional_combinators"],
            "completion_reporting_functional_combinators": (
                shared["reporters"]["functional_combinators"]
                + shared["bus"]["functional_combinators"]
            ),
            "timing_alignment_combinators_module_sum": timing_alignment,
            "timing_alignment_combinators_pool": phase_alignment,
            "signal_adaptation": {
                "compose_adapters": adapters,
                "port_marker_entities": port_markers,
                "device_conditioning_combinators": (
                    assembler_categories["conditioning_combinators"] * count
                    + stock_reader_categories["conditioning_combinators"]
                ),
            },
            "routing": {
                "module_relays": module_relays,
                "inter_module_relays": relays - module_relays,
                "module_wires": module_wires,
                "inter_module_wires": len(wires) - module_wires,
            },
            "device_hardware_entities": {
                "assembler_devices": assembler_hardware,
                "stock_reader": stock_reader_hardware,
            },
            "pool_infrastructure_hardware_entities": infrastructure_hardware,
            "compiled_module_entities": module_entities,
            "pool_added_entities": len(entities) - module_entities,
        },
    }


def report() -> dict[str, Any]:
    cell_started = perf_counter()
    cell = compile_circuit(build_worker_cell(), placement=WORKER_CELL_PLACEMENT)
    cell_seconds = perf_counter() - cell_started
    cell_metrics = {
        **_layout_counts(cell),
        "period": cell.state_timing.uniform_period,
        "output_phases": {port.name: port.phase for port in cell.layout.circuit.outputs},
        "compile_seconds": round(cell_seconds, 3),
    }
    shared: dict[str, Any] = {}
    shared_flat: dict[str, dict[str, int]] = {}
    for count in (1, 2, 4):
        entries: dict[str, Any] = {}
        compile_seconds: dict[str, float] = {}
        module_metrics: dict[str, dict[str, int]] = {}
        for name, circuit in (
            ("dispatcher", build_worker_dispatcher(count)),
            ("reporters", build_completion_reporters(count)),
            ("bus", build_completion_bus(count)),
        ):
            started = perf_counter()
            result = compile_circuit(circuit)
            compile_seconds[name] = perf_counter() - started
            entries[name] = _layout_counts(result)
            module_metrics[name] = _layout_counts(result)
        entries["compile_seconds"] = {
            key: round(value, 3) for key, value in compile_seconds.items()
        }
        shared[str(count)] = entries
        shared_flat[str(count)] = {
            name: module_metrics[name] for name in ("dispatcher", "reporters", "bus")
        }
    assembler = _assembler_blueprint()
    stock_reader = _stock_reader_blueprint()
    assembler_categories = _device_categories(assembler)
    stock_reader_categories = _device_categories(stock_reader)
    pools = [
        _pool_metrics(
            count,
            shared_flat[str(count)],
            _layout_counts(cell),
            assembler_categories,
            stock_reader_categories,
        )
        for count in (1, 2, 4)
    ]
    return {
        "cell": cell_metrics,
        "shared": shared,
        "assembler_device": _device_prototypes(assembler),
        "assembler_device_categories": assembler_categories,
        "stock_reader": _device_prototypes(stock_reader),
        "stock_reader_categories": stock_reader_categories,
        "pools": pools,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="write the JSON report to this file")
    args = parser.parse_args(argv)
    payload = report()
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.output:
        from pathlib import Path

        Path(args.output).write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
