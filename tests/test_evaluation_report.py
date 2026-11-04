import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from markov.config import Settings

evaluation = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "evaluate_collaboration.py")
)
summarize = evaluation["summarize_junit"]


@pytest.mark.parametrize(
    ("xml", "returncode", "status"),
    [
        (
            '<testsuites><testsuite><testcase name="contract"/></testsuite></testsuites>',
            0,
            "passed",
        ),
        (
            '<testsuites><testsuite><testcase name="contract"><failure/></testcase></testsuite></testsuites>',
            0,
            "failed",
        ),
        (
            '<testsuites><testsuite><testcase name="contract"><skipped/></testcase></testsuite></testsuites>',
            0,
            "incomplete",
        ),
        ("<testsuites><testsuite/></testsuites>", 0, "error"),
        ('<testsuites><testsuite><testcase name="contract"/></testsuite></testsuites>', 2, "error"),
        (
            '<testsuites><testsuite><testcase name="collection"><error/></testcase></testsuite></testsuites>',
            2,
            "error",
        ),
        ("not xml", 0, "error"),
    ],
)
def test_evaluation_never_turns_missing_or_failed_contracts_into_a_pass(
    tmp_path, xml, returncode, status
):
    path = tmp_path / "junit.xml"
    path.write_text(xml, encoding="utf-8")
    result = summarize(path, returncode)
    assert result["status"] == status
    if status in {"incomplete", "error"}:
        assert result["reason"]


def test_evaluation_rejects_a_missing_report_and_preserves_prior_evidence(tmp_path):
    assert summarize(tmp_path / "missing.xml", 0)["status"] == "error"
    report = tmp_path / "report.json"
    report.write_text("prior evidence", encoding="utf-8")
    with pytest.raises(ValueError, match="empty output directory"):
        evaluation["evaluate"](tmp_path, ["C-01"], 10)
    assert report.read_text(encoding="utf-8") == "prior evidence"


def test_disabled_dotenv_is_not_read_during_asgi_import(tmp_path):
    (tmp_path / ".env").write_text(
        "MARKOV_PORT=not-an-int\nMARKOV_MODEL_PROVIDER=mock\n"
        "MARKOV_DATABASE_URL=sqlite:///unselected-data/production.db\n",
        encoding="utf-8",
    )
    environment = {key: value for key, value in os.environ.items() if not key.startswith("MARKOV_")}
    environment["PYTHON_DOTENV_DISABLED"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from markov.main import app; assert app.state.settings.port == 8000; assert app.state.settings.model_provider == 'openai'; print('isolated import')",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "isolated import" in result.stdout
    assert not (tmp_path / "unselected-data").exists()


def test_dotenv_opt_out_preserves_normal_and_explicit_environment_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MARKOV_PORT", raising=False)
    (tmp_path / ".env").write_text("MARKOV_PORT=8123\n", encoding="utf-8")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "true")
    assert Settings().port == 8000
    monkeypatch.setenv("MARKOV_PORT", "8124")
    assert Settings().port == 8124
    assert Settings(port=8125).port == 8125
    monkeypatch.delenv("MARKOV_PORT")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "0")
    assert Settings().port == 8123


@pytest.mark.parametrize(
    ("test_source", "expected_status"),
    [
        ("def test_contract():\n    assert False\n", "failed"),
        ("raise RuntimeError('collection failure')\n", "error"),
        ("import pytest\ndef test_contract():\n    pytest.skip('not measured')\n", "incomplete"),
    ],
)
def test_evaluation_preserves_failure_severity_in_the_saved_report(
    tmp_path, monkeypatch, test_source, expected_status
):
    case = tmp_path / "test_contract_status.py"
    case.write_text(test_source, encoding="utf-8")
    monkeypatch.setitem(
        evaluation["SCENARIOS"],
        "fixture",
        {"name": "Report failure fixture", "requirements": [], "selectors": [str(case)]},
    )
    output = tmp_path / "report"
    report = evaluation["evaluate"](output, ["fixture"], 30)
    assert report["scenarios"][0]["status"] == expected_status
    assert report["status"] == expected_status
    assert (
        json.loads((output / "report.json").read_text(encoding="utf-8"))["status"]
        == expected_status
    )
