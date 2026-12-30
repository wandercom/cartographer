from __future__ import annotations

import json
import random

import pytest
from click.testing import CliRunner

from cartographer.cli.main import main
from cartographer.compliance.verify import write_baseline
from cartographer.config.loader import load_config


_WEIGHTS = {
    "update": 15,
    "update_twice": 6,
    "show": 6,
    "verify": 13,
    "audit": 12,
    "review": 10,
    "audit_rule": 8,
    "scope": 7,
    "archive": 11,
    "delete": 4,
    "truncate": 4,
    "rebuild": 4,
}


def _write_project(root, flags):
    tags = ["active"] if "scope" in flags else []
    config = {"compliance": {"frameworks": ["local"], "project_tags": tags}}
    (root / "cartographer.yaml").write_text(json.dumps(config))
    calls = [f"{name}()" for name in ("audit", "review", "archive") if name in flags]
    (root / "src" / "app.py").write_text("\n".join(calls) + "\n")

    controls = []
    for name in ("audit", "review", "archive"):
        if name == "audit" and "audit_rule" not in flags:
            continue
        controls.append(
            {
                "id": name.upper(),
                "family": "local",
                "framework_ref": "local",
                "title": name,
                "severity": "should" if name == "review" else "must",
                "applicability": {"tags": ["active"]} if name == "archive" else {},
                "detection": {"method": "source_grep", "any_of": [name], "include_glob": "src/*.py"},
            }
        )
    path = root / "compliance" / "controls" / "local.yaml"
    path.write_text(json.dumps({"framework": "local", "controls": controls}))


def _posture(flags):
    checks = {"REVIEW": "PASS" if "review" in flags else "WARN", "ARCHIVE": "INFO"}
    if "audit_rule" in flags:
        checks["AUDIT"] = "PASS" if "audit" in flags else "FAIL"
    if "scope" in flags:
        checks["ARCHIVE"] = "PASS" if "archive" in flags else "FAIL"
    counted = [status for status in checks.values() if status != "INFO"]
    return checks, round(counted.count("PASS") / len(counted) * 100, 1)


def _check_snapshot(path, checks, score):
    saved = path.read_bytes()
    data = json.loads(saved)
    assert data["checks"] == checks
    assert data["score_pct"] == score
    return saved


def _check_diff(result, pinned, current):
    before, old_score = pinned
    after, score = current
    expected = [
        f"{key}: PASS -> {after.get(key, 'ABSENT')}"
        for key, status in before.items()
        if status == "PASS" and after.get(key) != "PASS"
    ]
    if score < old_score:
        expected.append(f"score_pct: {old_score} -> {score}")
    assert result.exit_code == int(bool(expected)), (result.output, expected)
    if expected:
        assert sorted(line.strip() for line in result.output.splitlines()[1:]) == sorted(expected)


@pytest.fixture
def baseline_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "compliance" / "controls").mkdir(parents=True)
    flags = {"audit", "review", "audit_rule"}
    _write_project(tmp_path, flags)
    path = tmp_path / ".cartographer" / "compliance" / "baseline.json"
    assert write_baseline(load_config(), tmp_path) == path
    return path, flags


@pytest.mark.parametrize("remove_audit", [False, True])
def test_missing_checks_fails_at_unchanged_score(tmp_path, baseline_project, remove_audit):
    path, flags = baseline_project
    runner = CliRunner()
    pinned = _posture(flags)
    original = _check_snapshot(path, *pinned)
    if remove_audit:
        flags.remove("audit_rule")
        _write_project(tmp_path, flags)
    current = _posture(flags)
    assert current[1] == pinned[1] == 100.0

    result = runner.invoke(main, ["compliance", "verify"])
    _check_diff(result, pinned, current)
    assert path.read_bytes() == original

    data = json.loads(original)
    del data["checks"]
    saved = json.dumps(data).encode()
    path.write_bytes(saved)
    result = runner.invoke(main, ["compliance", "verify"])

    assert result.exit_code == 1, result.output
    assert "checks" in result.output
    assert path.read_bytes() == saved


def test_score_drop_still_fails_without_saved_checks(tmp_path, baseline_project):
    path, flags = baseline_project
    data = json.loads(path.read_text())
    assert data["score_pct"] == 100.0
    del data["checks"]
    saved = json.dumps(data).encode()
    path.write_bytes(saved)
    flags.remove("review")
    _write_project(tmp_path, flags)

    result = CliRunner().invoke(main, ["compliance", "verify"])

    assert result.exit_code != 0, result.output
    assert "score_pct: 100.0 -> 50.0" in result.output
    assert path.read_bytes() == saved


def test_sequence_failure_identifies_action(tmp_path, baseline_project, monkeypatch):
    # Seed 158 removes a passing control first. Simulate a verifier missing it.
    monkeypatch.setattr("cartographer.compliance.verify.verify_baseline", lambda *a, **kw: (True, []))
    with pytest.raises(AssertionError, match="seed=158 step=1 action=audit_rule"):
        test_baseline_regression_sequence(tmp_path, baseline_project, 158)


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4, 5, 6, 7, 15, 158])
def test_baseline_regression_sequence(tmp_path, baseline_project, seed):
    path, flags = baseline_project
    runner = CliRunner()
    pinned = _posture(flags)
    saved = _check_snapshot(path, *pinned)

    actions = random.Random(seed).choices(list(_WEIGHTS), weights=list(_WEIGHTS.values()), k=50)
    for step, action in enumerate(actions, 1):
        try:
            if action in ("update", "update_twice", "rebuild"):
                if action == "rebuild" and pinned is not None:
                    # An explicit update must restore the entire map even at the same score.
                    data = json.loads(saved)
                    del data["checks"]
                    path.write_text(json.dumps(data))
                result = runner.invoke(main, ["compliance", "baseline", "--update"])
                assert result.exit_code == 0, result.exception
                pinned = _posture(flags)
                saved = _check_snapshot(path, *pinned)
                if action == "update_twice":
                    assert write_baseline(load_config(), tmp_path) == path
                    saved = _check_snapshot(path, *pinned)
            elif action == "show":
                result = runner.invoke(main, ["compliance", "baseline"])
                assert result.exit_code == 0, result.exception
                if saved is not None:
                    assert result.output == saved.decode() + "\n"
            elif action == "delete":
                path.unlink(missing_ok=True)
                saved = pinned = None
            elif action == "truncate" and saved:
                saved = saved[: max(1, len(saved) // 2)]
                path.write_bytes(saved)
                pinned = None
            elif action in ("audit", "review", "audit_rule", "scope", "archive"):
                flags.symmetric_difference_update({action})
                if action == "audit_rule" and "audit_rule" in flags:
                    flags.add("audit")
                _write_project(tmp_path, flags)

            result = runner.invoke(main, ["compliance", "verify"])
            assert (path.read_bytes() if path.exists() else None) == saved, (step, action)
            if pinned is None:
                assert result.exit_code != 0, result.output
            else:
                _check_diff(result, pinned, _posture(flags))
        except Exception as exc:
            exc.add_note(f"seed={seed} step={step} action={action}")
            raise
