"""Packet capture under skew, stretched levels and slow acknowledgement paths."""

from itertools import permutations, product

from benchmarks.packet_capture import arbiter, receiver
from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.simulate.devices import PortRow, replay_trace, simulate_closed_loop
from factorio_circuit.simulate.physical import PhysicalSimulator
from factorio_circuit.simulate.semantic import simulate_stream

A = SignalId("item", "iron-plate")
B = SignalId("virtual", "signal-G")


def test_all_assertion_and_release_orders() -> None:
    controls = ("owner", "valid_0", "valid_1")
    rows = []
    expected = []
    held = ({}, {}, 0)
    for number, (up, down) in enumerate(product(permutations(controls), repeat=2)):
        row = {"field_0": {A: number + 1}, "field_1": {B: -1}}
        for name in up:
            row[name] = 1
            rows.append(row.copy())
            expected.append(held)
        held = (row["field_0"], row["field_1"], 1)
        # Change the bus after acceptance. A repeated write would corrupt the packet.
        row.update(field_0={}, field_1={A: 99})
        for name in (None, *down):
            if name is not None:
                row[name] = 0
            rows.append(row.copy())
            expected.append(held)
        held = (*held[:2], 0)
    rows.append({})
    expected.append(held)
    assert simulate_stream(receiver(2).build(), rows) == expected


def test_compiled_packets_with_delayed_ack_and_independent_valids() -> None:
    circuit = compile_circuit(receiver(2)).physical_circuit
    packets = [({A: 7}, {B: -2}), ({}, {}), ({B: 9}, {}), ({B: 9}, {})]
    received = []
    sent = 0
    start = 0
    released = None
    last_ack = 0

    def sender(tick: int, previous: PortRow | None) -> PortRow:
        nonlocal sent, start, released, last_ack
        if previous is not None:
            ack = previous["ack"]
            if ack and not last_ack:
                received.append((previous["stored_0"], previous["stored_1"]))
                assert received == packets[: sent + 1]
                # Model a long return path while request and both valids remain high.
                released = tick + 19
            if last_ack and not ack:
                assert released is not None and tick > released + 11
                sent += 1
                start = tick
                released = None
            last_ack = ack
        if sent == len(packets):
            return {}
        if released is not None and tick >= released:
            # Drop owner first. Keep one old valid high after the payload has gone.
            return {"valid_0": int(tick < released + 11)}
        age = tick - start
        left, right = packets[sent]
        x, y = (2, 15) if sent % 2 == 0 else (17, 1)
        return {
            "owner": 1 if age >= 5 else 2,
            "field_0": left if age >= x else {B: 123},
            "field_1": right if age >= y else {A: 456},
            "valid_0": int(age >= x + 2),
            "valid_1": int(age >= y + 3),
        }

    trace = simulate_closed_loop(circuit, sender, ticks=400)
    assert received == packets
    assert sent == len(packets)
    assert trace[-1].outputs["stored_0"] == {B: 9}
    replay_trace(circuit, trace)


def test_compiled_dispatch_selects_only_one_recipient() -> None:
    dispatch = PhysicalSimulator(compile_circuit(arbiter(2)).physical_circuit)
    template = compile_circuit(receiver(1)).physical_circuit
    cells = [PhysicalSimulator(template) for _ in range(2)]
    requests = [(0, 1), (1, 1)]
    deliveries = []
    transaction = 0
    draining = False
    for _ in range(200):
        left, right = requests[transaction]
        (owner,) = dispatch.step(
            {"request": int(not draining), "ready_0": left, "ready_1": right}
        )
        outputs = [
            cell.step(
                {
                    "owner": int(owner == i),
                    "field_0": {A: transaction + 1},
                    "valid_0": int(not draining),
                }
            )
            for i, cell in enumerate(cells, 1)
        ]
        active = [(i, value) for i, (value, ack) in enumerate(outputs, 1) if ack]
        assert len(active) <= 1
        if active and not draining:
            deliveries.append(active[0])
            draining = True
        elif draining and not active and owner == 0:
            transaction += 1
            if transaction == len(requests):
                break
            draining = False
    assert transaction == 2
    assert deliveries == [(2, {A: 1}), (1, {A: 2})]
