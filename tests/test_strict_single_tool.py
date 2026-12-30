"""Strict single-tool checks on a changing local project."""

import json
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from click.testing import CliRunner

from cartographer.cli.main import main
from cartographer.compatibility.runner import run_checks
from cartographer.config.loader import load_config


CONTRACT = Path("contracts/tile.yaml")
SOURCE = Path("src/tile.py")
DECOY = Path("baton.yaml")
REPORTS = Path(".cartographer/reports")
ACCESS = "data_access: {rationale: Read the tile dimensions}\n"
AUTHORITY = "authority: {}\n"
CONTRACTS = {
    "restore_contract": (ACCESS + AUTHORITY, ["PASS", "PASS"]),
    "vague": ("data_access: {rationale: x}\n" + AUTHORITY, ["WARN", "PASS"]),
    "no_authority": (ACCESS, ["PASS", "FAIL"]),
    "no_access": (AUTHORITY, ["FAIL", "PASS"]),
    "interrupted": ("data_access: [", ["FAIL"]),
}


def source(params, comment="", key="PACT:Tile:cut"):
    return (
        "class Tile:\n"
        f"    def __init__(self, {params}):\n"
        f"        pass  {comment}\n"
        "    def cut(self):\n"
        f'        return "{key}"\n'
    )


BOTH = "event_handler, log_handler"
SOURCES = {
    "restore_source": source(BOTH),
    "no_event": source("log_handler"),
    "no_log": source("event_handler"),
    "event_comment": source("log_handler", "# event_handler"),
    "log_comment": source("event_handler", "# log_handler"),
    "no_key": source(BOTH, key="cut"),
}
# Comment-only handler names are open defects. Exercise those inputs for
# scope, scoring and read-only behavior without recording false passes.
SOURCE_STATUSES = {
    "restore_source": [],
    "no_event": ["FAIL"],
    "no_log": ["WARN"],
    "no_key": ["FAIL"],
}
WEIGHTS = {
    "restore_contract": 12,
    "vague": 10,
    "no_authority": 9,
    "no_access": 7,
    "interrupted": 6,
    "restore_source": 10,
    "no_event": 7,
    "no_log": 7,
    "event_comment": 6,
    "log_comment": 6,
    "no_key": 5,
    "repeat": 10,
    "parallel": 5,
}
ACTIONS = [action for action, weight in WEIGHTS.items() for _ in range(weight)]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    CONTRACT.parent.mkdir()
    SOURCE.parent.mkdir()
    CONTRACT.write_text(ACCESS + AUTHORITY, encoding="utf-8")
    SOURCE.write_text(SOURCES["restore_source"], encoding="utf-8")
    DECOY.write_text("version: '1.0'\n", encoding="utf-8")
    return CliRunner(
        env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    )


def check(runner, fmt):
    args = ["check", "--tool", "pact", "--strict", "--format", fmt]
    return runner.invoke(main, args, catch_exceptions=False)


def read_checks():
    checks = run_checks(load_config(), Path.cwd(), tools=["pact"])
    return Counter((c.tool, Path(c.target).name, c.status) for c in checks)


def statuses_for(rows, path):
    return Counter(status for _, target, status in rows.elements() if target == path.name)


def report_rows(saved, fmt):
    if fmt == "json":
        return Counter(
            (row["tool"], Path(row["target"]).name, row["status"])
            for row in json.loads(saved)["checks"]
        )
    assert re.findall(r"^(\S+) COMPATIBILITY$", saved, re.M) == ["PACT"]
    rows = re.findall(r"^  (.+?) +(PASS|WARN|FAIL|INFO) +", saved, re.M)
    return Counter(("pact", Path(target).name, status) for target, status in rows)


def assert_score(saved, fmt, rows):
    statuses = Counter(status for _, _, status in rows.elements())
    passed, warned, failed = statuses["PASS"], statuses["WARN"], statuses["FAIL"]
    total = passed + warned + failed
    percent = round(100 * passed / total, 1)
    if fmt == "json":
        assert json.loads(saved)["score"] == {
            "pass": passed,
            "warn": warned,
            "fail": failed,
            "total": total,
            "percent": percent,
        }
    else:
        assert f"{percent}% compliant ({passed}/{total} checks passing)" in saved
        assert f"FAIL: {failed}   WARN: {warned}   PASS: {passed}" in saved


