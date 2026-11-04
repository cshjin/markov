import runpy
from pathlib import Path

import pytest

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
