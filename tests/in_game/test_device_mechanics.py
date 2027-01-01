"""Measured Factorio 2.1.28 device mechanics used by the worker stop/switch contract."""

from __future__ import annotations

import pytest

from factorio_circuit.devices._blueprint import encode_blueprint
from tests.in_game.j3_support import j3_blueprint, j3_ports, j3_probes
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import make_fixture
from tools.factorio_test.compare import observed_port_map, scalar_value
from tools.factorio_test.fixture import PortBinding, SignalRef
from tools.factorio_test.launcher import new_run_id, run_fixture

pytestmark = pytest.mark.acceptance

GEAR = {"item:iron-gear-wheel:normal": 1}
CABLE = {"item:copper-cable:normal": 1}
RESEARCH = ("electronics", "logistics", "logistics-2", "logistic-robotics", "construction-robotics")


def _run_recipe_probe(engine: EngineEnvironment, schedule: list[dict[str, object]], *, case: str):
    encoded = j3_blueprint()
    ports = j3_ports(encoded)
    fixture = make_fixture(
        case=case,
        run_id=new_run_id(case),
        engine_version=engine.version,
        blueprint=encoded,
        ports=ports,
        driven_ports=["recipe", "enable"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 400,
        probes=j3_probes(),
        actions=[
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": "iron-plate", "count": 20, "inventory": "chest"},
            },
            {
                "tick_index": 0,
                "kind": "insert_items",
                "entity": 16,
                "payload": {"item": "copper-plate", "count": 20, "inventory": "chest"},
            },
        ],
        research=RESEARCH,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=180)
    return outcome.artifacts, ports


def _signal_name(value: str) -> str:
    return value.split(":")[1]


def _vector_names(row, direction: str, port) -> tuple[str, ...]:
    return tuple(sorted(_signal_name(key) for key in observed_port_map(row, direction, port)))


def _scalar(row, port) -> int:
    return scalar_value(observed_port_map(row, "output", port), port)


def test_recipe_readback_lags_machine_change_by_two_ticks(engine: EngineEnvironment) -> None:
    schedule = [{"recipe": GEAR, "enable": 0} for _ in range(20)] + [
        {"recipe": CABLE, "enable": 0} for _ in range(30)
    ]
    artifacts, ports = _run_recipe_probe(engine, schedule, case="probe_recipe_readback")
    rows = artifacts.trace.rows
    recipe = next(port for port in ports if port.name == "recipe")
    ingredients = next(port for port in ports if port.name == "ingredients")
    input_change = None
    machine_change = None
    ingredient_change = None
    previous = None
    for index, row in enumerate(rows):
        observed = _vector_names(row, "input", recipe)
        machine = row.probes["machine"]["fields"].get("recipe")
        reading = _vector_names(row, "output", ingredients)
        if previous is not None:
            if input_change is None and observed != previous[0] and observed == ("copper-cable",):
                input_change = index
            if machine_change is None and machine == "copper-cable":
                machine_change = index
            if (
                ingredient_change is None
                and reading == ("copper-plate",)
                and previous[2] == ("iron-plate",)
            ):
                ingredient_change = index
        previous = (observed, machine, reading)
    assert input_change is not None and machine_change is not None and ingredient_change is not None
    assert machine_change - input_change == 2
    assert ingredient_change - machine_change == 2


def test_mid_craft_disable_freezes_and_recipe_switch_does_not_cancel(
    engine: EngineEnvironment,
) -> None:
    schedule = (
        [{"recipe": GEAR, "enable": 0} for _ in range(40)]
        + [{"recipe": GEAR, "enable": 1} for _ in range(55)]
        + [{"recipe": GEAR, "enable": 0} for _ in range(40)]
        + [{"recipe": CABLE, "enable": 1} for _ in range(180)]
    )
    artifacts, ports = _run_recipe_probe(engine, schedule, case="probe_pause_switch")
    rows = artifacts.trace.rows
    enable = next(port for port in ports if port.name == "enable")
    finished = next(port for port in ports if port.name == "finished")
    working = next(port for port in ports if port.name == "working")
    enable_values = [scalar_value(observed_port_map(row, "input", enable), enable) for row in rows]
    first_high = next(i for i, value in enumerate(enable_values) if value > 0)
    disable = next(i for i in range(first_high + 1, len(rows)) if enable_values[i] == 0)
    reenable = next(i for i in range(disable + 1, len(rows)) if enable_values[i] > 0)
    progress = [float(row.probes["machine"]["fields"]["crafting_progress"]) for row in rows]
    paused = None
    for index in range(disable, reenable - 6):
        value = progress[index]
        if (
            value > 0
            and all(progress[offset] == value for offset in range(index, index + 6))
            and all(_scalar(rows[offset], working) == 0 for offset in range(index + 2, index + 6))
        ):
            paused = index
            break
    assert paused is not None
    assert all(_scalar(rows[index], finished) == 0 for index in range(disable, reenable))
    finish_i = next(i for i in range(reenable, len(rows)) if _scalar(rows[i], finished) > 0)
    assert _scalar(rows[finish_i], finished) == 1
    assert any(
        rows[index].probes["machine"]["fields"]["recipe"] == "iron-gear-wheel"
        for index in range(reenable, finish_i + 1)
    )
    # The paused old craft finishes before the switched recipe is applied.
    after = next(
        i
        for i in range(finish_i, len(rows))
        if rows[i].probes["machine"]["fields"]["recipe"] == "copper-cable"
    )
    assert after > finish_i
    cable_finishes = [i for i in range(after, len(rows)) if _scalar(rows[i], finished) > 0]
    assert cable_finishes
    assert rows[cable_finishes[0]].probes["machine"]["fields"]["recipe"] == "copper-cable"


