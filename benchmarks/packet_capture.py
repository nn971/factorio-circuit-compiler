"""Measure the arbiter and recipient templates separately, excluding inter-module links."""

from factorio_circuit import Circuit, compile_circuit
from factorio_circuit.protocols import capture_packet, first_ready, hold_grant


def arbiter(count: int) -> Circuit:
    circuit = Circuit("arbiter")
    request = circuit.input("request")
    ready = [circuit.input(f"ready_{i}") for i in range(count)]
    circuit.output("owner", hold_grant(circuit, request, first_ready(ready)))
    return circuit


def receiver(count: int) -> Circuit:
    circuit = Circuit("receiver")
    owner = circuit.input("owner")
    fields = [(circuit.signals(f"field_{i}"), circuit.input(f"valid_{i}")) for i in range(count)]
    packet = capture_packet(circuit, owner == 1, fields)
    for i, field in enumerate(packet.fields):
        circuit.output(f"stored_{i}", field)
    circuit.output("ack", packet.acknowledged)
    return circuit


def main() -> None:
    print("module,size,combinators,relays,entities,period,output_phases")
    for build, sizes in ((arbiter, (1, 2, 4)), (receiver, (1, 2, 3))):
        for size in sizes:
            result = compile_circuit(build(size))
            layout = result.layout
            phases = " ".join(str(port.phase) for port in layout.circuit.outputs)
            print(
                f"{layout.name},{size},{layout.combinator_count},{len(layout.relays)},"
                f"{layout.blueprint_entity_count},{result.state_timing.uniform_period},{phases}"
            )


if __name__ == "__main__":
    main()
