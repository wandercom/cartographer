"""Check Sentinel drafts and strict reports as source references change."""

import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfile

import pytest
from click.testing import CliRunner

from cartographer.cli.main import main


PYTHON = Path("src/tile.py")
RUBY = Path("lib/tile.rb")
FILES = [PYTHON, RUBY] + [
    Path(f"src/shape.{ext}") for ext in ("rs", "cs", "php", "go", "java", "js", "ts")
]
KEYS = ["PACT:Tile:flip", "PACT:Shape:draw", "PACT:Grid:fill"]
MANIFEST = Path(".sentinel/manifest.json")
DRAFT = Path(".cartographer/drafts/sentinel/manifest_draft.json")
REPORT = Path(".cartographer/reports/report_latest.json")
WEIGHTS = {
    "move": 10,
    "back": 8,
    "write": 12,
    "shift": 8,
    "delete": 8,
    "park": 6,
    "restore": 6,
    "copy": 8,
    "partial": 5,
    "record": 6,
    "clear": 5,
    "repeat": 6,
    "pair": 5,
    "double": 4,
    "erase": 3,
}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return CliRunner(
        env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    )


def actions(seed):
    rng = random.Random(seed)
    for _ in range(50):
        op = rng.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
        if op in ("move", "back", "clear", "record", "repeat"):
            yield (op,)
        elif op == "pair":
            yield (op, *rng.sample(FILES, 2))
        elif op in ("write", "double"):
            yield (op, rng.choice(FILES), rng.choice(KEYS))
        else:
            yield (op, rng.choice(FILES))


def references(files):
    # Only complete, whitespace-separated words from the generated comments count.
    for path, text in files.items():
        if "build" in path.parts:
            continue
        for line, row in enumerate(text.splitlines(), 1):
            for key in row.split():
                if key in KEYS:
                    _, component, method = key.split(":")
                    yield key, component, method, path, line


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def comment(path, key):
    prefix = "#" if path.suffix in (".py", ".rb") else "//"
    return f"{prefix} {key}\n"


def edit(files, action, workers):
    op, *args = action
    if op == "repeat":
        return
    if op == "pair":
        edits = {path: comment(path, key) for path, key in zip(args, KEYS)}
        jobs = [workers.submit(write, path, text) for path, text in edits.items()]
        for job in jobs:
            job.result()
        files.update(edits)
        return
    if op in ("move", "back"):
        path, target = (PYTHON, RUBY) if op == "move" else (RUBY, PYTHON)
    else:
        path = args[0]
        target = Path("src/build") / path.name
        if op == "restore":
            path, target = target, path
        if op == "copy":
            target = Path("lib/copy").with_suffix(path.suffix)

    if op in ("move", "back", "park", "restore", "copy"):
        if path in files:
            target.parent.mkdir(parents=True, exist_ok=True)
            if op == "copy":
                copyfile(path, target)
                files[target] = files[path]
            else:
                path.replace(target)
                files[target] = files.pop(path)
        return
    if op == "delete":
        path.unlink(missing_ok=True)
        files.pop(path, None)
        return
    if op == "shift":
        if path not in files:
            return
        text = "\n" + files[path]
    elif op == "erase":
        text = "\n"
    elif op == "partial":
        text = comment(path, "PACT:Tile:").rstrip()
    else:
        key = args[1]
        text = comment(path, key if op == "write" else f"{key} {key}")
    write(path, text)
    files[path] = text


def install(files):
    entries = {
        key: {
            "pact_key": key,
            "source_file": str(path),
            "contract_path": "spec.yaml",
            "test_path": "test.py",
        }
        for key, _, _, path, _ in references(files)
    }
    text = json.dumps({"entries": list(entries.values())})
    write(MANIFEST, text)
    return text


def assert_draft(runner, files, action):
    result = runner.invoke(
        main, ["discover", "--no-live", "--only", "sentinel"], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    draft = json.loads(DRAFT.read_text(encoding="utf-8"))
    actual = Counter()
    for entry in draft["entries"]:
        path = Path(entry["source_file"]).resolve().relative_to(Path.cwd())
        assert type(entry["line"]) is int
        location = (
            entry["pact_key"],
            entry["component_id"],
            entry["method_id"],
            path,
            entry["line"],
        )
        actual[location] += 1
    expected = Counter(references(files))
    assert actual == expected, action
    if not expected:
        assert draft.get("_note"), action


def strict_check(runner):
    result = runner.invoke(
        main, ["check", "--tool", "sentinel", "--strict", "--format", "json"],
        catch_exceptions=False,
    )
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert report["score"]["fail"] == 0, result.output
    assert (result.exit_code != 0) == (report["score"]["warn"] > 0), result.output
    return [
        row["message"]
        for row in report["checks"]
        if row["check_id"] == "all_source_pact_keys_in_manifest"
        and row["status"] == "WARN"
    ]


@pytest.mark.parametrize("seed", range(10))
def test_reference_changes(runner, seed):
    files = {PYTHON: comment(PYTHON, KEYS[0])}
    write(PYTHON, files[PYTHON])
    manifest = install({})
    with ThreadPoolExecutor(max_workers=2) as workers:
        for action in [("repeat",), *actions(seed)]:
            if action[0] in ("record", "clear"):
                manifest = install(files if action[0] == "record" else {})
            else:
                edit(files, action, workers)
            assert_draft(runner, files, action)
            strict_check(runner)
            assert MANIFEST.read_bytes() == manifest.encode(), action
            for path, text in files.items():
                assert path.read_bytes() == text.encode(), action


def test_strict_counts_distinct_missing_keys_after_moves_and_deletions(runner):
    write(
        Path("cartographer.yaml"),
        "targets:\n  source:\n    languages: [python, ruby]\n",
    )
    write(RUBY, "# PACT:Shape:draw PACT:Grid:fill\n")
    install({RUBY: "# PACT:Shape:draw\n"})
    write(PYTHON, "# PACT:Tile:flip PACT:Tile:flip PACT:Grid:fill PACT:Shape:draw\n")

    def assert_missing(count):
        warnings = strict_check(runner)
        assert len(warnings) == 1, warnings
        assert warnings[0].startswith(f"{count} "), warnings

    assert_missing(2)
    moved = PYTHON.replace("lib/tile.py")
    assert_missing(2)
    RUBY.unlink()
    assert_missing(2)
    write(moved, "# PACT:Tile:flip PACT:Tile:flip\n")
    assert_missing(1)
    moved.unlink()
    assert strict_check(runner) == []
