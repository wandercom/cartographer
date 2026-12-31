"""Refresh Pact drafts while edits and reviews continue in two output trees."""

from __future__ import annotations

import random
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner, Result

from cartographer.cli.main import main
from cartographer.drafters import pact_drafter
from cartographer.models import DiscoveryResult

ROOTS = (Path(".cartographer/drafts"), Path("review copies/drafts"))
BASE = Path("src/base.py")
TASK = Path("pact/task_draft.md")
CONTRACTS = Path("pact/contracts")
DISCOVER = ["discover", "--no-live", "--only"]
MARKERS = (b"_draft: true", b"_generated_by: cartographer")
WEIGHTS = {
    "refresh": 23,
    "repeat": 8,
    "duplicate": 6,
    "edit": 11,
    "hint": 7,
    "clash": 5,
    "extra": 6,
    "review": 8,
    "switch": 5,
    "missing": 6,
    "interrupt": 5,
    "overlap": 5,
    "partial": 5,
}
TOGGLES: dict[str, tuple[Path, str, list[str]]] = {
    "hint": (Path("src/hint.rs"), "pub struct TileGrid;\n", []),
    "clash": (
        Path("src/twin.py"),
        "class Tile_grid:\n    def erase(self): pass\n",
        ["erase"],
    ),
    "extra": (Path("src/frame.py"), "class Frame:\n    def fit(self): pass\n", ["fit"]),
}
Files = dict[Path, bytes]


def source(method: str) -> bytes:
    return (
        f"class TileGrid:\n    def {method}(self): pass\n"
        '    key = "PACT:TileGrid:draw"\n'
    ).encode()


def snapshot() -> Files:
    return {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}


