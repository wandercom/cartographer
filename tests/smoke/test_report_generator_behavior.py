from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest

from cartographer.models import CheckResult, Severity
from cartographer.report.generator import (
    build_report,
    format_json,
    format_text,
    save_report,
)


def _check(check_id, status, severity, message, target):
    return CheckResult(
        check_id=check_id,
        target=target,
        severity=severity,
        status=status,
        message=message,
        tool="local",
    )


@pytest.fixture
def checks():
    return [
        _check("labels", "WARN", Severity.WARN, "Missing label", "first.yaml"),
        _check("labels", "WARN", Severity.WARN, "Missing label", "second.yaml"),
        _check("file_shape", "WARN", Severity.WARN, "Old layout", "draft.yaml"),
        _check("syntax", "PASS", Severity.FAIL, "Valid syntax", "rules.yaml"),
        _check(
            "file_shape",
            "FAIL",
            Severity.FAIL,
            "Invalid layout",
            "projects/archive/very/long/directory/with/nested/settings.yaml",
        ),
        _check("notes", "INFO", Severity.INFO, "Optional notes", "notes.txt"),
    ]


def test_score_excludes_info(checks):
    report = build_report(checks)

    assert (report.score_pass, report.score_warn, report.score_fail) == (1, 3, 1)
    assert report.total == 5
    assert report.score_pct == 20


def test_generated_timestamp_is_utc(checks):
    generated = datetime.fromisoformat(build_report(checks).generated)

    assert generated.utcoffset() == timedelta(0)


def test_recommendations_prioritize_failures_once_per_id(checks):
    recommendations = build_report(checks).recommendations

    assert len(recommendations) == 2
    failure, warning = recommendations
    assert "file_shape" in failure and "Invalid layout" in failure
    assert "labels" in warning and "Missing label" in warning


def test_text_keeps_target_suffix_and_counts(checks):
    text = format_text(build_report(checks))

    row = next(line for line in text.splitlines() if "Invalid layout" in line)
    target = row.split()[0]
    assert target.startswith("...")
    assert target.endswith("nested/settings.yaml")
    assert "FAIL: 1 WARN: 3 PASS: 1" in " ".join(text.split())


def test_json_preserves_all_checks_and_severities(checks):
    data = json.loads(format_json(build_report(checks)))

    assert data["checks"] == [check.model_dump(mode="json") for check in checks]


def test_save_returns_timestamped_json_and_updates_latest(tmp_path, checks):
    output = tmp_path / "reports"
    path = save_report(build_report(checks), output, fmt="json")

    assert path.parent == output
    assert re.fullmatch(r"report_\d{8}T\d{6}\.json", path.name)
    saved = json.loads(path.read_text())
    assert saved["checks"] == [check.model_dump(mode="json") for check in checks]
    assert json.loads((output / "report_latest.json").read_text()) == saved


def test_latest_write_error_propagates(tmp_path, checks):
    latest = tmp_path / "report_latest.json"
    latest.mkdir()

    with pytest.raises(OSError) as error:
        save_report(build_report(checks), tmp_path, fmt="json")

    assert error.value.filename == str(latest)
