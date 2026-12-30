"""Smoke tests for CLI drafts, reports, and exit codes."""

import json
from functools import partialmethod
from pathlib import Path

import pytest
from click.testing import CliRunner

from cartographer.cli.main import main


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    def invoke(*args):
        return runner.invoke(main, list(args), catch_exceptions=False)

    return invoke


@pytest.mark.parametrize("parent", ["project", "build"])
def test_discover_only_writes_selected_drafts(cli, tmp_path, monkeypatch, parent):
    tmp_path = tmp_path / parent
    tmp_path.mkdir()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cartographer.yaml").write_text("targets: {source: {exclude: []}}\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "item.py").write_text(
        "class Item(Base):\n    def size(self):\n        return 1\n"
    )

    result = cli("discover", "--no-live", "--only", "ledger")

    assert result.exit_code == 0, result.output
    drafts = tmp_path / ".cartographer" / "drafts"
    files = [path.relative_to(drafts) for path in drafts.rglob("*") if path.is_file()]
    assert {path.parts[0] for path in files} == {"ledger"}


def test_check_exits_one_on_failure(cli, tmp_path):
    (tmp_path / "baton.yaml").write_text('version: "1.0"\nglobal: {audit_channel: {}}\n')

    result = cli("check", "--tool", "baton")

    assert "FAIL: 1" in result.output
    assert result.exit_code == 1, result.output


def test_check_strict_rejects_one_warning(cli, tmp_path):
    (tmp_path / "baton.yaml").write_text('version: "2.0"\n')

    result = cli("check", "--tool", "baton", "--strict")

    assert "FAIL: 0" in result.output
    assert "WARN: 1" in result.output
    assert result.exit_code == 1, result.output


@pytest.mark.parametrize("existing", [False, True])
def test_check_saves_latest_report(cli, tmp_path, existing):
    latest = tmp_path / ".cartographer" / "reports" / "report_latest.json"
    if existing:
        (tmp_path / "baton.yaml").write_text('version: "1.0"\nglobal: {audit_channel: {}}\n')
        previous = cli("check", "--tool", "baton", "--format", "json")
        assert previous.exit_code == 1, previous.output
        assert json.loads(latest.read_text())["score"]["fail"] == 1

    (tmp_path / "baton.yaml").write_text('version: "2.0"\n')
    check = cli("check", "--tool", "baton", "--format", "json")
    assert check.exit_code == 0, check.output

    assert latest.is_file()
    assert json.loads(latest.read_text())["score"]["fail"] == 0
    report = cli("report")

    assert report.exit_code == 0, report.output
    assert json.loads(report.output) == json.loads(latest.read_text())
    checks = json.loads(report.output)["checks"]
    assert [c["check_id"] for c in checks if c["status"] == "WARN"] == [
        "audit_channel_port_configured"
    ]


def write_local_control(root, severity):
    controls = root / "compliance" / "controls"
    controls.mkdir(parents=True)
    (root / "cartographer.yaml").write_text("compliance:\n  frameworks: [local]\n")
    (controls / "local.yaml").write_text(
        f"""
framework: local
controls:
  - id: LOCAL-AUDIT
    family: local
    framework_ref: local
    title: audit exists
    severity: {severity}
    detection: {{method: source_grep, any_of: ["audit"], include_glob: "src/*.py"}}
"""
    )
    (root / "src").mkdir()
    return root / "src" / "app.py"


def scan_text(cli, monkeypatch, *args):
    # Keep the text output checks even when the default file encoding is ASCII.
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", partialmethod(Path.write_text, encoding="utf-8"))
        return cli("compliance", "scan", *args)


def test_scan_exits_one_on_failure(cli, tmp_path, monkeypatch):
    source = write_local_control(tmp_path, "must")
    source.write_text("pass\n")

    scan = cli("compliance", "scan", "--format", "json")
    assert scan.exit_code == 1, scan.output
    score = json.loads(scan.output)["score"]
    assert score["fail"] == 1
    assert score["warn"] == 0

    result = scan_text(cli, monkeypatch)

    assert "FAIL: 1" in result.output
    assert result.exit_code == 1, result.output


def test_scan_strict_rejects_one_warning(cli, tmp_path, monkeypatch):
    source = write_local_control(tmp_path, "should")
    source.write_text("pass\n")

    scan = cli("compliance", "scan", "--strict", "--format", "json")
    assert scan.exit_code == 1, scan.output
    score = json.loads(scan.output)["score"]
    assert score["fail"] == 0
    assert score["warn"] == 1

    result = scan_text(cli, monkeypatch, "--strict")

    assert "FAIL: 0" in result.output
    assert "WARN: 1" in result.output
    assert result.exit_code == 1, result.output


def test_verify_identifies_regression_and_exits_one(cli, tmp_path):
    source = write_local_control(tmp_path, "must")
    source.write_text("audit()\n")
    baseline = cli("compliance", "baseline", "--update")
    assert baseline.exit_code == 0, baseline.output
    source.write_text("pass\n")

    result = cli("compliance", "verify")

    assert "LOCAL-AUDIT: PASS -> FAIL" in result.output
    assert result.exit_code == 1, result.output


@pytest.fixture
def drafts(tmp_path):
    path = tmp_path / ".cartographer" / "drafts" / "ledger" / "schemas"
    path.mkdir(parents=True)
    return path


def test_adopt_includes_minimum_confidence(cli, drafts):
    for level in ("high", "medium", "low"):
        (drafts / f"{level}.yaml").write_text(f"_draft: true\n_confidence: {level}\n")

    result = cli("adopt", "--dry-run", "--confidence", "medium")

    assert result.exit_code == 0, result.output
    assert "WOULD ADOPT medium.yaml" in result.output
    assert "WOULD ADOPT high.yaml" in result.output
    assert "WOULD ADOPT low.yaml" not in result.output


def test_adopt_requires_confirmation_for_list_fields(cli, drafts):
    (drafts / "item.yaml").write_text(
        "_draft: true\n_confidence: medium\nfields:\n  - name: code\n    classification: PII\n"
    )
    args = ["adopt", "--dry-run", "--confidence", "low"]

    blocked = cli(*args)
    assert blocked.exit_code == 0, blocked.output
    assert "SKIP item.yaml" in blocked.output
    assert "WOULD ADOPT item.yaml" not in blocked.output

    confirmed = cli(*args, "--confirm-classification")
    assert confirmed.exit_code == 0, confirmed.output
    assert "WOULD ADOPT item.yaml" in confirmed.output

    blocked = cli("adopt", "--confidence", "low")
    assert blocked.exit_code == 0, blocked.output
    assert "SKIP item.yaml" in blocked.output
    assert "ADOPTED item.yaml" not in blocked.output

    confirmed = cli("adopt", "--confidence", "low", "--confirm-classification")
    assert confirmed.exit_code == 0, confirmed.output
    assert "ADOPTED item.yaml" in confirmed.output
