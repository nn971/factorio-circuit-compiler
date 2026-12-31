"""Compare two full acceptance-artifact invocations for repeatability.

Run the acceptance suite with two independent artifact roots, then invoke:

    uv run python -m tools.factorio_test.repeatability ROOT_A ROOT_B --output summary.json

The command compares normalized traces (relative sample index, inputs, outputs, probes, applied
values) per case and compares failed-run status/diagnostics multisets. Run IDs, absolute ticks and
wall-clock metadata are excluded. It exits nonzero on any difference.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from tools.factorio_test.compare import normalized_trace
from tools.factorio_test.records import load_artifacts


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _collect_invocation(root: Path) -> dict[str, dict[str, list[str]]]:
    if not root.is_dir():
        raise FileNotFoundError(f"artifact invocation root is missing: {root}")
    passed: dict[str, list[str]] = defaultdict(list)
    failed: dict[str, list[str]] = defaultdict(list)
    run_dirs = sorted(path for path in root.iterdir() if path.is_dir())
    for run_dir in run_dirs:
        script_output = run_dir / "script-output"
        records = sorted(script_output.glob("*.record.json")) if script_output.is_dir() else []
        if len(records) != 1:
            raise ValueError(
                f"run directory {run_dir} must contain exactly one final record, "
                f"found {len(records)}"
            )
        raw = cast(Mapping[str, object], json.loads(records[0].read_text(encoding="utf-8")))
        run_id = str(raw["run_id"])
        case = str(raw["case"])
        if raw.get("status") == "passed":
            artifacts = load_artifacts(
                script_output,
                run_id=run_id,
                expected_case=case,
                expected_engine_version=str(raw["engine_version"]),
                expected_rows=int(cast(int, raw["expected_rows"])),
            )
            passed[case].append(_canonical(normalized_trace(artifacts.trace)))
        else:
            failed[case].append(
                _canonical(
                    {
                        "status": raw.get("status"),
                        "diagnostics": raw.get("diagnostics", []),
                        "complete": raw.get("complete"),
                    }
                )
            )
    return {
        "passed": {case: sorted(values) for case, values in passed.items()},
        "failed": {case: sorted(values) for case, values in failed.items()},
    }


def compare_artifact_roots(before: Path, after: Path) -> dict[str, object]:
    """Compare two full-suite artifact roots and return a JSON-serializable summary."""

    before_runs = _collect_invocation(before)
    after_runs = _collect_invocation(after)
    before_cases = set(before_runs["passed"]) | set(before_runs["failed"])
    after_cases = set(after_runs["passed"]) | set(after_runs["failed"])
    mismatches: list[dict[str, object]] = []
    for case in sorted(before_cases | after_cases):
        before_passed = before_runs["passed"].get(case, [])
        after_passed = after_runs["passed"].get(case, [])
        if len(before_passed) != len(after_passed):
            mismatches.append(
                {
                    "case": case,
                    "reason": "passed run count differs",
                    "before": len(before_passed),
                    "after": len(after_passed),
                }
            )
        elif before_passed != after_passed:
            mismatches.append({"case": case, "reason": "normalized trace differs"})
        before_failed = before_runs["failed"].get(case, [])
        after_failed = after_runs["failed"].get(case, [])
        if before_failed != after_failed:
            mismatches.append(
                {
                    "case": case,
                    "reason": "failed-run evidence differs",
                    "before": len(before_failed),
                    "after": len(after_failed),
                }
            )
    before_passed_count = sum(len(values) for values in before_runs["passed"].values())
    after_passed_count = sum(len(values) for values in after_runs["passed"].values())
    before_failed_count = sum(len(values) for values in before_runs["failed"].values())
    after_failed_count = sum(len(values) for values in after_runs["failed"].values())
    if (
        before_passed_count + before_failed_count == 0
        or after_passed_count + after_failed_count == 0
    ):
        mismatches.append({"case": "<all>", "reason": "one invocation contains no runs"})
    return {
        "before": str(before),
        "after": str(after),
        "cases": sorted(before_cases | after_cases),
        "runs": {
            "before": {
                "passed": before_passed_count,
                "failed": before_failed_count,
            },
            "after": {
                "passed": after_passed_count,
                "failed": after_failed_count,
            },
        },
        "mismatches": mismatches,
        "repeatable": not mismatches,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare two Factorio acceptance invocations for repeatability."
    )
    parser.add_argument("before", type=Path, help="first invocation artifact root")
    parser.add_argument("after", type=Path, help="second invocation artifact root")
    parser.add_argument("--output", type=Path, help="optional JSON summary path")
    args = parser.parse_args(argv)
    summary = compare_artifact_roots(args.before, args.after)
    text = json.dumps(summary, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if summary["repeatable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
