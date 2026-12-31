"""Python planner and timed workers driving the physical two-recipient circuit."""

import pytest

from benchmarks.autonomous_mall.fast_splitter import CATALOG
from benchmarks.autonomous_mall.scheduler import DeterministicMallScheduler, complete_jobs
from benchmarks.packet_array import packet_array
from factorio_circuit import SignalId, compile_circuit
from factorio_circuit.simulate.physical import PhysicalSimulator


@pytest.mark.acceptance
def test_five_fast_splitters_through_connected_dispatch():
    result = compile_circuit(packet_array(2))
    simulator = PhysicalSimulator(result.physical_circuit)
    names = [port.name for port in result.physical_circuit.outputs]
    scheduler = DeterministicMallScheduler(CATALOG, worker_count=2, max_batch_crafts=1)
    targets = {"fast-splitter": 5}
    stock = {"iron-plate": 230, "copper-plate": 113}
    active = {}
    offer = None
    draining = False
    next_offer = 0
    starts = []
    completions = []
    for tick in range(30000):
        for worker, (due, job, sequence) in list(active.items()):
            if tick == due:
                stock = complete_jobs(stock, [job])
                completions.append(sequence)
                del active[worker]

        if offer is None and not draining and tick >= next_offer and len(active) < 2:
            plan = scheduler.plan(
                targets=targets, stock=stock, active_jobs=[job for _, job, _ in active.values()]
            )
            assert not plan.blocked_external
            if plan.jobs:
                offer = plan.jobs[0]
                presented = tick
                recipe = {SignalId("recipe", offer.recipe_name): 1}
                inputs = {SignalId("item", k): int(v) for k, v in offer.inputs.items()}
            elif not active:
                assert not plan.planned_crafts
                break

        row = {f"ready_{i}": int(i not in active) for i in range(2)}
        if offer is not None:
            row.update(
                request=1,
                field_0=recipe,
                field_1=inputs,
                valid_0=int(tick > presented),
                valid_1=int(tick > presented + 4),
            )
        out = dict(zip(names, simulator.step(row), strict=True))
        if draining:
            if not out["ack"] and not out["owner"]:
                draining = False
                next_offer = tick + result.state_timing.uniform_period
        elif out["ack"]:
            assert offer is not None
            worker = out["owner"] - 1
            assert worker in (0, 1) and worker not in active
            assert out[f"ack_{worker}"] and not out[f"ack_{1 - worker}"]
            assert out[f"stored_{worker}_0"] == recipe
            assert out[f"stored_{worker}_1"] == inputs
            # Unequal synthetic service times force concurrent, out-of-order completions.
            active[worker] = (tick + (83 if worker == 0 else 31), offer, len(starts))
            starts.append(tick)
            offer = None
            draining = True
    else:
        pytest.fail("dispatch failed to settle")
    assert stock == {**targets, "copper-cable": 1}
    assert sorted(completions) == list(range(len(starts)))
    assert completions[0] == 1
    print(f"{len(starts)} jobs settled at tick {tick}")
