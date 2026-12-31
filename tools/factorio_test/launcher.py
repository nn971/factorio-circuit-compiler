"""Isolated Factorio scenario launcher for acceptance tests."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from tools.factorio_test.archive import (
    EngineEnvironment,
    EnginePrerequisiteError,
    ensure_engine,
    parse_engine_log,
    write_base_mod_profile,
)
from tools.factorio_test.fixture import Fixture, lua_string_module, validate_fixture
from tools.factorio_test.records import RunArtifacts, load_completed_run

_CONTROL_LUA = Path(__file__).parent / "scenario" / "control.lua"
DEFAULT_ARTIFACT_ROOT = Path(".factorio-test/runs")
DEFAULT_TIMEOUT_SECONDS = 180.0


class EngineTimeoutError(RuntimeError):
    """The child process exceeded the Python wall-clock timeout and was terminated."""


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    timed_out: bool
    duration_seconds: float
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class RunOutcome:
    run_id: str
    case: str
    run_dir: Path
    exit_code: int
    duration_seconds: float
    record_path: Path
    trace_path: Path
    log_path: Path
    artifacts: RunArtifacts
    loaded_mods: dict[str, str]
    verified_paths: dict[str, str]
    archive_sha256: str
    engine_version: str
    report_path: Path


def new_run_id(case: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", case).strip("-") or "case"
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
    return f"{slug}-{stamp}-{uuid.uuid4().hex[:10]}"


def artifact_root() -> Path:
    override = os.environ.get("FCC_FACTORIO_ARTIFACTS")
    return Path(override).expanduser() if override else DEFAULT_ARTIFACT_ROOT


def run_command_with_timeout(
    command: list[str],
    *,
    timeout_seconds: float,
    stdout_path: Path | None = None,
    stderr_path: Path | None = None,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> CommandResult:
    """Run an argument list with a wall-clock timeout and process-group termination."""

    stdout_file = stdout_path.open("w", encoding="utf-8") if stdout_path else subprocess.PIPE
    stderr_file = stderr_path.open("w", encoding="utf-8") if stderr_path else subprocess.PIPE
    started = time.monotonic()
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=stdout_file,
        stderr=stderr_file,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        process.wait()
    finally:
        if stdout_path is not None:
            stdout_file.close()  # type: ignore[union-attr]
        if stderr_path is not None:
            stderr_file.close()  # type: ignore[union-attr]
    duration = time.monotonic() - started
    stdout = ""
    stderr = ""
    if stdout_path is None:
        stdout = process.stdout.read() if process.stdout is not None else ""
        if process.stdout is not None:
            process.stdout.close()
    if stderr_path is None:
        stderr = process.stderr.read() if process.stderr is not None else ""
        if process.stderr is not None:
            process.stderr.close()
    return CommandResult(process.returncode, timed_out, duration, stdout, stderr)


def _stage_run(
    fixture: Fixture,
    engine: EngineEnvironment,
    run_dir: Path,
) -> tuple[Path, Path]:
    run_dir.mkdir(parents=True, exist_ok=False)
    scenario_dir = run_dir / "scenarios" / "fcc"
    scenario_dir.mkdir(parents=True)
    mods_dir = run_dir / "mods"
    write_base_mod_profile(mods_dir, engine.official_mods)
    (run_dir / "script-output").mkdir()
    config_path = run_dir / "config.ini"
    config_path.write_text(
        f"[path]\nread-data={engine.data_dir.resolve()}\nwrite-data={run_dir.resolve()}\n",
        encoding="utf-8",
    )
    shutil.copyfile(_CONTROL_LUA, scenario_dir / "control.lua")
    (scenario_dir / "fixture.lua").write_text(lua_string_module(fixture), encoding="utf-8")
    return config_path, mods_dir


def _git_report_info() -> dict[str, object]:
    repo_root = Path(__file__).resolve().parents[2]
    result: dict[str, object] = {}
    commands = {
        "tested_revision": ["git", "rev-parse", "HEAD"],
        "branch": ["git", "rev-parse", "--abbrev-ref", "HEAD"],
    }
    for key, command in commands.items():
        try:
            process = subprocess.run(
                command,
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if process.returncode == 0:
            result[key] = process.stdout.strip()
    for base_ref in ("origin/agent/mall-reference-recipients", "origin/main", "main"):
        try:
            process = subprocess.run(
                ["git", "merge-base", "HEAD", base_ref],
                cwd=repo_root,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if process.returncode == 0 and process.stdout.strip():
            result["base_revision"] = process.stdout.strip()
            result["base_ref"] = base_ref
            break
    return result


def _write_report(run_dir: Path, report: dict[str, object]) -> Path:
    report_path = run_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report_path


def run_fixture(
    fixture: Fixture,
    *,
    engine: EngineEnvironment | None = None,
    run_root: Path | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> RunOutcome:
    """Stage, launch and validate one isolated acceptance run."""

    validate_fixture(fixture)
    resolved_engine = engine if engine is not None else ensure_engine()
    if fixture.engine_version != resolved_engine.version:
        raise EnginePrerequisiteError(
            f"fixture engine version {fixture.engine_version!r} does not match "
            f"extracted engine {resolved_engine.version!r}"
        )
    root = run_root if run_root is not None else artifact_root()
    root.mkdir(parents=True, exist_ok=True)
    run_dir = (root / fixture.run_id).resolve()
    if run_dir.exists():
        raise FileExistsError(f"run directory already exists: {run_dir}")
    config_path, mods_dir = _stage_run(fixture, resolved_engine, run_dir)
    log_path = run_dir / "factorio-current.log"
    command = [
        str(resolved_engine.binary),
        "--config",
        str(config_path),
        "--mod-directory",
        str(mods_dir),
        "--test-scenario",
        "fcc",
        "--test-arg",
        fixture.run_id,
    ]
    launched_at = time.time()
    result = run_command_with_timeout(
        command,
        timeout_seconds=timeout_seconds,
        stdout_path=run_dir / "process.stdout.log",
        stderr_path=run_dir / "process.stderr.log",
        cwd=run_dir,
    )
    report: dict[str, object] = {
        "case": fixture.case,
        "run_id": fixture.run_id,
        "engine_version": resolved_engine.version,
        "archive_sha256": resolved_engine.archive_sha256,
        "archive_path": str(resolved_engine.archive_path),
        "binary": str(resolved_engine.binary),
        "command": command,
        "exit_code": result.returncode,
        "timed_out": result.timed_out,
        "duration_seconds": result.duration_seconds,
        "run_dir": str(run_dir),
        "log": str(log_path),
        "fixture": str(run_dir / "scenarios" / "fcc" / "fixture.lua"),
        "blueprint_sha256": hashlib.sha256(fixture.blueprint.encode("utf-8")).hexdigest(),
        "record_rows": fixture.record_rows,
        "driven_ports": list(fixture.driven_ports),
        **_git_report_info(),
    }
    if result.timed_out:
        report["diagnostics"] = [f"Python wall-clock timeout {timeout_seconds}s exceeded"]
        _write_report(run_dir, report)
        raise EngineTimeoutError(
            f"Factorio run {fixture.run_id!r} exceeded {timeout_seconds}s and was terminated; "
            f"artifacts: {run_dir}"
        )
    if not log_path.exists():
        report["diagnostics"] = ["engine log is missing"]
        _write_report(run_dir, report)
        raise EnginePrerequisiteError(f"engine log is missing after launch: {log_path}")
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    loaded_mods, verified_paths = parse_engine_log(
        log_text,
        data_dir=resolved_engine.data_dir,
        run_dir=run_dir,
        config_path=config_path,
    )
    report["loaded_mods"] = loaded_mods
    report["verified_paths"] = verified_paths
    script_output = run_dir / "script-output"
    try:
        artifacts = load_completed_run(
            script_output,
            exit_code=result.returncode,
            run_id=fixture.run_id,
            expected_case=fixture.case,
            expected_engine_version=resolved_engine.version,
            expected_rows=None if fixture.early_finish else fixture.record_rows,
            minimum_mtime=launched_at - 1.0,
        )
    except Exception as exc:
        report["diagnostics"] = [f"{type(exc).__name__}: {exc}"]
        _write_report(run_dir, report)
        raise
    report["trace_file"] = str(artifacts.trace_path)
    report["record_file"] = str(artifacts.record_path)
    report["rows"] = len(artifacts.trace.rows)
    report["record_status"] = artifacts.record.status
    report["seed"] = artifacts.record.raw.get("seed")
    report_path = _write_report(run_dir, report)
    return RunOutcome(
        run_id=fixture.run_id,
        case=fixture.case,
        run_dir=run_dir,
        exit_code=result.returncode,
        duration_seconds=result.duration_seconds,
        record_path=artifacts.record_path,
        trace_path=artifacts.trace_path,
        log_path=log_path,
        artifacts=artifacts,
        loaded_mods=loaded_mods,
        verified_paths=verified_paths,
        archive_sha256=resolved_engine.archive_sha256,
        engine_version=resolved_engine.version,
        report_path=report_path,
    )
