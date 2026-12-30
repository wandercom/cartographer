"""Exercise draft selection with a seeded inventory and real CLI calls."""

from __future__ import annotations

import random
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import chdir
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from click.testing import CliRunner, Result

from cartographer.cli.main import main
from cartographer.discovery.sensitive_fields import SensitiveFieldScanner
from cartographer.drafters.constrain_drafter import ConstrainDrafter
from cartographer.drafters.ledger_drafter import LedgerDrafter
from cartographer.models import (
    Confidence,
    DiscoveredField,
    DiscoveredModel,
    DiscoveryResult,
)

WEIGHTS = {
    "put": 14,
    "schema": 8,
    "policy": 6,
    "partial": 5,
    "remove": 5,
    "ordinary": 4,
    "repeat": 6,
    "interrupt": 6,
    "overlap": 6,
    "invalid": 7,
    "default": 7,
    "high": 9,
    "medium": 8,
    "low": 9,
}
LEVELS = ("low", "medium", "high")
TOOLS = ("ledger", "constrain")
SLOTS = tuple(f"{tool}/slot_{i}.yaml" for tool in TOOLS for i in range(2))
SCHEMA = "ledger/schemas/unknown_tile_draft.yaml"
POLICY = "constrain/trust_policy_draft.yaml"
ROOT = Path(".cartographer/drafts")


@dataclass(frozen=True)
class File:
    content: bytes
    level: str = ""
    classified: bool = False


@dataclass(frozen=True)
class Action:
    kind: str
    path: str = ""
    level: str = ""
    tool: str = ""
    confirm: bool = False


@pytest.fixture
def samples(tmp_path: Path) -> dict[str, File]:
    base = tmp_path / "samples"
    hints = SensitiveFieldScanner().scan(Path("tile.py"), "latitude: float")
    assert len(hints) == 1 and hints[0].confidence == Confidence.LOW
    field = DiscoveredField(
        name=hints[0].field_name,
        type="float",
        confidence=Confidence.HIGH,
        classification_hint=hints[0].classification_hint,
    )
    model = DiscoveredModel(name="Tile", source_file="tile.py", line=1, fields=[field])
    result = DiscoveryResult(models=[model], sensitive_fields=hints)
    LedgerDrafter().draft(result, base)
    ConstrainDrafter().draft(result, base)
    schema = (base / SCHEMA).read_bytes()
    policy = (base / POLICY).read_bytes()
    data = yaml.safe_load(schema)
    assert data["_confidence"] == "high"
    assert data["fields"][0]["_classification_confidence"] == "low"
    assert yaml.safe_load(policy)["classifications"] == [hints[0].classification_hint]
    files = {
        "schema": File(schema, "high", True),
        "policy": File(policy, "low", True),
        "partial": File(b"_draft: true\n_confidence: ["),
        "ordinary": File(b"_draft: false\n_confidence: high\n"),
    }
    for level in LEVELS:
        body = {"_draft": True, "_generated_by": "cartographer", "_confidence": level}
        files[level] = File(yaml.safe_dump(body).encode(), level)
    return files


def draw(rng: random.Random) -> Action:
    kind = rng.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
    if kind == "put":
        return Action(kind, rng.choice(SLOTS), rng.choice(LEVELS))
    if kind in ("schema", "policy"):
        return Action(kind, SCHEMA if kind == "schema" else POLICY)
    if kind in ("remove", "partial", "ordinary"):
        return Action(kind, rng.choice((*SLOTS, SCHEMA, POLICY)))
    floor = kind if kind in (*LEVELS, "default", "invalid") else rng.choice(LEVELS)
    tool = rng.choice(("", "", *TOOLS))
    return Action(kind, "", floor, tool, floor != "medium" and rng.choice((True, False)))


def snapshot() -> dict[Path, bytes | None]:
    return {p: p.read_bytes() if p.is_file() else None for p in Path(".").rglob("*")}


def preview(runner: CliRunner, action: Action) -> Result:
    args = ["adopt", "--dry-run"]
    if action.level != "default":
        args.extend(["--confidence", action.level])
    if action.tool:
        args.extend(["--tool", action.tool])
    if action.confirm:
        args.append("--confirm-classification")
    return runner.invoke(main, args, catch_exceptions=False)


