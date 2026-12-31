"""Pure-Python unit tests for the unattended Factorio test runner."""

from __future__ import annotations

import io
import json
import re
import sys
import tarfile
from pathlib import Path

import pytest

from factorio_circuit import Circuit, compile_circuit
from factorio_circuit.blueprint.connectivity_verify import (
    BlueprintEndpoint,
    BlueprintNetExpectation,
    verify_blueprint_connectivity,
)
from factorio_circuit.blueprint.verify import (
    BlueprintVerificationError,
    compiler_prototype_specs,
    decode_blueprint_string,
)
from factorio_circuit.devices._blueprint import encode_blueprint
from factorio_circuit.simulate.physical import PhysicalSimulator
from tools.factorio_test.archive import EnginePrerequisiteError, _validate_archive_members
from tools.factorio_test.blueprints import (
    bind_compiled_ports,
    calibration_blueprint,
    make_fixture,
)
from tools.factorio_test.compare import (
    Mismatch,
    compare_snapshots,
    compare_trace_to_simulator,
)
from tools.factorio_test.fixture import (
    PortBinding,
    lua_string_module,
    validate_fixture,
)
from tools.factorio_test.launcher import run_command_with_timeout
from tools.factorio_test.records import (
    DuplicateTraceError,
    EngineRunError,
    IncompleteRunError,
    MissingRecordError,
    RunTrace,
    StaleRecordError,
    TraceOrderError,
    TraceRow,
    TruncatedTraceError,
    WrongVersionError,
    load_artifacts,
    load_completed_run,
)
from tools.factorio_test.repeatability import compare_artifact_roots

RUN_ID = "unit-run"
CASE = "unit-case"
ENGINE_VERSION = "2.1.28"


def _trace_rows(count: int = 3) -> list[dict[str, object]]:
    return [
        {"index": index, "tick": 10 + index, "inputs": {}, "outputs": {}, "probes": {}}
        for index in range(count)
    ]


def _write_artifacts(
    directory: Path,
    *,
    run_id: str = RUN_ID,
    case: str = CASE,
    engine_version: str = ENGINE_VERSION,
    schema: int = 1,
    record_complete: bool = True,
    trace_complete: bool = True,
    status: str = "passed",
    expected_rows: int = 3,
    observed_rows: int = 3,
    record_rows: list[dict[str, object]] | None = None,
    trace_rows: list[dict[str, object]] | None = None,
    record_extra: dict[str, object] | None = None,
    trace_extra: dict[str, object] | None = None,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    rows = trace_rows if trace_rows is not None else _trace_rows(expected_rows)
    record: dict[str, object] = {
        "schema": schema,
        "case": case,
        "run_id": run_id,
        "engine_version": engine_version,
        "status": status,
        "complete": record_complete,
        "expected_rows": expected_rows,
        "observed_rows": observed_rows,
        "diagnostics": [],
        "trace_file": f"{run_id}.trace.json",
    }
    if record_rows is not None:
        record["rows"] = record_rows
    if record_extra:
        record.update(record_extra)
    trace: dict[str, object] = {
        "schema": schema,
        "case": case,
        "run_id": run_id,
        "engine_version": engine_version,
        "complete": trace_complete,
        "expected_rows": expected_rows,
        "rows": rows,
    }
    if trace_extra:
        trace.update(trace_extra)
    (directory / f"{run_id}.record.json").write_text(json.dumps(record), encoding="utf-8")
    (directory / f"{run_id}.trace.json").write_text(json.dumps(trace), encoding="utf-8")


def _load(directory: Path, **overrides: object):
    kwargs: dict[str, object] = {
        "run_id": RUN_ID,
        "expected_case": CASE,
        "expected_engine_version": ENGINE_VERSION,
        "expected_rows": 3,
    }
    kwargs.update(overrides)
    return load_artifacts(directory, **kwargs)  # type: ignore[arg-type]


def test_valid_artifacts_load(tmp_path: Path) -> None:
    _write_artifacts(tmp_path)
    artifacts = _load(tmp_path)
    assert artifacts.record.status == "passed"
    assert len(artifacts.trace.rows) == 3


def test_missing_record_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(MissingRecordError):
        _load(tmp_path)


def test_stale_record_run_id_and_mtime_are_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path)
    record_path = tmp_path / f"{RUN_ID}.record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["run_id"] = "other-run"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(StaleRecordError):
        _load(tmp_path)
    _write_artifacts(tmp_path)
    with pytest.raises(StaleRecordError):
        _load(tmp_path, minimum_mtime=4_000_000_000.0)


