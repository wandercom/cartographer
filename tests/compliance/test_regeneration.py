from __future__ import annotations

from contextlib import chdir
import importlib.util
from pathlib import Path
import random
import sys
from time import monotonic
from unittest.mock import patch

from click.testing import CliRunner
import pytest
import yaml

from cartographer.cli.main import main


EDITS = {
    "alpha": 8, "beta": 8, "both": 7, "tag": 6, "audit": 6,
    "add_sibling": 6, "quote": 5, "directory": 6,
}
RUNS = {
    "generate": 14, "override": 7, "partial": 6, "deep": 5, "repeat": 5,
    "bad_flag": 4, "interrupt": 3, "overlap": 4,
}
ODDS = EDITS | RUNS
assert sum(ODDS.values()) == 100
DEFAULT = "tests/compliance"
ALTERNATE = "generated/checks"
DEEP = "tests/extra/checks"
CONFIG = Path("cartographer.yaml")
SOURCE = Path("src/app.py")
PROFILES = Path("compliance/controls")


def control(identifier, pattern, title=None, severity="must", tags=()):
    return {
        "id": identifier,
        "family": "local",
        "framework_ref": identifier,
        "title": title or f"Require {pattern}",
        "severity": severity,
        "applicability": {"tags": list(tags)},
        "detection": {"method": "source_grep", "any_of": [pattern], "include_glob": "src/*.py"},
        "validation_test": {
            "style": "static_assertion",
            "assertion": "source_pattern_present",
            "params": {"pattern": pattern, "include_glob": "src/*.py"},
        },
    }


def snapshot():
    return {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}