def test_continuous_enable_emits_single_tick_native_finish_pulses(
    engine: EngineEnvironment,
) -> None:
    schedule = [{"recipe": GEAR, "enable": 0} for _ in range(40)] + [
        {"recipe": GEAR, "enable": 1} for _ in range(300)
    ]
    artifacts, ports = _run_recipe_probe(engine, schedule, case="probe_repeated_finish")
    rows = artifacts.trace.rows
    finished = next(port for port in ports if port.name == "finished")
    values = [_scalar(row, finished) for row in rows]
    pulses = [index for index, value in enumerate(values) if value != 0]
    assert len(pulses) >= 2
    for index in pulses:
        assert values[index] == 1
        assert values[index + 1 if index + 1 < len(values) else index] == 0
    products = [int(row.probes["machine"]["fields"]["products_finished"]) for row in rows]
    for index in pulses:
        assert products[index] >= 1
    increments = sum(1 for i in range(1, len(products)) if products[i] != products[i - 1])
    assert increments == len(pulses)


def test_each_plus_zero_fixed_output_reduces_vector_in_engine(engine: EngineEnvironment) -> None:
    blueprint = {
        "item": "blueprint",
        "label": "each plus zero",
        "version": 562949955518464,
        "entities": [
            {
                "entity_number": 1,
                "name": "constant-combinator",
                "position": {"x": 1.5, "y": 1.5},
                "player_description": "values input",
            },
            {
                "entity_number": 2,
                "name": "arithmetic-combinator",
                "position": {"x": 4.0, "y": 1.5},
                "direction": 4,
                "player_description": "vector total",
                "control_behavior": {
                    "arithmetic_conditions": {
                        "operation": "+",
                        "first_signal": {"type": "virtual", "name": "signal-each"},
                        "first_signal_networks": {"red": False, "green": True},
                        "second_constant": 0,
                        "output_signal": {"type": "virtual", "name": "signal-D"},
                    }
                },
            },
            {
                "entity_number": 3,
                "name": "constant-combinator",
                "position": {"x": 7.5, "y": 1.5},
                "player_description": "sum output",
            },
        ],
        "wires": [[1, 2, 2, 2], [2, 4, 3, 2]],
    }
    ports = (
        PortBinding("values", "input", 1, 2, "green", None),
        PortBinding(
            "sum",
            "output",
            3,
            2,
            "green",
            SignalRef("virtual", "signal-D"),
        ),
    )
    vectors = [
        {"item:iron-plate:normal": 5, "item:copper-plate:normal": 3},
        {"item:iron-plate:normal": -5, "item:copper-plate:normal": 3},
        {"item:iron-plate:normal": 5, "item:copper-plate:normal": -5},
        {"item:iron-plate:normal": 7},
        {"item:iron-plate:normal": 5, "item:copper-plate:normal": 3, "item:coal:normal": -8},
        {},
    ]
    schedule = [{"values": values} for values in vectors] + [{"values": {}} for _ in range(5)]
    fixture = make_fixture(
        case="each_plus_zero_engine",
        run_id=new_run_id("each_plus_zero_engine"),
        engine_version=engine.version,
        blueprint=encode_blueprint(blueprint),
        ports=ports,
        driven_ports=["values"],
        schedule=schedule,
        record_rows=len(schedule) + 1,
        deadline_ticks=len(schedule) + 30,
    )
    artifact = run_fixture(fixture, engine=engine, timeout_seconds=120)
    rows = artifact.artifacts.trace.rows
    sums = [scalar_value(observed_port_map(row, "output", ports[1]), ports[1]) for row in rows]
    assert sums[:9] == [0, 0, 8, -2, 0, 7, 0, 0, 0]
