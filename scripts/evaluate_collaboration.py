"""Run the maintained collaboration contracts and retain a fail-closed report.

Usage: uv run python scripts/evaluate_collaboration.py
The model is deterministic; Git capture, HTTP/MCP and recipe subprocesses are real.
"""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = {
    "C-01": {
        "name": "Unpushed exploration through reviewed evidence and a new checkpoint",
        "requirements": ["H-03-A", "H-02-F"],
        "selectors": ["tests/test_collaboration_scenario.py"],
    },
    "C-02": {
        "name": "Frozen acceptance, human review and continuing context",
        "requirements": ["H-01-A", "H-01-B", "H-01-C", "H-01-D", "H-01-E"],
        "selectors": [
            "tests/test_acceptance.py",
            "tests/test_context_and_followup.py",
            "tests/test_fleet.py::test_fleet_delegations_freeze_criteria_and_pool_review_feedback",
        ],
    },
    "C-03": {
        "name": "Current readiness, authorization and uncertain execution",
        "requirements": ["H-02-A", "H-02-B", "H-02-C", "H-02-D"],
        "selectors": [
            "tests/test_task_readiness.py",
            "tests/test_execution.py::test_atomic_claim_fencing_and_idempotent_result",
            "tests/test_execution.py::test_cancellation_is_not_reported_until_runner_confirms",
        ],
    },
    "C-04": {
        "name": "Actual connector transports and honest nullable evidence",
        "requirements": ["H-01-C", "H-02-E", "H-02-F"],
        "selectors": ["tests/test_connectors.py", "tests/test_evidence_validation.py"],
    },
}


def summarize_junit(path: Path, returncode: int) -> dict[str, Any]:
    """Count actual cases, including collection errors; skips never mean acceptance."""
    result: dict[str, Any] = {
        "status": "error",
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "errors": 0,
        "tests": 0,
    }
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {**result, "reason": "JUnit report is missing or unreadable."}
    cases = list(root.iter("testcase"))
    result["tests"] = len(cases)
    result["errors"] = len(list(root.iter("error")))
    for case in cases:
        if case.find("failure") is not None:
            result["failed"] += 1
        elif case.find("error") is not None:
            continue
        elif case.find("skipped") is not None:
            result["skipped"] += 1
        else:
            result["passed"] += 1
    if not cases:
        result["reason"] = "No test cases were executed."
    elif returncode != 0 or result["failed"] or result["errors"]:
        result["status"] = "failed" if returncode in {0, 1} else "error"
        result["reason"] = "Pytest failed, could not collect, or exited abnormally."
    elif result["skipped"]:
        result["status"] = "incomplete"
        result["reason"] = "Skipped contracts require a separate verification."
    else:
        result["status"] = "passed"
    return result


def revision() -> dict[str, Any]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return {"commit": commit, "dirty": bool(status.strip())}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def evaluate(output: Path, scenario_ids: list[str], timeout: int) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=True)
    # Reusing an output directory could otherwise mistake stale JUnit for a new run.
    if any(output.iterdir()):
        raise ValueError("Choose an empty output directory; prior evaluation evidence is retained.")
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("MARKOV_") and key not in {"PYTEST_ADDOPTS", "PYTEST_PLUGINS"}
    }
    environment["PYTHON_DOTENV_DISABLED"] = "1"
    report: dict[str, Any] = {
        "schema_version": "1.0",
        "started_at": datetime.now(UTC).isoformat(),
        "revision": revision(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.system(),
            "database": "temporary SQLite",
        },
        "evidence_mode": "deterministic_contract",
        "real_model_calls": 0,
        "human_collaboration_metrics": None,
        "interpretation": "Contract assertions with fictional users and a deterministic model. Test durations are not product latency; human productivity and competitor performance are not measured.",
        "scenarios": [],
    }
    started = time.monotonic()
    temp_base = Path("/tmp/opencode") if Path("/tmp/opencode").is_dir() else None
    for scenario_id in scenario_ids:
        scenario = SCENARIOS[scenario_id]
        xml_path = output / f"{scenario_id}.xml"
        log_path = output / f"{scenario_id}.log"
        elapsed = time.monotonic()
        error = None
        with tempfile.TemporaryDirectory(prefix="markov-evaluation-", dir=temp_base) as temporary:
            command = [
                sys.executable,
                "-m",
                "pytest",
                *scenario["selectors"],
                "-q",
                f"--junitxml={xml_path}",
                f"--basetemp={Path(temporary) / 'pytest'}",
            ]
            with log_path.open("w", encoding="utf-8") as log:
                try:
                    completed = subprocess.run(
                        command,
                        cwd=ROOT,
                        env=environment,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        timeout=timeout,
                        check=False,
                    )
                    returncode = completed.returncode
                except subprocess.TimeoutExpired:
                    returncode, error = 124, "Scenario exceeded the evaluation timeout."
                except OSError as exception:
                    returncode, error = 127, f"Could not start pytest: {exception}"
        summary = summarize_junit(xml_path, returncode)
        if error:
            summary.update(status="error", reason=error)
        result = {
            "id": scenario_id,
            **scenario,
            **summary,
            "command": command,
            "returncode": returncode,
            "duration_seconds": round(time.monotonic() - elapsed, 3),
            "junit": xml_path.name,
            "log": log_path.name,
        }
        report["scenarios"].append(result)
        print(
            f"{scenario_id}: {result['status']} ({result['passed']} passed, {result['failed']} failed, {result['skipped']} skipped, {result['errors']} errors)",
            flush=True,
        )
    statuses = {scenario["status"] for scenario in report["scenarios"]}
    if not statuses or "error" in statuses:
        report["status"] = "error"
    elif "failed" in statuses:
        report["status"] = "failed"
    elif "incomplete" in statuses:
        report["status"] = "incomplete"
    else:
        report["status"] = "passed"
    report["duration_seconds"] = round(time.monotonic() - started, 3)
    report["finished_at"] = datetime.now(UTC).isoformat()
    (output / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Empty directory for JSON, JUnit and logs.")
    parser.add_argument(
        "--scenario",
        choices=list(SCENARIOS),
        action="append",
        help="Select a scenario; repeat to select several. Default: all.",
    )
    parser.add_argument(
        "--timeout", type=int, default=300, help="Maximum seconds per scenario (default: 300)."
    )
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    output = (
        args.output
        or ROOT / ".markov" / "evaluations" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    ).resolve()
    try:
        report = evaluate(output, list(dict.fromkeys(args.scenario or SCENARIOS)), args.timeout)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(f"Report: {output / 'report.json'}")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
