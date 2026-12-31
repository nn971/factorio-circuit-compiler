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
from tools.factorio_test.archive import EnginePrerequisiteError, _validate_archive_members
from tools.factorio_test.blueprints import calibration_blueprint, make_fixture
from tools.factorio_test.compare import Mismatch, compare_snapshots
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
    StaleRecordError,
    TraceOrderError,
    TruncatedTraceError,
    WrongVersionError,
    load_artifacts,
    load_completed_run,
)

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
    complete: bool = True,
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
        "complete": complete,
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


def test_incomplete_record_is_rejected(tmp_path: Path) -> None:
    _write_artifacts(tmp_path, complete=False)
    with pytest.raises(IncompleteRunError):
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