@pytest.mark.parametrize("seed", range(10))
def test_strict_single_tool(project, seed):
    rng = random.Random(seed)
    fmt = "text"
    contract = "restore_contract"
    module = "restore_source"
    previous = Counter({("pact", CONTRACT.name, "PASS"): 2})
    with ThreadPoolExecutor(max_workers=2) as pool:
        for step in range(50):
            action = rng.choice(ACTIONS)
            choice = "json" if rng.randrange(4) == 3 else "text"
            if action != "repeat":
                fmt = choice
            if action in CONTRACTS:
                contract = action
                CONTRACT.write_text(CONTRACTS[action][0], encoding="utf-8")
            if action in SOURCES:
                module = action
                SOURCE.write_text(SOURCES[action], encoding="utf-8")

            inputs = {path: path.read_bytes() for path in (CONTRACT, SOURCE, DECOY)}
            concurrent_rows = None
            if action == "parallel":
                # Finish both reads before the CLI changes process-wide state.
                jobs = [pool.submit(read_checks) for _ in range(2)]
                concurrent_rows, other = [job.result() for job in jobs]
                assert concurrent_rows == other

            result = check(project, fmt)
            suffix = "json" if fmt == "json" else "txt"
            saved = (REPORTS / f"report_latest.{suffix}").read_text(encoding="utf-8")
            # Compare the displayed payload. JSON framing is a separate CLI defect.
            assert result.stdout.rstrip().endswith(saved.rstrip())
            rows = report_rows(saved, fmt)
            context = (seed, step, action, fmt)
            assert all(
                tool == "pact" and target in (CONTRACT.name, SOURCE.name)
                for tool, target, _ in rows
            ), context
            assert statuses_for(rows, CONTRACT) == Counter(CONTRACTS[contract][1]), context
            if module in SOURCE_STATUSES:
                expected = Counter(SOURCE_STATUSES[module])
                assert statuses_for(rows, SOURCE) == expected, context
            if concurrent_rows is not None:
                assert rows == concurrent_rows, context
            if action == "repeat":
                assert rows == previous, context
            previous = rows

            assert_score(saved, fmt, rows)
            # Check strict exit independently of missed diagnostics in source comments.
            issues = any(status in ("WARN", "FAIL") for _, _, status in rows)
            assert (result.exit_code != 0) == issues, context
            assert {path: path.read_bytes() for path in inputs} == inputs, context
            latest = project.invoke(main, ["report"], catch_exceptions=False)
            assert latest.exit_code == 0, context
            assert {path: path.read_bytes() for path in inputs} == inputs, context


def test_latest_from_json_to_text(project):
    SOURCE.write_text(SOURCES["no_event"], encoding="utf-8")
    result = check(project, "json")
    assert result.exit_code != 0
    latest = project.invoke(main, ["report"], catch_exceptions=False)
    assert latest.exit_code == 0
    report = json.loads(latest.stdout)
    saved = (REPORTS / "report_latest.json").read_text(encoding="utf-8")
    assert report == json.loads(saved)
    findings = [
        (row["check_id"], row["status"])
        for row in report["checks"]
        if Path(row["target"]).name == SOURCE.name
    ]
    assert findings == [("source_has_event_handler", "FAIL")]

    SOURCE.write_text(SOURCES["no_log"], encoding="utf-8")
    result = check(project, "text")
    assert result.exit_code != 0
    latest = project.invoke(main, ["report"], catch_exceptions=False)
    assert latest.exit_code == 0
    saved = (REPORTS / "report_latest.txt").read_text(encoding="utf-8")
    assert latest.stdout.rstrip() == saved.rstrip()
    assert report_rows(saved, "text") == Counter(
        {("pact", CONTRACT.name, "PASS"): 2, ("pact", SOURCE.name, "WARN"): 1}
    )
