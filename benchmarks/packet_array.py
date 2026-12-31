"""Compile addressed recipients with the arbiter, payload fanout and return wiring."""

import argparse
from time import perf_counter

from benchmarks.packet_capture import arbiter, receiver
from factorio_circuit import Circuit, compile_circuit
from factorio_circuit.blueprint.connectivity_verify import verify_blueprint_connectivity
from factorio_circuit.blueprint.verify import compiler_prototype_specs
from factorio_circuit.protocols import dispatch_packet
from factorio_circuit.synthesis.placement import PlacementOptions

QUICK_PLACEMENT = PlacementOptions(iterations=256, restarts=1, target_fill=0.48)


def packet_array(count: int, field_count: int = 2) -> Circuit:
    circuit = Circuit("packet_array")
    request = circuit.input("request")
    ready = [circuit.input(f"ready_{i}") for i in range(count)]
    fields = [
        (circuit.signals(f"field_{i}"), circuit.input(f"valid_{i}")) for i in range(field_count)
    ]
    dispatch = dispatch_packet(circuit, request, ready, fields)
    circuit.output("owner", dispatch.owner)
    circuit.output("ack", dispatch.acknowledged)
    for i, packet in enumerate(dispatch.recipients):
        circuit.output(f"ack_{i}", packet.acknowledged)
        for j, value in enumerate(packet.fields):
            circuit.output(f"stored_{i}_{j}", value)
    return circuit


def measure(circuit: Circuit, placement: PlacementOptions | None = None):
    start = perf_counter()
    result = compile_circuit(circuit, placement=placement)
    elapsed = perf_counter() - start
    specs = compiler_prototype_specs()
    verify_blueprint_connectivity(result.blueprint_string, prototype_specs=specs)
    layout = result.layout
    boxes = []
    for entity in result.blueprint_json["blueprint"]["entities"]:
        dx, dy = specs[entity["name"]].half_extent_for_direction(entity.get("direction", 0))
        x, y = entity["position"]["x"], entity["position"]["y"]
        boxes.append((x - dx, y - dy, x + dx, y + dy))
    left, top, right, bottom = zip(*boxes, strict=True)
    phases = " ".join(f"{p.name}={p.phase}" for p in layout.circuit.outputs)
    return (
        layout.combinator_count,
        len(layout.relays),
        len(layout.wires),
        layout.blueprint_entity_count,
        int(max(right) - min(left)),
        int(max(bottom) - min(top)),
        result.state_timing.uniform_period,
        f"{elapsed:.3f}",
        phases,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1, 2, 4])
    parser.add_argument(
        "--quick", action="store_true", help="use a single low-density 256-iteration placement"
    )
    args = parser.parse_args()
    placement = QUICK_PLACEMENT if args.quick else None
    print(
        "placement,module,size,combinators,relays,wires,entities,width,height,period,seconds,phases"
    )
    for build, sizes in ((receiver, (2,)), (arbiter, args.sizes), (packet_array, args.sizes)):
        for size in sizes:
            print(
                "quick" if args.quick else "default",
                build.__name__,
                size,
                *measure(build(size), placement),
                sep=",",
                flush=True,
            )


if __name__ == "__main__":
    main()