def invoke(runner: CliRunner, args: list[str]) -> Result:
    return runner.invoke(main, args, catch_exceptions=False)


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRunner:
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    BASE.parent.mkdir()
    BASE.write_bytes(source("draw"))
    return CliRunner(env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")})


@pytest.fixture
def reviewed(runner: CliRunner) -> CliRunner:
    BASE.write_bytes(source("preview"))
    Path("src/shade.py").write_text(
        "from pydantic import BaseModel\nclass Shade(BaseModel):\n    level: int\n",
        encoding="utf-8",
    )
    Path("contracts").mkdir()
    Path("contracts/approved.yaml").write_bytes(b"component_id: approved\n")
    result = invoke(runner, ["discover", "--no-live"])
    assert result.exit_code == 0, result.output
    root, other = ROOTS
    for tool in ("baton", "ledger", "constrain", "sentinel"):
        path = min(p for p in (root / tool).rglob("*") if p.is_file())
        note = b"\n  \n" if path.suffix == ".json" else b"\n# reviewed\n"
        path.write_bytes(path.read_bytes() + note)
    (root / TASK).write_bytes(
        b"---\n_draft: true\n_generated_by: cartographer\n---\n# Task\n"
    )
    shutil.copytree(root, other)
    BASE.write_bytes(source("draw"))
    return runner


def check_listings(runner: CliRunner, root: Path, files: Files) -> None:
    assert snapshot() == files
    for options in ([], ["--tool", "pact"]):
        result = invoke(runner, ["drafts", "list", *options])
        assert result.exit_code == 0, result.output
        scope = root / "pact" if options else root
        expected = [str(p.relative_to(root)) for p in files if scope in p.parents]
        actual = [line.strip() for line in result.output.splitlines()]
        assert sorted(actual) == sorted(expected)
        assert snapshot() == files


def protected(files: Files, root: Path) -> Files:
    return {
        path: data
        for path, data in files.items()
        if path != root / TASK
        and not (path.parent == root / CONTRACTS and path.match("*_draft.yaml"))
    }


def task_markers(task: bytes) -> list[bytes]:
    # Match whole keys and values without prescribing a Markdown wrapper.
    return re.findall(rb"\b_\w+: \w+(?:[.-]\w+)*", task)


def refresh(runner: CliRunner, root: Path, action: str, count: int) -> Files:
    before = snapshot()
    args = DISCOVER + ([" pact, pact "] if action == "duplicate" else ["pact"])
    original = pact_drafter._build_task

    def during_task(result: DiscoveryResult) -> str:
        if action == "interrupt":
            raise KeyboardInterrupt
        # Keep Click on the main thread while a second writer saves a review.
        path = root / "baton/baton_draft.yaml"
        before[path] += b"# concurrent edit\n"
        with ThreadPoolExecutor(max_workers=1) as pool:
            write = pool.submit(path.write_bytes, before[path])
            task = original(result)
            write.result()
        return task

    if action in ("interrupt", "overlap"):
        hook = patch.object(pact_drafter, "_build_task", side_effect=during_task)
        with hook as build:
            result = invoke(runner, args)
        assert build.call_count == 1
    else:
        result = invoke(runner, args)
    files = snapshot()
    assert protected(files, root) == protected(before, root)
    if action == "interrupt":
        assert result.exit_code != 0
    else:
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        selected = [line for line in lines if line.startswith("Drafting ")]
        assert selected == ["Drafting pact artifacts..."]
        assert f"Total files: {count + 1}" in lines
        assert f"Discovered {count} components,".encode() in files[root / TASK]
    return files


def interfaces(files: Files, root: Path) -> dict[Path, list[str]]:
    actual = {}
    for path, content in files.items():
        if path.parent != root / CONTRACTS or not path.match("*_draft.yaml"):
            continue
        contract = yaml.safe_load(content)
        assert contract.get("_draft") is True, path
        assert contract.get("_generated_by") == "cartographer", path
        assert path.name == f'{contract["component_id"]}_draft.yaml'
        assert contract["data_access"]["reads"] == []
        assert contract["data_access"]["writes"] == []
        assert contract["authority"]["domains"] == []
        src = Path(contract["source_file"]).resolve().relative_to(Path.cwd())
        # Removing a source need not remove an older draft from the listing.
        if src not in files:
            continue
        assert src not in actual, src
        if src == Path("src/hint.rs"):
            assert contract["component_id"] == "tile_grid_rust"
        assert isinstance(contract["interface"], dict)
        actual[src] = sorted(contract["interface"])
    return actual


def check_missing_value(runner: CliRunner) -> None:
    before = snapshot()
    assert invoke(runner, DISCOVER).exit_code != 0
    assert snapshot() == before


def test_clashing_component_contracts(runner: CliRunner) -> None:
    twin, text, _ = TOGGLES["clash"]
    twin.write_text(text, encoding="utf-8")
    files = refresh(runner, ROOTS[0], "refresh", 2)
    check_listings(runner, ROOTS[0], files)
    assert interfaces(files, ROOTS[0]) == {BASE: ["draw"], twin: ["erase"]}


@pytest.mark.parametrize("marker", MARKERS)
def test_task_draft_marker(runner: CliRunner, marker: bytes) -> None:
    files = refresh(runner, ROOTS[0], "refresh", 1)
    check_listings(runner, ROOTS[0], files)
    assert marker in task_markers(files[ROOTS[0] / TASK])


def test_missing_only_value_preserves_all_drafts(reviewed: CliRunner) -> None:
    check_missing_value(reviewed)
    check_listings(reviewed, ROOTS[0], snapshot())


@pytest.mark.parametrize("action", ["interrupt", "overlap", "duplicate"])
def test_refresh_preserves_other_drafts(reviewed: CliRunner, action: str) -> None:
    files = refresh(reviewed, ROOTS[0], action, 1)
    check_listings(reviewed, ROOTS[0], files)


def test_refresh_replaces_partial_contract(reviewed: CliRunner) -> None:
    root = ROOTS[0]
    (root / CONTRACTS / "tile_grid_draft.yaml").write_bytes(b"interface: [")
    files = refresh(reviewed, root, "refresh", 1)
    check_listings(reviewed, root, files)
    assert interfaces(files, root) == {BASE: ["draw"]}


def test_repeat_refresh_preserves_bytes(reviewed: CliRunner) -> None:
    root = ROOTS[0]
    files = refresh(reviewed, root, "refresh", 1)
    assert refresh(reviewed, root, "refresh", 1) == files
    check_listings(reviewed, root, files)


@pytest.mark.parametrize("seed", range(101, 111))
def test_pact_refresh(reviewed: CliRunner, seed: int) -> None:
    root = ROOTS[0]
    expected = {BASE: ["draw"]}
    files = snapshot()
    failures = []
    rng = random.Random(seed)
    actions = rng.choices(list(WEIGHTS), weights=list(WEIGHTS.values()), k=50)
    for step, action in enumerate(actions, 1):
        if action in TOGGLES:
            path, text, methods = TOGGLES[action]
            if path in expected:
                path.unlink()
                del files[path]
                del expected[path]
            else:
                files[path] = text.encode()
                path.write_bytes(files[path])
                expected[path] = methods
        elif action == "edit":
            method = "shade" if expected[BASE] == ["draw"] else "draw"
            files[BASE] = source(method)
            BASE.write_bytes(files[BASE])
            expected[BASE] = [method]
        elif action == "review":
            path = root / "constrain/component_map_draft.yaml"
            files[path] += b"# saved edit\n"
            path.write_bytes(files[path])
        elif action == "switch":
            root = ROOTS[1] if root == ROOTS[0] else ROOTS[0]
            path = Path("cartographer.yaml")
            files[path] = yaml.safe_dump({"output_dir": str(root)}).encode()
            path.write_bytes(files[path])
        elif action == "partial":
            path = root / CONTRACTS / "tile_grid_draft.yaml"
            files[path] = b"interface: ["
            path.write_bytes(files[path])
        elif action == "missing":
            check_missing_value(reviewed)
        else:
            files = refresh(reviewed, root, action, len(expected))
            if action == "repeat":
                assert refresh(reviewed, root, action, len(expected)) == files
            if action != "interrupt":
                # Record both regressions independently and finish the entire trace.
                actual = interfaces(files, root)
                if actual != expected:
                    failures.append(f"{step} {action} contracts {expected=}, {actual=}")
                markers = task_markers(files[root / TASK])
                missing = [marker for marker in MARKERS if marker not in markers]
                if missing:
                    failures.append(f"{step} {action} missing task markers {missing}")
        check_listings(reviewed, root, files)
    assert not failures, failures