def test_truncated_trace_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path, trace_rows=_trace_rows(2))
    with pytest.raises(TruncatedTraceError):
        _load(tmp_path)


def test_duplicate_rows_are_rejected(tmp_path: Path) -> None:
    rows = _trace_rows(3)
    rows[1]["index"] = 0
    _write_artifacts(tmp_path, trace_rows=rows)
    with pytest.raises(DuplicateTraceError):
        _load(tmp_path)


def test_out_of_order_rows_are_rejected(tmp_path: Path) -> None:
    rows = _trace_rows(3)
    rows[1]["index"], rows[2]["index"] = 2, 1
    rows[1]["tick"], rows[2]["tick"] = 12, 11
    _write_artifacts(tmp_path, trace_rows=rows)
    with pytest.raises(TraceOrderError):
        _load(tmp_path)


def test_non_consecutive_ticks_are_rejected(tmp_path: Path) -> None:
    rows = _trace_rows(3)
    rows[2]["tick"] = 20
    _write_artifacts(tmp_path, trace_rows=rows)
    with pytest.raises(TraceOrderError):
        _load(tmp_path)


@pytest.mark.parametrize(
    "overrides",
    [{"engine_version": "2.0.0"}, {"schema": 2}],
)
def test_wrong_version_or_schema_is_rejected(tmp_path: Path, overrides: dict[str, object]) -> None:
    _write_artifacts(tmp_path, **overrides)
    with pytest.raises(WrongVersionError):
        _load(tmp_path)


def test_passing_record_with_complete_false_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path, record_complete=False)
    with pytest.raises(IncompleteRunError, match="final record is marked incomplete"):
        _load(tmp_path)


def test_passing_record_with_missing_complete_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path)
    record_path = tmp_path / f"{RUN_ID}.record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    del record["complete"]
    record_path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(IncompleteRunError, match="missing field 'complete'"):
        _load(tmp_path)


def test_passing_trace_with_complete_false_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path, trace_complete=False)
    with pytest.raises(IncompleteRunError, match="trace is marked incomplete"):
        _load(tmp_path)


def test_passing_trace_with_missing_complete_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path)
    trace_path = tmp_path / f"{RUN_ID}.trace.json"
    trace = json.loads(trace_path.read_text(encoding="utf-8"))
    del trace["complete"]
    trace_path.write_text(json.dumps(trace), encoding="utf-8")
    with pytest.raises(IncompleteRunError, match="trace complete must be a boolean"):
        _load(tmp_path)


def test_failed_engine_status_reports_diagnostics(tmp_path: Path) -> None:
    _write_artifacts(
        tmp_path,
        status="failed",
        record_extra={"diagnostics": ["setup failed: missing wire"]},
    )
    with pytest.raises(EngineRunError, match="missing wire"):
        _load(tmp_path)


def test_zero_exit_without_completion_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(IncompleteRunError, match="exited 0"):
        load_completed_run(
            tmp_path,
            exit_code=0,
            run_id=RUN_ID,
            expected_case=CASE,
            expected_engine_version=ENGINE_VERSION,
            expected_rows=3,
        )


def test_timeout_terminates_child() -> None:
    result = run_command_with_timeout(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        timeout_seconds=0.4,
    )
    assert result.timed_out is True
    assert result.returncode != 0
    assert result.duration_seconds < 10
    quick = run_command_with_timeout(
        [sys.executable, "-c", "print('ok')"],
        timeout_seconds=5,
    )
    assert quick.timed_out is False
    assert quick.returncode == 0
    assert quick.stdout.strip() == "ok"


def test_comparator_identifies_first_mismatch_for_one_tick_shift() -> None:
    expected = [
        {"y": 0},
        {"y": 1},
        {"y": 6},
        {"y": -1},
        {"y": 1},
    ]
    actual = [
        {"y": 1},
        {"y": 6},
        {"y": -1},
        {"y": 1},
        {"y": 1},
    ]
    mismatch = compare_snapshots(expected, actual, ticks=[10, 11, 12, 13, 14])
    assert isinstance(mismatch, Mismatch)
    assert mismatch.index == 0
    assert mismatch.port == "y"
    assert mismatch.tick == 10
    assert mismatch.expected == 0
    assert mismatch.actual == 1
    assert "first mismatch at index 0 tick 10 port 'y'" in mismatch.describe()


