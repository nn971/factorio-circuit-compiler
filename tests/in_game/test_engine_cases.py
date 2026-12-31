"""Required engine acceptance cases for the unattended Factorio suite."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from factorio_circuit import (
    Circuit,
    OutputMaterializationPolicy,
    SignalId,
    compile_circuit,
)
from tests.in_game.conftest import EngineSession
from tests.in_game.trivial import trivial_fixture
from tools.factorio_test.archive import EngineEnvironment
from tools.factorio_test.blueprints import (
    bind_compiled_ports,
    calibration_blueprint,
    make_fixture,
    signal_map,
    vector_color_blueprint,
    vector_regression_lanes,
    verify_compiled_blueprint,
)
from tools.factorio_test.compare import (
    compare_trace_to_simulator,
    normalized_trace,
    observed_port_map,
    scalar_value,
    write_mismatch_artifact,
)
from tools.factorio_test.fixture import PortBinding, SignalRef, signal_key
from tools.factorio_test.launcher import artifact_root, new_run_id, run_fixture
from tools.factorio_test.records import EngineRunError, RunTrace

pytestmark = pytest.mark.acceptance

SCALAR_SCHEDULE = [5, 5, -2, 0, 0, 7, 0, 0, 0, 0, 0, 0]


def _expected_drive_map(port: PortBinding, value: object) -> dict[str, int]:
    if port.signal is not None:
        numeric = int(value)  # type: ignore[arg-type]
        return {port.signal.key: numeric} if numeric != 0 else {}
    mapping = value
    assert isinstance(mapping, Mapping)
    return {str(key): int(count) for key, count in mapping.items() if int(count) != 0}


def _assert_input_readback(
    trace_rows: Sequence[Mapping[str, object]],
    bindings: Mapping[str, PortBinding],
    driven_ports: Sequence[str],
    schedule: Sequence[Mapping[str, object]],
) -> None:
    for name in driven_ports:
        port = bindings[name]
        for index, row in enumerate(trace_rows):
            observed = observed_port_map(row, "input", port)  # type: ignore[arg-type]
            if index == 0 or index - 1 >= len(schedule):
                expected: dict[str, int] = {}
            else:
                expected = _expected_drive_map(port, schedule[index - 1][name])
            assert observed == expected, (
                f"input readback mismatch for {name} at index {index}: "
                f"expected {expected}, observed {observed}"
            )


def test_trivial_scenario_is_discovered_and_completes(engine_session: EngineSession) -> None:
    outcome = engine_session.trivial_outcome
    assert outcome.artifacts.record.status == "passed"
    assert len(outcome.artifacts.trace.rows) == 3
    assert outcome.exit_code == 0
    assert outcome.engine_version == "2.1.28"
    assert outcome.loaded_mods == {"core": "0.0.0", "base": "2.1.28"}
    assert outcome.verified_paths["write_data"] == str(outcome.run_dir.resolve())


def test_intentional_failed_scenario_is_reported(engine: EngineEnvironment) -> None:
    run_id = new_run_id("intentional_failure")
    fixture = trivial_fixture(
        engine_version=engine.version,
        run_id=run_id,
        record_rows=10,
        deadline_ticks=5,
    )
    with pytest.raises(EngineRunError, match="deadline"):
        run_fixture(fixture, engine=engine, timeout_seconds=60)
    run_dir = (artifact_root() / run_id).resolve()
    assert run_dir.is_dir()
    report = run_dir / "report.json"
    assert report.is_file()
    assert "deadline" in report.read_text(encoding="utf-8")


def test_calibration_direct_and_cascaded_tick_offsets(engine: EngineEnvironment) -> None:
    blueprint, ports = calibration_blueprint()
    bindings = {port.name: port for port in ports}
    schedule_values = [5, 5, 5, 0, -3, 7, 0, 0, 0, 0, 0, 0, 0, 0]
    schedule = [{"x": value} for value in schedule_values]
    fixture = make_fixture(
        case="calibration",
        run_id=new_run_id("calibration"),
        engine_version=engine.version,
        blueprint=blueprint,
        ports=ports,
        driven_ports=["x"],
        schedule=schedule,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=60)
    rows = outcome.artifacts.trace.rows
    _assert_input_readback(rows, bindings, ["x"], schedule)
    observed_input = [
        scalar_value(observed_port_map(row, "input", bindings["x"]), bindings["x"]) for row in rows
    ]
    direct = [
        scalar_value(observed_port_map(row, "output", bindings["direct"]), bindings["direct"])
        for row in rows
    ]
    one = [
        scalar_value(observed_port_map(row, "output", bindings["one"]), bindings["one"])
        for row in rows
    ]
    two = [
        scalar_value(observed_port_map(row, "output", bindings["two"]), bindings["two"])
        for row in rows
    ]
    assert observed_input[0] == 0
    assert set(observed_input) >= {5, -3, 7, 0}
    for index in range(len(rows)):
        assert direct[index] == observed_input[index], f"direct tap lag at {index}"
    for index in range(1, len(rows)):
        assert one[index] == observed_input[index - 1], f"one-stage lag at {index}"
    for index in range(2, len(rows)):
        assert two[index] == observed_input[index - 2], f"two-stage lag at {index}"
    # Rising and falling edges (including the return to zero) shift by exactly one and two ticks.
    edge_indices = [
        index
        for index in range(1, len(observed_input))
        if observed_input[index] != observed_input[index - 1]
    ]
    assert edge_indices
    for index in edge_indices:
        if index + 1 < len(rows):
            assert one[index + 1] == observed_input[index]
        if index + 2 < len(rows):
            assert two[index + 2] == observed_input[index]


def test_compiled_scalar_matches_physical_simulator(engine: EngineEnvironment) -> None:
    source = Circuit("in_game_scalar")
    x = source.input("x")
    source.output("y", x + 1)
    result = compile_circuit(source)
    verify_compiled_blueprint(result.blueprint_string)
    ports = bind_compiled_ports(result)
    bindings = {port.name: port for port in ports}
    schedule = [{"x": value} for value in SCALAR_SCHEDULE]
    fixture = make_fixture(
        case="compiled_scalar",
        run_id=new_run_id("compiled_scalar"),
        engine_version=engine.version,
        blueprint=result.blueprint_string,
        ports=ports,
        driven_ports=["x"],
        schedule=schedule,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=60)
    rows = outcome.artifacts.trace.rows
    _assert_input_readback(rows, bindings, ["x"], schedule)
    mismatch = compare_trace_to_simulator(
        outcome.artifacts.trace, result.physical_circuit, bindings
    )
    if mismatch is not None:
        write_mismatch_artifact(outcome.run_dir / "mismatch.json", mismatch)
        raise AssertionError(mismatch.describe())
    phase = next(port.phase for port in result.physical_circuit.outputs if port.name == "y")
    assert phase == 1
    observed_x = [
        scalar_value(observed_port_map(row, "input", bindings["x"]), bindings["x"]) for row in rows
    ]
    observed_y = [
        scalar_value(observed_port_map(row, "output", bindings["y"]), bindings["y"]) for row in rows
    ]
    for index in range(phase, len(rows)):
        assert observed_y[index] == observed_x[index - phase] + 1, (
            f"declared output phase mismatch at index {index}"
        )
    # The input returns to zero; the output returns to the +1 baseline.
    assert observed_x[-1] == 0
    assert observed_y[-1] == 1


def test_compiled_scalar_is_repeatable_across_fresh_runs(engine: EngineEnvironment) -> None:
    source = Circuit("in_game_scalar_repeat")
    x = source.input("x")
    source.output("y", x + 1)
    result = compile_circuit(source)
    verify_compiled_blueprint(result.blueprint_string)
    ports = bind_compiled_ports(result)
    schedule = [{"x": value} for value in SCALAR_SCHEDULE]

    def run_once() -> RunTrace:
        fixture = make_fixture(
            case="compiled_scalar_repeat",
            run_id=new_run_id("compiled_scalar_repeat"),
            engine_version=engine.version,
            blueprint=result.blueprint_string,
            ports=ports,
            driven_ports=["x"],
            schedule=schedule,
        )
        return run_fixture(fixture, engine=engine, timeout_seconds=60).artifacts.trace

    first = run_once()
    second = run_once()
    assert normalized_trace(first) == normalized_trace(second)


def test_vector_and_color_exact_maps_and_clear(engine: EngineEnvironment) -> None:
    blueprint, ports = vector_color_blueprint()
    bindings = {port.name: port for port in ports}
    shared = SignalRef("virtual", "signal-A")
    other = SignalRef("virtual", "signal-B")
    lanes = vector_regression_lanes()
    assert len(lanes) == 64
    assert len({lane.key for lane in lanes}) == 64
    vector_values = {lane.key: index + 1 for index, lane in enumerate(lanes)}
    red = signal_map((shared, 5), (other, 11))
    green = signal_map((shared, 7), (other, 13))
    red_negative = signal_map((shared, -3), (other, 11))
    green_negative = signal_map((shared, 7), (other, -13))
    same_shared = signal_map((shared, 5))
    schedule = [
        {"red_in": red, "green_in": green, "vec_in": vector_values},
        {"red_in": red, "green_in": green, "vec_in": vector_values},
        {
            "red_in": red_negative,
            "green_in": green_negative,
            "vec_in": vector_values,
        },
        {"red_in": {}, "green_in": {}, "vec_in": {}},
        {"red_in": same_shared, "green_in": same_shared, "vec_in": {}},
        {"red_in": {}, "green_in": {}, "vec_in": {}},
    ]
    fixture = make_fixture(
        case="vector_color",
        run_id=new_run_id("vector_color"),
        engine_version=engine.version,
        blueprint=blueprint,
        ports=ports,
        driven_ports=["red_in", "green_in", "vec_in"],
        schedule=schedule,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=60)
    rows = outcome.artifacts.trace.rows
    _assert_input_readback(rows, bindings, ["red_in", "green_in", "vec_in"], schedule)
    expected_inputs: list[dict[str, dict[str, int]]] = [
        {"red_in": {}, "green_in": {}, "vec_in": {}}
    ]
    for row in schedule:
        expected_inputs.append(
            {
                "red_in": dict(row["red_in"]),  # type: ignore[arg-type]
                "green_in": dict(row["green_in"]),  # type: ignore[arg-type]
                "vec_in": dict(row["vec_in"]),  # type: ignore[arg-type]
            }
        )

    def maps(index: int, direction: str) -> dict[str, dict[str, int]]:
        row = rows[index]
        names = (
            ("red_in", "green_in", "vec_in")
            if direction == "input"
            else ("red_out", "green_out", "vec_out")
        )
        return {
            name: observed_port_map(row, direction, bindings[name])  # type: ignore[arg-type]
            for name in names
        }

    for index, expected in enumerate(expected_inputs):
        observed = maps(index, "input")
        assert observed["red_in"] == expected["red_in"]
        assert observed["green_in"] == expected["green_in"]
        assert observed["vec_in"] == expected["vec_in"]
        outputs = maps(index, "output")
        assert outputs["red_out"] == expected["red_in"]
        assert outputs["green_out"] == expected["green_in"]
        assert outputs["vec_out"] == expected["vec_in"]
    # Distinct same-identity values do not leak across colours.
    assert maps(1, "output")["red_out"][shared.key] == 5
    assert maps(1, "output")["green_out"][shared.key] == 7
    assert maps(3, "output")["red_out"][shared.key] == -3
    assert maps(3, "output")["green_out"][shared.key] == 7
    # The 64-lane vector sample is exact, then fully cleared with no stale lanes.
    assert maps(1, "output")["vec_out"] == vector_values
    assert len(maps(1, "output")["vec_out"]) == 64
    for cleared_index in (4, 6):
        outputs = maps(cleared_index, "output")
        assert outputs["red_out"] == {}
        assert outputs["green_out"] == {}
        assert outputs["vec_out"] == {}


def test_event_crossing_sum_into_interval_and_valid(engine: EngineEnvironment) -> None:
    payload_signal = SignalId("virtual", "signal-no-entry")
    circuit = Circuit("in_game_sum_into")
    source = circuit.signal_event("source", guaranteed_min_separation=2)
    target = circuit.event("target", guaranteed_min_separation=3)
    summed = circuit.sum_into(source, target)
    circuit.output("sum", summed, policy=OutputMaterializationPolicy.VALID)
    result = compile_circuit(circuit)
    verify_compiled_blueprint(result.blueprint_string)
    ports = bind_compiled_ports(result)
    bindings = {port.name: port for port in ports}
    schedule: list[dict[str, object]] = []
    for index in range(32):
        payload: dict[str, int] = {}
        source_valid = 0
        target_valid = 0
        if index == 5:
            payload = signal_map((payload_signal, 2))
            source_valid = 1
        elif index == 7:
            payload = signal_map((payload_signal, 3))
            source_valid = 1
        elif index == 9:
            payload = signal_map((payload_signal, 5))
            source_valid = 1
            target_valid = 1
        elif index == 14:
            target_valid = 1
        schedule.append(
            {
                "source": payload,
                "source__valid": source_valid,
                "target__valid": target_valid,
            }
        )
    fixture = make_fixture(
        case="event_crossing",
        run_id=new_run_id("event_crossing"),
        engine_version=engine.version,
        blueprint=result.blueprint_string,
        ports=ports,
        driven_ports=["source", "source__valid", "target__valid"],
        schedule=schedule,
    )
    outcome = run_fixture(fixture, engine=engine, timeout_seconds=60)
    trace = outcome.artifacts.trace
    rows = trace.rows
    _assert_input_readback(rows, bindings, ["source", "source__valid", "target__valid"], schedule)
    mismatch = compare_trace_to_simulator(trace, result.physical_circuit, bindings)
    if mismatch is not None:
        write_mismatch_artifact(outcome.run_dir / "mismatch.json", mismatch)
        raise AssertionError(mismatch.describe())
    source_valid_rows = [
        index
        for index, row in enumerate(rows)
        if scalar_value(
            observed_port_map(row, "input", bindings["source__valid"]),
            bindings["source__valid"],
        )
        > 0
    ]
    target_valid_rows = [
        index
        for index, row in enumerate(rows)
        if scalar_value(
            observed_port_map(row, "input", bindings["target__valid"]),
            bindings["target__valid"],
        )
        > 0
    ]
    assert source_valid_rows == [6, 8, 10]
    assert target_valid_rows == [10, 15]
    source_payloads = {
        index: observed_port_map(rows[index], "input", bindings["source"])
        for index in source_valid_rows
    }
    sum_port = bindings["sum"]
    valid_port = bindings["sum__valid"]
    assert result.physical_circuit is not None
    phase = sum_port.phase
    assert valid_port.phase == phase
    valid_rows = [
        index
        for index, row in enumerate(rows)
        if scalar_value(observed_port_map(row, "output", valid_port), valid_port) != 0
    ]
    assert valid_rows == [target + phase for target in target_valid_rows]
    previous_target: int | None = None
    expected_sums: list[dict[str, int]] = []
    for target_row in target_valid_rows:
        expected: dict[str, int] = {}
        for source_row in source_valid_rows:
            if (
                previous_target is None or source_row > previous_target
            ) and source_row <= target_row:
                for key, count in source_payloads[source_row].items():
                    expected[key] = expected.get(key, 0) + count
        expected_sums.append(expected)
        output_index = target_row + phase
        observed_sum = observed_port_map(rows[output_index], "output", sum_port)
        observed_valid = scalar_value(
            observed_port_map(rows[output_index], "output", valid_port), valid_port
        )
        assert observed_valid == 1
        assert observed_sum == expected, (
            f"sum mismatch at target row {target_row}: expected {expected}, got {observed_sum}"
        )
        previous_target = target_row
    assert expected_sums[0] == {signal_key(payload_signal.kind, payload_signal.name): 10}
    assert expected_sums[1] == {}
    # The empty second interval is an occurrence with zero payload and valid high.
    second_output = target_valid_rows[1] + phase
    assert observed_port_map(rows[second_output], "output", sum_port) == {}
    assert (
        scalar_value(observed_port_map(rows[second_output], "output", valid_port), valid_port) == 1
    )
    for _index, row in enumerate(rows):
        valid = scalar_value(observed_port_map(row, "output", valid_port), valid_port)
        if valid == 0:
            assert observed_port_map(row, "output", sum_port) == {}
