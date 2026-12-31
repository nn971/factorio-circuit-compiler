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
from factorio_circuit.production import (
    build_completion_bus,
    build_completion_reporters,
    build_worker_cell,
    build_worker_dispatcher,
)
from tools.factorio_test.blueprints import blueprint_metadata


def _layout_counts(result) -> dict[str, int]:
    return {
        "implementation_combinators": result.layout.combinator_count,
        "relays": len(result.layout.relays),
        "entities": len(result.layout.circuit.entities) + len(result.layout.relays),
        "wires": len(result.layout.wires),
    }


def _device_counts() -> dict[str, int]:
    device = AssemblerDevice(
        separate_feed_enable=True,
        trash_not_requested=True,
        read_contents=True,
        provider_prototype="passive-provider-chest",
    ).build()
    counts = Counter(str(entity["name"]) for entity in device.blueprint["entities"])
    return dict(sorted(counts.items()))


def _pool_metrics(count: int) -> dict[str, Any]:
    started = perf_counter()
    pool = build_worker_pool(count)
    build_seconds = perf_counter() - started
    entities, wires = blueprint_metadata(pool.blueprint_string)
    specs = pool_prototype_specs()
    names = Counter(entity.name for entity in entities)
    descriptions = [entity.description or "" for entity in entities]
    relays = sum("relay" in description.lower() for description in descriptions)
    adapters = sum(description.lower().startswith("compose ") for description in descriptions)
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
    }


def report() -> dict[str, Any]:
    cell_started = perf_counter()
    cell = compile_circuit(build_worker_cell())
    cell_seconds = perf_counter() - cell_started
    shared: dict[str, Any] = {}
    for count in (1, 2, 4):
        entries: dict[str, Any] = {}
        compile_seconds: dict[str, float] = {}
        for name, circuit in (
            ("dispatcher", build_worker_dispatcher(count)),
            ("reporters", build_completion_reporters(count)),
            ("bus", build_completion_bus(count)),
        ):
            started = perf_counter()
            result = compile_circuit(circuit)
            compile_seconds[name] = perf_counter() - started
            entries[name] = _layout_counts(result)
        entries["compile_seconds"] = {
            key: round(value, 3) for key, value in compile_seconds.items()
        }
        shared[str(count)] = entries
    return {
        "cell": {
            **_layout_counts(cell),
            "period": cell.state_timing.uniform_period,
            "output_phases": {port.name: port.phase for port in cell.layout.circuit.outputs},
            "compile_seconds": round(cell_seconds, 3),
        },
        "shared": shared,
        "assembler_device": _device_counts(),
        "pools": [_pool_metrics(count) for count in (1, 2, 4)],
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