def test_comparator_reports_port_and_neighbours() -> None:
    expected = [{"a": 1, "b": 2}, {"a": 3, "b": 4}, {"a": 5, "b": 6}]
    actual = [{"a": 1, "b": 2}, {"a": 3, "b": 9}, {"a": 5, "b": 6}]
    mismatch = compare_snapshots(expected, actual)
    assert mismatch is not None
    assert (mismatch.index, mismatch.port) == (1, "b")
    assert mismatch.expected == 4 and mismatch.actual == 9
    assert mismatch.expected_neighbors == (
        {"a": 1, "b": 2},
        {"a": 3, "b": 4},
        {"a": 5, "b": 6},
    )


def test_removed_expected_wire_is_detected_by_independent_verifier() -> None:
    source = Circuit("wire_mutation")
    source.output("y", source.input("x") + 1)
    result = compile_circuit(source)
    decoded = decode_blueprint_string(result.blueprint_string)
    blueprint = dict(decoded["blueprint"])
    wires = [list(wire) for wire in blueprint["wires"]]
    assert [1, 1, 2, 1] in wires
    blueprint["wires"] = [wire for wire in wires if wire != [1, 1, 2, 1]]
    mutated = encode_blueprint(blueprint)
    with pytest.raises(BlueprintVerificationError, match="disconnected"):
        verify_blueprint_connectivity(
            mutated,
            prototype_specs=compiler_prototype_specs(),
            expected_nets=(
                BlueprintNetExpectation(
                    "input-to-adder",
                    (BlueprintEndpoint(1, 1), BlueprintEndpoint(2, 1)),
                ),
            ),
        )
    # The unmutated artifact still satisfies the same independent expectation.
    verify_blueprint_connectivity(
        result.blueprint_string,
        prototype_specs=compiler_prototype_specs(),
        expected_nets=(
            BlueprintNetExpectation(
                "input-to-adder",
                (BlueprintEndpoint(1, 1), BlueprintEndpoint(2, 1)),
            ),
        ),
    )


def _scalar_observation(port: PortBinding, value: int) -> dict[str, object]:
    assert port.signal is not None
    signals = (
        []
        if value == 0
        else [
            {
                "type": port.signal.kind,
                "name": port.signal.name,
                "quality": port.signal.quality,
                "count": value,
            }
        ]
    )
    return {"connector_present": True, "connected": True, "signals": signals}


def _simulator_trace_row(
    index: int,
    tick: int,
    x_port: PortBinding,
    y_port: PortBinding,
    x_value: int,
    y_value: int,
) -> TraceRow:
    return TraceRow(
        index=index,
        tick=tick,
        raw={
            "index": index,
            "tick": tick,
            "inputs": {"x": _scalar_observation(x_port, x_value)},
            "outputs": {"y": _scalar_observation(y_port, y_value)},
            "probes": {},
            "applied": {},
        },
    )


def test_simulator_comparison_reports_the_physical_output_port() -> None:
    source = Circuit("simulator_port_mismatch")
    x = source.input("x")
    source.output("y", x + 1)
    result = compile_circuit(source)
    ports = bind_compiled_ports(result)
    bindings = {port.name: port for port in ports}
    simulator = PhysicalSimulator(result.physical_circuit)
    values = [0, 5, 5, 0, 0]
    rows: list[TraceRow] = []
    for index, value in enumerate(values):
        observed = simulator.step({"x": value})
        rows.append(
            _simulator_trace_row(
                index,
                100 + index,
                bindings["x"],
                bindings["y"],
                value,
                int(observed[0]),
            )
        )
    trace = RunTrace(
        schema=1,
        case=CASE,
        run_id=RUN_ID,
        engine_version=ENGINE_VERSION,
        complete=True,
        expected_rows=len(rows),
        rows=tuple(rows),
        raw={},
    )
    assert compare_trace_to_simulator(trace, result.physical_circuit, bindings) is None
    mutated = list(rows)
    mutated[2] = _simulator_trace_row(2, 102, bindings["x"], bindings["y"], values[2], 999)
    bad_trace = RunTrace(
        schema=1,
        case=CASE,
        run_id=RUN_ID,
        engine_version=ENGINE_VERSION,
        complete=True,
        expected_rows=len(rows),
        rows=tuple(mutated),
        raw={},
    )
    mismatch = compare_trace_to_simulator(bad_trace, result.physical_circuit, bindings)
    assert isinstance(mismatch, Mismatch)
    assert mismatch.index == 2
    assert mismatch.tick == 102
    assert mismatch.port == "y"
    assert mismatch.expected == {bindings["y"].signal.key: 6}  # type: ignore[union-attr]
    assert mismatch.actual == {bindings["y"].signal.key: 999}  # type: ignore[union-attr]
    assert "port 'y'" in mismatch.describe()


