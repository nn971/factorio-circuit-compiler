"""Generate an in-game probe for AssemblerDevice v3 active-provider I/O."""

from __future__ import annotations

from copy import deepcopy
from itertools import count

from factorio_circuit.blueprint.layout_encode import layout_to_blueprint_json
from factorio_circuit.blueprint.routing import route_wires
from factorio_circuit.devices import (
    ASSEMBLER_ENABLE_SIGNAL,
    ASSEMBLER_FINISHED_SIGNAL,
    ASSEMBLER_WORKING_SIGNAL,
    AssemblerDevice,
)
from factorio_circuit.devices._blueprint import Blueprint, encode_blueprint
from factorio_circuit.ir.physical import (
    ArithmeticCombinator,
    Connector,
    ConstantCombinator,
    DeciderCombinator,
    InputPort,
    Operand,
    OutputPort,
    PhysicalCircuit,
    SignalId,
    WireColor,
    WireConnection,
    WireEndpoint,
)
from factorio_circuit.synthesis.layout import Layout, LayoutWire

IRON_GEAR = SignalId("item", "iron-gear-wheel")
IRON_PLATE = SignalId("item", "iron-plate")


TICK = SignalId("virtual", "signal-T")


def build_recorder(device, first_id: int) -> Layout:
    """Reuse the device docks as simulation inputs. All added wires are passive taps."""
    circuit = PhysicalCircuit("craft_recorder")
    positions = {}
    ids = count(first_id)
    green = WireColor.GREEN

    def place(entity, x, y):
        positions[entity.id] = (x, y)
        circuit.entities.append(entity)
        return entity.id

    def dock(name, signal):
        endpoint = device.port(name).endpoint
        marker = place(ConstantCombinator(endpoint.entity_number), *endpoint.position)
        circuit.inputs.append(InputPort(name, marker, signal))
        return WireEndpoint(marker, Connector.SINGLE)

    def wire(source, target, color=WireColor.RED):
        circuit.connections.append(WireConnection(source, target, color))

    def arithmetic(x, y, signal, operation, operand, output, description):
        entity = ArithmeticCombinator(
            next(ids), operation, Operand(signal=signal), operand, False, output, description
        )
        place(entity, x, y)
        return WireEndpoint(entity.id, Connector.INPUT), WireEndpoint(entity.id, Connector.OUTPUT)

    def total(source, signal, label, y, phase):
        # Separate input and feedback colors keep totals off the device network.
        inlet, outlet = arithmetic(25, y, signal, "+", Operand(constant=0), signal, label)
        wire(source, inlet)
        wire(outlet, inlet, green)
        marker = place(ConstantCombinator(next(ids), description=f"READ {label}"), 27.5, y)
        wire(outlet, WireEndpoint(marker, Connector.SINGLE), green)
        circuit.outputs.append(OutputPort(label, marker, signal, phase))

    # The clock is zero on the first tick with E=1. Only the enable dock
    # drives this input. The feedback and the observation bus have separate colors.
    enable = dock("enable", ASSEMBLER_ENABLE_SIGNAL)
    for x, y in [(2.5, 16.5), (7.5, 20.5), (13.5, 20.5)]:
        relay = place(ConstantCombinator(next(ids), description="PROBE enable tap"), x, y)
        tap = WireEndpoint(relay, Connector.SINGLE)
        wire(enable, tap, green)
        enable = tap
    clock, bus = arithmetic(
        19, 20.5, TICK, "+", Operand(signal=ASSEMBLER_ENABLE_SIGNAL), TICK, "PROBE elapsed ticks"
    )
    wire(enable, clock, green)
    wire(bus, clock)

    for name, signal, y in (
        ("provider_contents", IRON_GEAR, 17.5),
        ("finished", ASSEMBLER_FINISHED_SIGNAL, 14.5),
        ("working", ASSEMBLER_WORKING_SIGNAL, 11.5),
    ):
        source = dock(name, signal)
        # Each lane is unique. The green bus carries T and the negated
        # previous sample. The red dock supplies the current sample.
        sample, negative = arithmetic(
            22, y + 1, signal, "*", Operand(constant=-1), signal, f"PROBE previous {name}"
        )
        wire(source, sample)
        detector = DeciderCombinator(
            next(ids),
            ">",
            Operand(signal=signal),
            Operand(constant=0),
            TICK,
            output_copy_count_from_input=True,
            description=f"PROBE rising {name}",
        )
        place(detector, 22, y)
        inlet = WireEndpoint(detector.id, Connector.INPUT)
        wire(source, inlet)
        wire(bus, inlet, green)
        wire(negative, inlet, green)
        bus = inlet
        total(WireEndpoint(detector.id, Connector.OUTPUT), TICK, f"{name}_tick", y, 2)
        if name != "provider_contents":
            total(sample, signal, f"{name}_total", y + 1, 1)
    routing = route_wires(circuit, positions)
    if routing.relays:
        raise ValueError("recorder taps must stay in direct reach of their fixed docks")
    wires = tuple(LayoutWire(*w.as_factorio_tuple(), w.color) for w in routing.wires)
    return Layout(circuit, positions, (), wires, (), ())


