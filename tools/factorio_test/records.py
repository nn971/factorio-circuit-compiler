"""Validation of Factorio scenario traces and final run records."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

TRACE_SCHEMA = 1


class RunRecordError(RuntimeError):
    """Base class for malformed or incomplete acceptance-run artifacts."""


class MissingRecordError(RunRecordError):
    """The expected final record was not written."""


class StaleRecordError(RunRecordError):
    """The record belongs to another run or predates this launch."""


class WrongVersionError(RunRecordError):
    """The record schema or engine version does not match the expected contract."""


class IncompleteRunError(RunRecordError):
    """The process exited without a complete trace/record."""


class EngineRunError(RunRecordError):
    """The engine scenario reported a failed status."""


class TruncatedTraceError(RunRecordError):
    """The trace has fewer rows than its record declares."""


class DuplicateTraceError(RunRecordError):
    """A trace row index or tick is duplicated."""


class TraceOrderError(RunRecordError):
    """Trace rows are missing, out of order, or have non-consecutive ticks."""


@dataclass(frozen=True, slots=True)
class FinalRecord:
    schema: int
    case: str
    run_id: str
    engine_version: str
    status: str
    complete: bool
    expected_rows: int
    observed_rows: int
    diagnostics: tuple[str, ...]
    trace_file: str
    raw: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class TraceRow:
    index: int
    tick: int
    raw: Mapping[str, object]

    @property
    def inputs(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self.raw.get("inputs", {}))

    @property
    def outputs(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self.raw.get("outputs", {}))

    @property
    def probes(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self.raw.get("probes", {}))

    @property
    def applied(self) -> Mapping[str, object]:
        return cast(Mapping[str, object], self.raw.get("applied", {}))


@dataclass(frozen=True, slots=True)
class RunTrace:
    schema: int
    case: str
    run_id: str
    engine_version: str
    complete: bool
    expected_rows: int
    rows: tuple[TraceRow, ...]
    raw: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class RunArtifacts:
    record: FinalRecord
    trace: RunTrace
    record_path: Path
    trace_path: Path


def _load_mapping(path: Path, label: str) -> Mapping[str, object]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise MissingRecordError(f"{label} is missing: {path}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IncompleteRunError(f"{label} is not valid JSON: {path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise IncompleteRunError(f"{label} must be a JSON object: {path}")
    return cast(Mapping[str, object], raw)


def load_artifacts(
    script_output_dir: Path,
    *,
    run_id: str,
    expected_case: str,
    expected_engine_version: str,
    expected_schema: int = TRACE_SCHEMA,
    expected_rows: int | None = None,
    minimum_mtime: float | None = None,
) -> RunArtifacts:
    """Load and validate one run's record and trace against the launch contract."""

    record_path = script_output_dir / f"{run_id}.record.json"
    if not record_path.exists():
        raise MissingRecordError(f"final record is missing: {record_path}")
    if minimum_mtime is not None and record_path.stat().st_mtime < minimum_mtime:
        raise StaleRecordError(
            f"final record predates the launch: {record_path} "
            f"mtime={record_path.stat().st_mtime} launch={minimum_mtime}"
        )
    record_raw = _load_mapping(record_path, "final record")
    record = _parse_record(record_raw)
    if record.run_id != run_id:
        raise StaleRecordError(
            f"final record run_id {record.run_id!r} does not match launched run {run_id!r}"
        )
    if record.case != expected_case:
        raise RunRecordError(
            f"final record case {record.case!r} does not match expected {expected_case!r}"
        )
    if record.schema != expected_schema:
        raise WrongVersionError(
            f"final record schema {record.schema} does not match {expected_schema}"
        )
    if record.engine_version != expected_engine_version:
        raise WrongVersionError(
            f"final record engine version {record.engine_version!r} "
            f"does not match {expected_engine_version!r}"
        )
    if record.status != "passed":
        diagnostics = "; ".join(record.diagnostics) or "no diagnostics"
        raise EngineRunError(f"engine scenario failed: {diagnostics}")
    if not record.complete:
        raise IncompleteRunError("final record is marked incomplete")
    if expected_rows is not None and record.expected_rows != expected_rows:
        raise IncompleteRunError(
            f"final record expected_rows {record.expected_rows} does not match fixture "
            f"{expected_rows}"
        )
    if record.observed_rows != record.expected_rows:
        raise TruncatedTraceError(
            f"final record observed_rows {record.observed_rows} != "
            f"expected_rows {record.expected_rows}"
        )

    trace_path = script_output_dir / record.trace_file
    if "/" in record.trace_file or "\\" in record.trace_file or not record.trace_file:
        raise IncompleteRunError(f"unsafe trace file name in record: {record.trace_file!r}")
    if not trace_path.exists():
        raise IncompleteRunError(f"trace file is missing: {trace_path}")
    trace_raw = _load_mapping(trace_path, "trace")
    trace = _parse_trace(trace_raw)
    if trace.run_id != run_id:
        raise StaleRecordError(
            f"trace run_id {trace.run_id!r} does not match launched run {run_id!r}"
        )
    if trace.case != expected_case:
        raise RunRecordError(f"trace case {trace.case!r} does not match expected {expected_case!r}")
    if trace.schema != expected_schema:
        raise WrongVersionError(f"trace schema {trace.schema} does not match {expected_schema}")
    if trace.engine_version != expected_engine_version:
        raise WrongVersionError(
            f"trace engine version {trace.engine_version!r} "
            f"does not match {expected_engine_version!r}"
        )
    if not trace.complete:
        raise IncompleteRunError("trace is marked incomplete")
    if trace.expected_rows != record.expected_rows:
        raise IncompleteRunError(
            f"trace expected_rows {trace.expected_rows} does not match record "
            f"{record.expected_rows}"
        )
    if len(trace.rows) != record.observed_rows:
        raise TruncatedTraceError(
            f"trace has {len(trace.rows)} rows but record declares {record.observed_rows}"
        )
    _validate_trace_rows(trace.rows)
    return RunArtifacts(record, trace, record_path, trace_path)


