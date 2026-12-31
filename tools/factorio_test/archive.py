"""Locate, safely extract, and validate the Factorio 2.1.28 headless engine."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

REQUIRED_VERSION = "2.1.28"
DEFAULT_ARCHIVE = Path("~/factorio/factorio-headless_linux_2.1.28.tar.xz").expanduser()
REQUIRED_TEST_FLAGS = (
    "--test-scenario",
    "--test-arg",
    "--test-ticks",
    "--config",
    "--mod-directory",
)
_VERSION_PATTERN = re.compile(
    r"^Version: (2\.1\.28) \(build \d+, linux64, headless\)$", re.MULTILINE
)
_LOADING_MOD_PATTERN = re.compile(r"Loading mod (\S+) (\S+)")


class EnginePrerequisiteError(RuntimeError):
    """The local archive or extracted engine does not satisfy the acceptance contract."""


@dataclass(frozen=True, slots=True)
class EngineEnvironment:
    archive_path: Path
    archive_sha256: str
    cache_dir: Path
    binary: Path
    data_dir: Path
    version: str
    version_output: str
    help_text: str
    official_mods: tuple[tuple[str, str, bool], ...]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cache_root() -> Path:
    override = os.environ.get("FCC_FACTORIO_CACHE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "factorio-circuit-compiler" / "factorio-headless"


def _validate_archive_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = archive.getmembers()
    if not members:
        raise EnginePrerequisiteError("engine archive contains no members")
    for member in members:
        name = member.name
        posix = PurePosixPath(name)
        if posix.is_absolute() or ".." in posix.parts:
            raise EnginePrerequisiteError(f"unsafe archive member path: {name!r}")
        if member.issym() or member.islnk() or member.isdev() or member.isfifo():
            raise EnginePrerequisiteError(f"unsupported archive member type: {name!r}")
    return members


def _write_marker(cache_dir: Path, archive_sha256: str, version: str) -> None:
    marker = cache_dir / ".fcc-extracted.json"
    marker.write_text(
        json.dumps(
            {
                "schema": 1,
                "archive_sha256": archive_sha256,
                "factorio_version": version,
                "complete": True,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _read_marker(cache_dir: Path) -> dict[str, object] | None:
    marker = cache_dir / ".fcc-extracted.json"
    if not marker.exists():
        return None
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _inspect_binary(binary: Path) -> tuple[str, str, str]:
    if not binary.is_file():
        raise EnginePrerequisiteError(f"engine binary is missing: {binary}")
    try:
        version_process = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise EnginePrerequisiteError("engine --version timed out") from exc
    if version_process.returncode != 0:
        raise EnginePrerequisiteError(
            f"engine --version exited {version_process.returncode}: {version_process.stderr}"
        )
    version_output = version_process.stdout + version_process.stderr
    match = _VERSION_PATTERN.search(version_output)
    if match is None:
        raise EnginePrerequisiteError(
            f"engine version is not exactly {REQUIRED_VERSION}: {version_output!r}"
        )
    version = match.group(1)
    try:
        help_process = subprocess.run(
            [str(binary), "--help"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise EnginePrerequisiteError("engine --help timed out") from exc
    help_text = help_process.stdout + help_process.stderr
    if help_process.returncode != 0:
        raise EnginePrerequisiteError(f"engine --help exited {help_process.returncode}")
    missing = [flag for flag in REQUIRED_TEST_FLAGS if flag not in help_text]
    if missing:
        raise EnginePrerequisiteError(f"engine --help is missing test flags: {missing}")
    return version, version_output.strip(), help_text


def _discover_official_mods(data_dir: Path) -> tuple[tuple[str, str, bool], ...]:
    mods: list[tuple[str, str, bool]] = []
    base_seen = False
    for entry in sorted(data_dir.iterdir(), key=lambda item: item.name):
        info_path = entry / "info.json"
        if not entry.is_dir() or not info_path.is_file():
            continue
        if entry.name == "core":
            continue
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EnginePrerequisiteError(f"cannot read mod info: {info_path}") from exc
        name = str(info.get("name", entry.name))
        version = str(info.get("version", "0.0.0"))
        if name == "base":
            base_seen = True
            mods.append((name, version, True))
        else:
            mods.append((name, version, False))
    if not base_seen:
        raise EnginePrerequisiteError(f"base mod is missing from {data_dir}")
    return tuple(mods)


def ensure_engine(
    archive_path: Path | str | None = None,
    *,
    cache_root_override: Path | None = None,
) -> EngineEnvironment:
    """Extract the local archive into a digest-keyed cache and validate the binary."""

    archive = Path(archive_path).expanduser() if archive_path is not None else DEFAULT_ARCHIVE
    if not archive.is_file():
        raise EnginePrerequisiteError(
            f"Factorio archive not found: {archive}. Expected exactly "
            f"{DEFAULT_ARCHIVE} and no download replacement is attempted."
        )
    archive_sha256 = sha256_file(archive)
    root = cache_root_override if cache_root_override is not None else cache_root()
    root.mkdir(parents=True, exist_ok=True)
    cache_dir = root / f"factorio-{REQUIRED_VERSION}-{archive_sha256}"
    binary = cache_dir / "factorio" / "bin" / "x64" / "factorio"
    data_dir = cache_dir / "factorio" / "data"
    marker = _read_marker(cache_dir) if cache_dir.exists() else None
    if not (
        cache_dir.exists()
        and marker is not None
        and marker.get("complete") is True
        and marker.get("archive_sha256") == archive_sha256
        and marker.get("factorio_version") == REQUIRED_VERSION
        and binary.is_file()
        and data_dir.is_dir()
    ):
        if cache_dir.exists():
            resolved = cache_dir.resolve()
            if resolved.parent != root.resolve() or resolved.name != cache_dir.name:
                raise EnginePrerequisiteError(
                    f"refusing to replace unexpected cache path {cache_dir}"
                )
            shutil.rmtree(cache_dir)
        temp_dir = Path(tempfile.mkdtemp(prefix=f".extract-{archive_sha256[:12]}-", dir=root))
        try:
            with tarfile.open(archive, mode="r:xz") as tar:
                _validate_archive_members(tar)
                tar.extractall(temp_dir, filter="data")
            extracted_binary = temp_dir / "factorio" / "bin" / "x64" / "factorio"
            extracted_data = temp_dir / "factorio" / "data"
            if not extracted_binary.is_file() or not extracted_data.is_dir():
                raise EnginePrerequisiteError(
                    "extracted archive does not contain factorio/bin/x64/factorio and data/"
                )
            version, _, _ = _inspect_binary(extracted_binary)
            _write_marker(temp_dir, archive_sha256, version)
            try:
                os.rename(temp_dir, cache_dir)
            except OSError:
                if not cache_dir.exists():
                    raise
                shutil.rmtree(temp_dir)
        except BaseException:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            raise
    if not binary.is_file() or not data_dir.is_dir():
        raise EnginePrerequisiteError(f"incomplete engine cache: {cache_dir}")
    version, version_output, help_text = _inspect_binary(binary)
    official_mods = _discover_official_mods(data_dir)
    return EngineEnvironment(
        archive_path=archive,
        archive_sha256=archive_sha256,
        cache_dir=cache_dir,
        binary=binary,
        data_dir=data_dir,
        version=version,
        version_output=version_output,
        help_text=help_text,
        official_mods=official_mods,
    )


def write_base_mod_profile(
    mods_dir: Path, official_mods: tuple[tuple[str, str, bool], ...]
) -> None:
    mods_dir.mkdir(parents=True, exist_ok=True)
    entries = [{"name": name, "enabled": enabled} for name, _version, enabled in official_mods]
    (mods_dir / "mod-list.json").write_text(
        json.dumps({"mods": entries}, indent=2) + "\n",
        encoding="utf-8",
    )


def parse_engine_log(
    log_text: str,
    *,
    data_dir: Path,
    run_dir: Path,
    config_path: Path,
) -> tuple[dict[str, str], dict[str, str]]:
    """Verify actual paths, engine version and the base-only mod profile from the log."""

    read_match = re.search(r"Read data path: (.+)", log_text)
    write_match = re.search(r"Write data path: (.+?)(?: \[[^\]]*\])?\s*$", log_text, re.MULTILINE)
    config_match = re.search(r"Config path: (.+)", log_text)
    if read_match is None or write_match is None or config_match is None:
        raise EnginePrerequisiteError("engine log does not report config/read/write paths")
    if Path(read_match.group(1).strip()).resolve() != data_dir.resolve():
        raise EnginePrerequisiteError(
            f"engine read data path {read_match.group(1)!r} != {data_dir}"
        )
    if Path(write_match.group(1).strip()).resolve() != run_dir.resolve():
        raise EnginePrerequisiteError(
            f"engine write data path {write_match.group(1)!r} != {run_dir}"
        )
    if Path(config_match.group(1).strip()).resolve() != config_path.resolve():
        raise EnginePrerequisiteError(
            f"engine config path {config_match.group(1)!r} != {config_path}"
        )
    if f"Factorio {REQUIRED_VERSION} (" not in log_text:
        raise EnginePrerequisiteError(f"engine log does not report Factorio {REQUIRED_VERSION}")
    loaded: dict[str, str] = {}
    for match in _LOADING_MOD_PATTERN.finditer(log_text):
        loaded[match.group(1)] = match.group(2)
    unexpected = sorted(set(loaded) - {"core", "base"})
    if unexpected:
        raise EnginePrerequisiteError(f"unexpected mods loaded: {unexpected}")
    if loaded.get("base") != REQUIRED_VERSION:
        raise EnginePrerequisiteError(
            f"base mod version {loaded.get('base')!r} is not {REQUIRED_VERSION}"
        )
    paths = {
        "read_data": str(data_dir.resolve()),
        "write_data": str(run_dir.resolve()),
        "config": str(config_path.resolve()),
    }
    return loaded, paths
