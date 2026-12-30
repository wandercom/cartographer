"""Exercise minimal add-risk traces in a fresh project for each seed and action."""

from __future__ import annotations

import fcntl
import importlib.util
import random
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest
import yaml
from click.testing import CliRunner

from cartographer.cli.main import main
from cartographer.compliance.add_risk import adopt_control, draft_risk_control
from cartographer.compliance.detectors import evaluate_control
from cartographer.compliance.registry import ControlDef, load_frameworks
from cartographer.config.loader import load_config


MARKERS = ("checkpoint", "checksum", "timestamp", "watermark", "fingerprint")


@pytest.fixture(params=range(10), ids="seed={}".format)
def project_rng(request, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("cartographer.yaml").write_text("compliance:\n  frameworks: [local]\n")
    Path("src").mkdir()
    return random.Random(request.param)


@contextmanager
def _trace(*actions):
    try:
        yield
    except Exception as error:
        error.add_note("Actions: " + " -> ".join(actions))
        raise


def _invoke(framework, description, *flags):
    args = ["compliance", "add-risk", "--framework", framework, "--describe", description, *flags]
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 0, (result.output, result.exception)
    return result.output


def _snapshot():
    return {path: path.read_bytes() if path.is_file() else None for path in Path(".").rglob("*")}


def _stored(framework):
    path = Path("compliance/controls") / f"{framework}.local.yaml"
    payload = yaml.safe_load(path.read_text())
    assert payload["framework"] == framework
    controls = [ControlDef(**item) for item in payload["controls"]]
    ids = [control.id for control in controls]
    assert len(set(ids)) == len(ids), f"duplicate stored IDs: {ids}"
    (profile,) = load_frameworks(load_config(), Path.cwd(), [framework])
    assert profile.controls == controls
    return controls


def test_dry_run_preserves_project(project_rng):
    description = f"Require {project_rng.choice(MARKERS)}"
    flags = project_rng.choice([("--dry-run",), ("--dry-run", "--gen-test")])
    with _trace(f"local {description!r} {' '.join(flags)}"):
        before = _snapshot()
        output = _invoke("local", description, *flags)
        assert _snapshot() == before
        draft = yaml.safe_load(output)
        assert draft["framework"] == "local"
        (control,) = draft["controls"]
        assert ControlDef(**control).description == description


def test_overlapping_adoptions_retain_both_controls(project_rng, monkeypatch):
    root = Path.cwd()
    target = root / "compliance/controls/local.local.yaml"
    config = load_config()
    outer, inner = [
        draft_risk_control(config, root, "local", f"Require {marker}")
        for marker in project_rng.sample(MARKERS, 2)
    ]
    exists = Path.exists
    completed = []

    def interleave(path):
        # Finish the inner adoption before the outer one reads the registry.
        if path == target:
            monkeypatch.setattr(Path, "exists", exists)
            completed.append(adopt_control(config, root, inner, "local"))
        return exists(path)

    with _trace(f"start {outer.description}", f"adopt {inner.description} before read", "resume"):
        monkeypatch.setattr(Path, "exists", interleave)
        assert adopt_control(config, root, outer, "local") == target
        assert completed == [target]
        assert _stored("local") == [inner, outer]


@pytest.mark.parametrize("schedule", ["sequential", "overlapping"])
def test_adoptions_retain_both_writes(project_rng, monkeypatch, schedule):
    root = Path.cwd()
    target = root / "compliance/controls/local.local.yaml"
    config = load_config()
    first, second = [
        draft_risk_control(config, root, "local", description)
        for description in ("Require firstmarker", "Require secondmarker")
    ]
    timeouts = []

    class ScheduleEvent(Event):
        def wait(self, timeout=None):
            if timeout is not None:
                timeouts.append(timeout)
            return super().wait(timeout)

    writing = ScheduleEvent()
    resume = ScheduleEvent()
    dump = yaml.safe_dump
    flock = fcntl.flock

    def pause_first(payload, *args, **kwargs):
        result = dump(payload, *args, **kwargs)
        if payload["controls"][-1]["id"] == first.id:
            writing.set()
            resume.wait()
        return result

    def observe_lock(file, operation):
        if writing.is_set() and operation == fcntl.LOCK_EX:
            try:
                return flock(file, operation | fcntl.LOCK_NB)
            except BlockingIOError:
                # The second writer needs the first to release its lock.
                resume.set()
        return flock(file, operation)

    with _trace(schedule, first.description, second.description):
        if schedule == "sequential":
            assert adopt_control(config, root, first, "local") == target
            assert adopt_control(config, root, second, "local") == target
        else:
            monkeypatch.setattr(yaml, "safe_dump", pause_first)
            monkeypatch.setattr(fcntl, "flock", observe_lock)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(adopt_control, config, root, first, "local")
                # Wake the caller even if the first adoption fails before dumping.
                pending.add_done_callback(lambda _: writing.set())
                try:
                    assert writing.wait()
                    assert not pending.done(), "first writer did not pause"
                    assert adopt_control(config, root, second, "local") == target
                finally:
                    # Without locking, let the stale first write land last.
                    resume.set()
                assert pending.result() == target
        assert sorted(_stored("local"), key=lambda control: control.id) == [first, second]
        assert timeouts == []


def test_unselected_framework_stores_distinct_ids(project_rng):
    actions = []
    saved = []
    for marker in project_rng.sample(MARKERS, 2):
        description = f"Require {marker}"
        actions.append(f"extra {description!r} --adopt")
        with _trace(*actions):
            _invoke("extra", description, "--adopt")
            controls = _stored("extra")
            assert controls[:-1] == saved
            assert controls[-1].description == description
            saved = controls


def test_generated_quoted_control_checks_source(project_rng):
    marker = project_rng.choice(MARKERS)
    required = project_rng.choice([True, False])
    description = f'Require "{marker}".' if required else f'"{marker}" must not appear'
    action = f"local {description!r} --adopt --gen-test"
    with _trace(action):
        _invoke("local", description, "--adopt", "--gen-test")
        (control,) = _stored("local")
        assert control.description == description
        (path,) = Path("tests/compliance").glob("test_*.py")

    with _trace(action, "import"):
        spec = importlib.util.spec_from_file_location("generated_check", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        check = getattr(module, path.stem)

    for source, expected in [(marker, required), ("unrelated", not required)]:
        with _trace(action, f"check src/sample.py containing {source!r}"):
            Path("src/sample.py").write_text(source)
            result = evaluate_control(control, load_config(), Path.cwd())
            assert result.verdict == ("present" if expected else "missing")
            try:
                check()
                accepted = True
            except AssertionError:
                accepted = False
            assert accepted == expected