def _signal_json(signal: SignalId) -> dict[str, str]:
    return {"type": signal.kind, "name": signal.name}


def _constant_sections(signal: SignalId, count: int) -> dict[str, object]:
    return {
        "sections": {
            "sections": [
                {
                    "index": 1,
                    "filters": [
                        {
                            "index": 1,
                            "type": signal.kind,
                            "name": signal.name,
                            "quality": "normal",
                            "comparator": "=",
                            "count": count,
                        }
                    ],
                }
            ]
        }
    }


def _lamp(
    entity_number: int,
    x: float,
    y: float,
    signal: SignalId,
    label: str,
) -> dict[str, object]:
    return {
        "entity_number": entity_number,
        "name": "small-lamp",
        "position": {"x": x, "y": y},
        "player_description": label,
        "control_behavior": {
            "circuit_enabled": True,
            "circuit_condition": {
                "first_signal": _signal_json(signal),
                "constant": 0,
                "comparator": ">",
            },
        },
    }


def _port_constant(
    by_id: dict[int, dict[str, object]],
    device,
    port_name: str,
    signal: SignalId,
    count: int,
) -> None:
    endpoint = device.port(port_name).endpoint
    by_id[endpoint.entity_number]["control_behavior"] = _constant_sections(signal, count)


def build_assembler_device_probe_blueprint() -> Blueprint:
    """Seed a gear recipe + 2-plate requester setpoint; enable starts at zero."""

    device = AssemblerDevice(label="AssemblerDevice v3 active-provider probe").build()
    blueprint = deepcopy(device.blueprint)
    entities = blueprint["entities"]
    wires = blueprint["wires"]
    assert isinstance(entities, list)
    assert isinstance(wires, list)

    by_id = {int(entity["entity_number"]): entity for entity in entities}
    _port_constant(by_id, device, "recipe", IRON_GEAR, 1)
    _port_constant(by_id, device, "enable", ASSEMBLER_ENABLE_SIGNAL, 0)
    _port_constant(by_id, device, "requester_demand", IRON_PLATE, 2)

    working = device.port("working").endpoint
    finished = device.port("finished").endpoint
    requester_contents = device.port("requester_contents").endpoint
    provider_contents = device.port("provider_contents").endpoint

    next_id = max(by_id) + 1
    requester_lamp = next_id
    provider_lamp = next_id + 1
    working_lamp = next_id + 2
    finished_lamp = next_id + 3
    entities.extend(
        [
            _lamp(
                requester_lamp,
                12.5,
                18.5,
                IRON_PLATE,
                "PROBE requester_contents has iron plate",
            ),
            _lamp(
                provider_lamp,
                20.5,
                16.5,
                IRON_GEAR,
                "PROBE provider_contents has iron gear",
            ),
            _lamp(
                working_lamp,
                20.5,
                10.5,
                ASSEMBLER_WORKING_SIGNAL,
                "PROBE working (W)",
            ),
            _lamp(
                finished_lamp,
                20.5,
                13.5,
                ASSEMBLER_FINISHED_SIGNAL,
                "PROBE finished pulse (F)",
            ),
        ]
    )
    wires.extend(
        [
            [
                requester_contents.entity_number,
                requester_contents.connector_id,
                requester_lamp,
                1,
            ],
            [
                provider_contents.entity_number,
                provider_contents.connector_id,
                provider_lamp,
                1,
            ],
            [working.entity_number, working.connector_id, working_lamp, 1],
            [finished.entity_number, finished.connector_id, finished_lamp, 1],
        ]
    )
    recorder = build_recorder(device, first_id=finished_lamp + 1)
    taps = layout_to_blueprint_json(recorder)["blueprint"]
    # Input markers are the existing device ports.
    entities.extend(e for e in taps["entities"] if e["entity_number"] not in by_id)
    wires.extend(taps["wires"])
    blueprint["label"] = "AssemblerDevice v3 probe — requester -> gear -> active provider"
    return blueprint


def generate_assembler_device_probe_blueprint_string() -> str:
    return encode_blueprint(build_assembler_device_probe_blueprint())


def main() -> None:
    print(generate_assembler_device_probe_blueprint_string())


if __name__ == "__main__":
    main()