def load_test(path):
    spec = importlib.util.spec_from_file_location("generated_compliance_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tests = [fn for name, fn in vars(module).items() if name.startswith("test_") and callable(fn)]
    assert len(tests) == 1
    return tests[0]


class Project:
    def __init__(self):
        self.active = ["alpha"]
        self.flags = set()
        self.previous = {}
        SOURCE.parent.mkdir()
        PROFILES.mkdir(parents=True)
        for folder in (DEFAULT, ALTERNATE, DEEP):
            Path(folder).mkdir(parents=True, exist_ok=True)
            (Path(folder) / "test_manual.py").write_text("# keep\n")
        self.edit("alpha")

    def edit(self, action):
        if action in ("alpha", "beta", "both"):
            self.active = ["alpha", "beta"] if action == "both" else [action]
        else:
            self.flags.symmetric_difference_update([action])
        self.out = ALTERNATE if "directory" in self.flags else DEFAULT
        config = {"frameworks": self.active, "project_tags": ["extra"] if "tag" in self.flags else []}
        if self.out != DEFAULT:
            config["tests_dir"] = self.out
        CONFIG.write_text(yaml.safe_dump({"compliance": config}))
        SOURCE.write_text("check()\nrecord()\nextra()\n" + ("" if "audit" in self.flags else "audit()\n"))
        title = 'Require "audit"' if "quote" in self.flags else None
        alpha = [
            control("A-LOG-1", "audit", title),
            control("A-WARN", "optional", severity="should"),
            control("A-FAIL", "missing"),
        ]
        if "add_sibling" in self.flags:
            alpha.append(control("A-LOG.1", "record"))
        beta = [control("B-CHECK", "check"), control("B-TAG", "extra", tags=["extra"])]
        for slug, controls in (("alpha", alpha), ("beta", beta)):
            payload = {"framework": slug, "controls": controls}
            (PROFILES / f"{slug}.yaml").write_text(yaml.safe_dump(payload))
        self.inputs = {p: p.read_bytes() for p in [SOURCE, CONFIG, *PROFILES.glob("*.yaml")]}

    def expected(self, frameworks, partial):
        wanted = {}
        if "alpha" in frameworks:
            if "audit" not in self.flags:
                wanted["A-LOG-1"] = "audit"
            if "add_sibling" in self.flags:
                wanted["A-LOG.1"] = "record"
            if partial:
                wanted["A-WARN"] = "optional"
        if "beta" in frameworks:
            wanted["B-CHECK"] = "check"
            if "tag" in self.flags:
                wanted["B-TAG"] = "extra"
        return wanted

    def generate(self, action):
        frameworks = self.active
        out = DEEP if action == "deep" else self.out
        args = ["compliance", "gen-tests"]
        if action == "override":
            args += ["--framework", "beta", "--framework", "beta"]
            frameworks = ["beta"]
        elif action == "deep":
            args += ["--out", out]
        elif action == "partial":
            args.append("--include-partial")
        elif action == "bad_flag":
            args.append("--framework")
        elif action in ("interrupt", "overlap"):
            args += ["--framework", "beta"]
            frameworks = ["beta"]
        wanted = self.expected(frameworks, action == "partial")
        before = snapshot()
        results = []
        write = Path.write_text
        triggered = False

        def intercept(path, text, *args, **kwargs):
            nonlocal triggered
            if not triggered and path.suffix == ".py":
                triggered = True
                if action == "interrupt":
                    raise KeyboardInterrupt
                results.append(CliRunner().invoke(main, ["compliance", "gen-tests", "--framework", "alpha"]))
            return write(path, text, *args, **kwargs)

        if action in ("interrupt", "overlap"):
            with patch.object(Path, "write_text", intercept):
                result = CliRunner().invoke(main, args)
            assert triggered
        else:
            result = CliRunner().invoke(main, args)
        after = snapshot()
        if action in ("bad_flag", "interrupt"):
            assert result.exit_code != 0
            assert after == before
            return
        results.append(result)
        if action == "overlap":
            wanted.update(self.expected(["alpha"], False))

        paths = []
        for result in results:
            assert result.exit_code == 0, result.output
            lines = result.output.splitlines()
            writes = [Path(line[6:]).relative_to(Path.cwd()) for line in lines if line.startswith("wrote ")]
            assert f"Generated {len(writes)} compliance test artifact(s)." in lines
            paths.extend(writes)

        assert len(paths) == len(set(paths)) == len(wanted)
        assert all(path.parent == Path(out) and path in after for path in paths)
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        assert changed <= set(paths)
        output = {path: after[path] for path in paths}
        key = (tuple(sorted(self.inputs.items())), tuple(args), action)
        assert self.previous.setdefault(key, output) == output

        for identifier, pattern in wanted.items():
            matches = [path for path, data in output.items() if f"for {identifier}." in data.decode()]
            assert len(matches) == 1, identifier
            test = load_test(matches[0])
            if pattern == "optional":
                with pytest.raises(AssertionError, match="pattern not found: optional"):
                    test()
            else:
                test()
                # Prove this test depends on its own evidence, even when both IDs coexist.
                source = SOURCE.read_text()
                try:
                    SOURCE.write_text(source.replace(f"{pattern}()", ""))
                    with pytest.raises(AssertionError, match=f"pattern not found: {pattern}"):
                        test()
                finally:
                    SOURCE.write_text(source)

    def step(self, action):
        if action in EDITS:
            self.edit(action)
        else:
            self.generate(action)
            if action == "repeat":
                self.generate(action)
        files = snapshot()
        for path, data in self.inputs.items():
            assert files[path] == data
        for folder in (DEFAULT, ALTERNATE, DEEP):
            assert files[Path(folder) / "test_manual.py"] == b"# keep\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    return Project()


def test_distinct_control_ids_generate_separate_tests(project):
    project.step("add_sibling")
    project.step("generate")


def test_quoted_title_generates_importable_test(project):
    project.step("quote")
    project.step("generate")


def test_deep_output_finds_project_evidence(project):
    project.step("deep")


def test_repeat_preserves_manual_files_and_counts_current_artifacts(project):
    for action in ("both", "repeat", "beta", "repeat", "alpha", "audit", "repeat"):
        project.step(action)


@pytest.mark.parametrize("handwritten", [True, False])
def test_repeat_preserves_handwritten_control_path(project, handwritten):
    path = Path(DEFAULT) / "test_a_log_1.py"
    if handwritten:
        path.write_text("# handwritten\n")
    project.step("repeat")
    if handwritten:
        assert path.read_bytes() == b"# handwritten\n"
    else:
        load_test(path)()


def test_missing_framework_value_leaves_files_unchanged(project):
    project.step("generate")
    project.step("bad_flag")


def test_interruption_before_first_write_leaves_files_unchanged(project):
    project.step("generate")
    project.step("interrupt")


def test_regeneration_across_framework_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    start = monotonic()
    failures = []
    for seed in (1, 2, 3, 4, 5, 6, 7, 8, 11, 44):
        root = tmp_path / str(seed)
        root.mkdir()
        with chdir(root):
            state = Project()
            actions = random.Random(seed).choices(list(ODDS), weights=list(ODDS.values()), k=50)
            for step, action in enumerate(actions, 1):
                try:
                    state.step(action)
                except (AssertionError, SyntaxError) as exc:
                    failures.append((seed, step, action, str(exc)))
    assert monotonic() - start < 30
    assert not failures, failures[:5]
