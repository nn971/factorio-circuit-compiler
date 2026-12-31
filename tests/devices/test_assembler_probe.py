"""Check the in-game probe's physical recorder separately from game mechanics."""

from dataclasses import replace

from examples.assembler_device_probe import (
    build_recorder,
    generate_assembler_device_probe_blueprint_string,
)
from factorio_circuit.blueprint.verify import (
    BlueprintPrototypeSpec,
    compiler_prototype_specs,
    verify_blueprint_structure,
)
from factorio_circuit.devices import AssemblerDevice
from factorio_circuit.simulate.devices import replay_trace, simulate_closed_loop


def test_instrumented_blueprint_is_reach_safe():
    specs = {
        name: replace(spec, maximum_wire_span=9)
        for name, spec in compiler_prototype_specs().items()
    }
    for name in (
        "small-lamp",
        "requester-chest",
        "bulk-inserter",
        "active-provider-chest",
        "assembling-machine-3",
    ):
        radius = 1.5 if name == "assembling-machine-3" else 0.5
        specs[name] = BlueprintPrototypeSpec((radius, radius), frozenset({1, 2}), 9)
    verify_blueprint_structure(
        generate_assembler_device_probe_blueprint_string(), prototype_specs=specs
    )


def test_recorder_keeps_one_tick_events_and_counts_working_ticks():
    # Synthetic dock timings. In-game measurements are still required.
    circuit = build_recorder(AssemblerDevice().build(), first_id=30).circuit

    def craft(tick, previous):
        age = tick - 7
        return {
            "enable": int(age >= 0),
            "working": int(11 <= age < 35),
            "finished": int(age == 35),
            "provider_contents": int(49 <= age < 51),
        }

    trace = simulate_closed_loop(circuit, craft, ticks=85)
    replay_trace(circuit, trace)
    assert trace[-1].outputs == {
        "working_tick": 11,
        "working_total": 24,
        "finished_tick": 35,
        "finished_total": 1,
        "provider_contents_tick": 49,
    }