def test_fixture_requires_explicit_full_drive_rows() -> None:
    blueprint, ports = calibration_blueprint()
    fixture = make_fixture(
        case="fixture-validation",
        run_id="fixture-validation-run",
        engine_version=ENGINE_VERSION,
        blueprint=blueprint,
        ports=ports,
        driven_ports=["x"],
        schedule=[{"x": 5}],
    )
    validate_fixture(fixture)
    broken = make_fixture(
        case="fixture-validation",
        run_id="fixture-validation-run",
        engine_version=ENGINE_VERSION,
        blueprint=blueprint,
        ports=ports,
        driven_ports=["x"],
        schedule=[{"other": 5}],
    )
    with pytest.raises(ValueError, match="exactly the driven ports"):
        validate_fixture(broken)


def test_vector_schedule_rejects_malformed_signal_key() -> None:
    blueprint, ports = calibration_blueprint()
    vector_port = PortBinding("x", "input", 1, 1, "red", None)
    fixture = make_fixture(
        case="fixture-vector-validation",
        run_id="fixture-vector-validation-run",
        engine_version=ENGINE_VERSION,
        blueprint=blueprint,
        ports=(vector_port, *ports[1:]),
        driven_ports=["x"],
        schedule=[{"x": {"bad-key": 1}}],
    )
    with pytest.raises(ValueError, match="signal key"):
        validate_fixture(fixture)


def test_lua_fixture_module_chooses_a_safe_long_string_delimiter() -> None:
    blueprint, ports = calibration_blueprint()
    fixture = make_fixture(
        case="lua]=]encoding",
        run_id="lua-encoding-run",
        engine_version=ENGINE_VERSION,
        blueprint=blueprint,
        ports=ports,
        driven_ports=["x"],
        schedule=[{"x": 1}],
    )
    encoded = lua_string_module(fixture)
    match = re.match(r"^return \{ json = \[(=*)\[(.*)\]\1\] \}$", encoded, re.DOTALL)
    assert match is not None
    delimiter = match.group(1)
    payload = match.group(2)
    assert f"]{delimiter}]" not in payload
    assert "]=]" in payload


def test_archive_member_validation_rejects_traversal_and_links() -> None:
    data = b"not a real archive"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("../escape.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    buffer.seek(0)
    with (
        tarfile.open(fileobj=buffer, mode="r") as archive,
        pytest.raises(EnginePrerequisiteError, match="unsafe archive member"),
    ):
        _validate_archive_members(archive)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        archive.addfile(info)
    buffer.seek(0)
    with (
        tarfile.open(fileobj=buffer, mode="r") as archive,
        pytest.raises(EnginePrerequisiteError, match="unsupported archive member"),
    ):
        _validate_archive_members(archive)


def test_repeatability_comparison_accepts_matching_traces_and_detects_difference(
    tmp_path: Path,
) -> None:
    before_root = tmp_path / "before"
    after_root = tmp_path / "after"
    for root, run_id in ((before_root, "before-run"), (after_root, "after-run")):
        _write_artifacts(
            root / "case-run" / "script-output",
            run_id=run_id,
        )
    summary = compare_artifact_roots(before_root, after_root)
    assert summary["repeatable"] is True
    assert summary["mismatches"] == []
    assert summary["runs"] == {
        "before": {"passed": 1, "failed": 0},
        "after": {"passed": 1, "failed": 0},
    }
    rows = _trace_rows(3)
    rows[1]["outputs"] = {
        "y": {
            "connector_present": True,
            "connected": True,
            "signals": [
                {
                    "type": "virtual",
                    "name": "signal-A",
                    "quality": "normal",
                    "count": 9,
                }
            ],
        }
    }
    _write_artifacts(
        after_root / "case-run" / "script-output",
        run_id="after-run",
        trace_rows=rows,
    )
    mismatch = compare_artifact_roots(before_root, after_root)
    assert mismatch["repeatable"] is False
    assert mismatch["mismatches"] == [{"case": CASE, "reason": "normalized trace differs"}]