def load_completed_run(
    script_output_dir: Path,
    *,
    exit_code: int,
    run_id: str,
    expected_case: str,
    expected_engine_version: str,
    expected_schema: int = TRACE_SCHEMA,
    expected_rows: int | None = None,
    minimum_mtime: float | None = None,
) -> RunArtifacts:
    """Require a completed passing record and a zero process exit status."""

    try:
        artifacts = load_artifacts(
            script_output_dir,
            run_id=run_id,
            expected_case=expected_case,
            expected_engine_version=expected_engine_version,
            expected_schema=expected_schema,
            expected_rows=expected_rows,
            minimum_mtime=minimum_mtime,
        )
    except MissingRecordError as exc:
        if exit_code == 0:
            raise IncompleteRunError(
                f"engine exited 0 without completing a final record: {exc}"
            ) from exc
        raise
    if exit_code != 0:
        diagnostics = "; ".join(artifacts.record.diagnostics) or "no diagnostics"
        raise EngineRunError(f"engine exited {exit_code} despite a passed record: {diagnostics}")
    return artifacts


def _parse_record(raw: Mapping[str, object]) -> FinalRecord:
    try:
        schema = _int_field(raw, "schema")
        case = _str_field(raw, "case")
        run_id = _str_field(raw, "run_id")
        engine_version = _str_field(raw, "engine_version")
        status = _str_field(raw, "status")
        complete = _bool_field(raw, "complete")
        expected_rows = _int_field(raw, "expected_rows")
        observed_rows = _int_field(raw, "observed_rows")
        trace_file = _str_field(raw, "trace_file")
    except KeyError as exc:
        raise IncompleteRunError(f"final record is missing field {exc}") from exc
    diagnostics_raw = raw.get("diagnostics", ())
    if isinstance(diagnostics_raw, Mapping) and not diagnostics_raw:
        diagnostics_raw = ()
    if not isinstance(diagnostics_raw, Sequence) or isinstance(diagnostics_raw, str):
        raise IncompleteRunError("final record diagnostics must be an array")
    diagnostics = tuple(str(item) for item in diagnostics_raw)
    if status not in ("passed", "failed"):
        raise IncompleteRunError(f"final record has invalid status {status!r}")
    return FinalRecord(
        schema=schema,
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        status=status,
        complete=complete,
        expected_rows=expected_rows,
        observed_rows=observed_rows,
        diagnostics=diagnostics,
        trace_file=trace_file,
        raw=raw,
    )


def _parse_trace(raw: Mapping[str, object]) -> RunTrace:
    try:
        schema = _int_field(raw, "schema")
        case = _str_field(raw, "case")
        run_id = _str_field(raw, "run_id")
        engine_version = _str_field(raw, "engine_version")
        expected_rows = _int_field(raw, "expected_rows")
    except KeyError as exc:
        raise IncompleteRunError(f"trace is missing field {exc}") from exc
    complete = raw.get("complete")
    if type(complete) is not bool:
        raise IncompleteRunError("trace complete must be a boolean")
    rows_raw = raw.get("rows")
    if not isinstance(rows_raw, Sequence) or isinstance(rows_raw, str):
        raise IncompleteRunError("trace rows must be an array")
    rows: list[TraceRow] = []
    for position, item in enumerate(rows_raw):
        if not isinstance(item, Mapping):
            raise IncompleteRunError(f"trace row {position} must be an object")
        row = cast(Mapping[str, object], item)
        try:
            index = _int_field(row, "index")
            tick = _int_field(row, "tick")
        except KeyError as exc:
            raise IncompleteRunError(f"trace row {position} is missing field {exc}") from exc
        rows.append(TraceRow(index=index, tick=tick, raw=row))
    return RunTrace(
        schema=schema,
        case=case,
        run_id=run_id,
        engine_version=engine_version,
        complete=complete,
        expected_rows=expected_rows,
        rows=tuple(rows),
        raw=raw,
    )


def _validate_trace_rows(rows: Sequence[TraceRow]) -> None:
    if not rows:
        raise TruncatedTraceError("trace has no rows")
    seen_indices: set[int] = set()
    seen_ticks: set[int] = set()
    for position, row in enumerate(rows):
        if row.index in seen_indices:
            raise DuplicateTraceError(f"duplicate trace row index {row.index}")
        if row.tick in seen_ticks:
            raise DuplicateTraceError(f"duplicate trace tick {row.tick}")
        seen_indices.add(row.index)
        seen_ticks.add(row.tick)
        if row.index != position:
            raise TraceOrderError(
                f"trace row at position {position} has index {row.index}; "
                "rows must be in consecutive sample order"
            )
        if position and row.tick != rows[position - 1].tick + 1:
            raise TraceOrderError(
                f"trace ticks must be consecutive; row {position} tick {row.tick} follows "
                f"{rows[position - 1].tick}"
            )


def _int_field(raw: Mapping[str, object], key: str) -> int:
    value = raw[key]
    if type(value) is not int:
        raise IncompleteRunError(f"field {key!r} must be an integer")
    return value


def _str_field(raw: Mapping[str, object], key: str) -> str:
    value = raw[key]
    if not isinstance(value, str):
        raise IncompleteRunError(f"field {key!r} must be a string")
    return value


def _bool_field(raw: Mapping[str, object], key: str) -> bool:
    value = raw[key]
    if type(value) is not bool:
        raise IncompleteRunError(f"field {key!r} must be a boolean")
    return value
