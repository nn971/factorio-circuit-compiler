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


@pytest.mark.acceptance
def test_worker_pool_layouts_are_generated_and_independently_verified() -> None:
    from benchmarks.autonomous_mall.pool import build_worker_pool, pool_prototype_specs
    from factorio_circuit.blueprint.connectivity_verify import verify_blueprint_connectivity
    from factorio_circuit.blueprint.verify import verify_blueprint_structure

    for count in (1, 2, 4):
        pool = build_worker_pool(count)
        specs = pool_prototype_specs()
        verify_blueprint_structure(pool.blueprint_string, prototype_specs=specs)
        verify_blueprint_connectivity(pool.blueprint_string, prototype_specs=specs)
        names = {port.name for port in pool.all_ports}
        assert {
            "request",
            "offer",
            "valid",
            "accepted",
            "available",
            "finished",
            "finished_valid",
            "finished_total",
            "stock",
        } <= names
        assert len(pool.machine_entities) == count
        assert len(pool.requester_entities) == count
        assert len(pool.provider_entities) == count
        assert len(pool.storage_entities) == count
        # Repeated cells have the same device layout relative to each machine.
        from tools.factorio_test.blueprints import blueprint_metadata

        entities, _wires = blueprint_metadata(pool.blueprint_string)
        by_number = {entity.entity_number: entity for entity in entities}
        relative: list[tuple[tuple[float, float], ...]] = []
        for index in range(count):
            machine = by_number[pool.machine_entities[index]]
            related = [
                by_number[entity_id]
                for entity_id in (
                    pool.requester_entities[index],
                    pool.provider_entities[index],
                    pool.input_inserter_entities[index],
                    pool.output_inserter_entities[index],
                )
            ]
            relative.append(
                tuple(sorted((entity.x - machine.x, entity.y - machine.y) for entity in related))
            )
        assert all(layout == relative[0] for layout in relative)
        # Every substation needs an energy interface inside its measured nine-tile supply
        # square. One source may feed several substations; inter-substation power wires are not
        # assumed in the headless fixture.
        substations = [entity for entity in entities if entity.name == "substation"]
        sources = [entity for entity in entities if entity.name == "electric-energy-interface"]
        assert substations and sources
        for substation in substations:
            assert any(
                abs(substation.x - source.x) <= 9.0 and abs(substation.y - source.y) <= 9.0
                for source in sources
            ), f"{count}-worker substation at ({substation.x}, {substation.y}) has no source"
        uncovered = [
            entity
            for entity in entities
            if entity.name not in ("substation", "electric-energy-interface")
            and not any(
                abs(entity.x - substation.x) <= 8.5 and abs(entity.y - substation.y) <= 8.5
                for substation in substations
            )
        ]
        assert not uncovered, f"{count}-worker pool has uncovered entities: {uncovered[:5]}"
        print(
            f"{count}-worker pool: entities={len(entities)} "
            f"controller_ports={len(pool.controller_ports)} "
            f"diagnostic_ports={len(pool.diagnostic_ports)} "
            f"roboports={1 + len(pool.extra_roboport_entities)}"
        )