@pytest.fixture
def runner(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return CliRunner(
        env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    )


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    (root / ROOT).mkdir(parents=True)
    with chdir(root):
        yield root


def write_files(files):
    for name, draft in files.items():
        path = ROOT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(draft.content)


def check_preview(runner, action, files):
    before = snapshot()
    result = preview(runner, action)
    assert snapshot() == before
    if action.kind in ("invalid", "interrupt"):
        assert result.exit_code == (2 if action.kind == "invalid" else 1), result.output
        assert "ADOPT" not in result.output
        return result.output

    assert result.exit_code == 0, result.output
    floor = "high" if action.level == "default" else action.level
    expected = []
    scoped = 0
    for path, draft in files.items():
        tool = path.split("/")[0]
        if not draft.level or (action.tool and tool != action.tool):
            continue
        scoped += 1
        if LEVELS.index(draft.level) < LEVELS.index(floor):
            continue
        if draft.classified and (not action.confirm or floor == "high"):
            continue
        expected.append(
            f"WOULD ADOPT {Path(path).name} ({tool}, confidence: {draft.level})"
        )

    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    selected = [line for line in lines if line.startswith("WOULD ADOPT ")]
    assert Counter(selected) == Counter(expected), result.output
    count = len(expected)
    assert lines[-1] == f"Would adopt: {count}, Skipped: {scoped - count}", result.output
    return result.output


def step(runner, action, files, samples):
    if action.path:
        if action.kind == "remove":
            (ROOT / action.path).unlink(missing_ok=True)
            files.pop(action.path, None)
        else:
            files[action.path] = samples[action.level or action.kind]
            write_files({action.path: files[action.path]})
        action = Action("default", level="default")

    before = snapshot()
    assert {p: b for p, b in before.items() if b is not None} == {
        ROOT / name: draft.content for name, draft in files.items()
    }
    if action.kind in ("interrupt", "overlap"):
        original = Path.rglob
        entered = False

        def enumerate_files(directory: Path, pattern: str) -> Iterator[Path]:
            nonlocal entered
            if not entered and pattern == "*.yaml":
                entered = True
                if action.kind == "interrupt":
                    raise KeyboardInterrupt
                level = "low" if action.level == "high" else "high"
                check_preview(runner, Action(level, level=level), files)
            return original(directory, pattern)

        with patch.object(Path, "rglob", enumerate_files):
            check_preview(runner, action, files)
        assert entered
    else:
        output = check_preview(runner, action, files)
        if action.kind == "repeat":
            assert check_preview(runner, action, files) == output

    listing = runner.invoke(main, ["drafts", "list"], catch_exceptions=False)
    assert listing.exit_code == 0, listing.output
    assert sorted(line.strip() for line in listing.output.splitlines()) == sorted(files)
    assert snapshot() == before


@pytest.mark.parametrize("level", ["default", "high"])
def test_high_excludes_confirmed_schema_with_low_classification(
    project, runner, samples, level
):
    files = {SCHEMA: samples["schema"]}
    write_files(files)
    check_preview(runner, Action(level, level=level, confirm=True), files)


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("path, kind", [(POLICY, "policy"), (SCHEMA, "schema")])
def test_low_requires_classification_confirmation(
    project, runner, samples, confirm, path, kind
):
    files = {path: samples[kind]}
    write_files(files)
    check_preview(runner, Action("low", level="low", confirm=confirm), files)


@pytest.mark.parametrize("kind", ["invalid", "interrupt", "repeat", "overlap"])
def test_preview_preserves_filtered_inventory(project, runner, samples, kind):
    files = {
        SLOTS[0]: samples["high"],
        SLOTS[1]: samples["low"],
        SLOTS[2]: samples["high"],
    }
    write_files(files)
    level = "invalid" if kind == "invalid" else "high"
    step(runner, Action(kind, level=level, tool="ledger"), files, samples)
    check_preview(runner, Action("low", level="low"), files)


@pytest.mark.parametrize("kind", ["partial", "ordinary"])
def test_ignore_incomplete_yaml_and_non_drafts(project, runner, samples, kind):
    files = {SLOTS[0]: samples[kind], SLOTS[1]: samples["medium"]}
    write_files(files)
    check_preview(runner, Action("medium", level="medium"), files)


def test_seeded_draft_selection(tmp_path, runner, samples):
    started = time.monotonic()
    failures = []
    for seed in range(10):
        rng = random.Random(seed)
        root = tmp_path / str(seed)
        (root / ROOT).mkdir(parents=True)
        files = {}
        with chdir(root):
            for index in range(50):
                action = draw(rng)
                try:
                    step(runner, action, files, samples)
                except AssertionError as error:
                    failures.append((seed, index + 1, action, str(error)))
    assert time.monotonic() - started < 30
    assert not failures, failures
