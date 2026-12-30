"""Review stored drafts across source renames and independent discoveries."""

import random
from functools import cache
from pathlib import Path
from unittest.mock import patch

import click
import pytest
import yaml
from click.testing import CliRunner

from cartographer.cli.main import main


DRAFTS = Path(".cartographer/drafts")
SOURCE = Path("src/shape.py")
# TileV1 and Tile have distinct basenames in either traversal order.
MODELS = {"TileV1": "tile_v1", "Tile": "tile", "CompactBlock": "compact_block"}
SCANS = {"both": "pact,ledger", "contracts": "pact", "schemas": "ledger"}
WEIGHTS = {
    "rename": 10,
    "both": 10,
    "contracts": 8,
    "schemas": 8,
    "list": 7,
    "list-pact": 6,
    "list-ledger": 6,
    "contract": 12,
    "schema": 7,
    "counterpart": 7,
    "missing": 4,
    "preview": 6,
    "repeat": 3,
    "interrupt": 3,
    "overlap": 3,
}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    SOURCE.parent.mkdir()
    return CliRunner(env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")})


def run(runner, *args):
    result = runner.invoke(main, list(args), catch_exceptions=False)
    assert result.exit_code == 0, (args, result.output)
    return result.output


def rename(model):
    SOURCE.write_text(
        f"class {model}(Base):\n"
        "    size: int\n\n"
        "    def measure(self):\n"
        "        return self.size\n",
        encoding="utf-8",
    )


def contract(model):
    return Path("pact/contracts") / f"{MODELS[model]}_draft.yaml"


def schema(model):
    return Path("ledger/schemas") / f"sqlalchemy_{model.lower()}_draft.yaml"


def snapshot():
    return {
        path: path.read_bytes() if path.is_file() else None
        for path in Path(".").rglob("*")
    }


@cache
def parse(data):
    return yaml.safe_load(data)


def discover(runner, tools, model):
    before = snapshot()
    run(runner, "discover", "--no-live", "--only", tools)
    after = snapshot()
    selected = tools.split(",")
    for path in before.keys() | after.keys():
        if path == DRAFTS or path in DRAFTS.parents:
            continue
        if any(path.is_relative_to(DRAFTS / tool) for tool in selected):
            continue
        assert path in before and path in after and before[path] == after[path], path
    if "pact" in selected:
        assert parse(after[DRAFTS / contract(model)])["name"] == model
    if "ledger" in selected:
        assert parse(after[DRAFTS / schema(model)])["model_name"] == model
    for path, data in after.items():
        if path.is_relative_to(DRAFTS) and path.suffix == ".yaml":
            draft = parse(data)
            assert draft["_draft"] is True and draft["_generated_by"] == "cartographer"


def check_list(runner, files, tool=None):
    options = ["--tool", tool] if tool else []
    output = run(runner, "drafts", "list", *options)
    expected = [str(path) for path in files if not tool or path.parts[0] == tool]
    assert sorted(line.strip() for line in output.splitlines()) == sorted(expected)


def check_interleaved_list(runner, files, action):
    echo = click.echo
    started = False

    def emit(*args, **kwargs):
        nonlocal started
        echo(*args, **kwargs)
        if not started:
            started = True
            if action == "interrupt":
                raise KeyboardInterrupt
            check_list(runner, files, "ledger")

    with patch.object(click, "echo", emit):
        if action == "interrupt":
            result = runner.invoke(main, ["drafts", "list"], catch_exceptions=False)
            assert result.exit_code != 0
        else:
            check_list(runner, files)
    assert started


def check_show(runner, files, path):
    args = ["drafts", "show", path.parts[0], path.name]
    if path in files:
        output = run(runner, *args)
        expected = files[path].decode("utf-8")
        assert output in (expected, expected + "\n"), path
        return output

    result = runner.invoke(main, args, catch_exceptions=False)
    for data in files.values():
        assert data.rstrip() not in result.output.encode(), path
    assert result.exit_code != 0 or "not found" in result.output.lower()
    return result.output


def check_preview(runner, files):
    output = run(runner, "adopt", "--dry-run", "--confidence", "high")
    expected = [
        path.name
        for path, data in files.items()
        if path.suffix == ".yaml" and parse(data).get("_confidence") == "high"
    ]
    actual = [
        line.split()[2]
        for line in output.splitlines()
        if line.strip().startswith("WOULD ADOPT ")
    ]
    assert sorted(actual) == sorted(expected)


def check_review(runner, action, step, last_contract, last_schema):
    before = snapshot()
    files = {
        path.relative_to(DRAFTS): data
        for path, data in before.items()
        if path.is_relative_to(DRAFTS) and data is not None
    }
    if action.startswith("list"):
        check_list(runner, files, action.partition("-")[2])
    elif action in ("interrupt", "overlap"):
        check_interleaved_list(runner, files, action)
    elif action == "preview":
        check_preview(runner, files)
    elif action == "missing":
        path = Path("pact/contracts/absent_draft.yaml")
        assert path not in files
        check_show(runner, files, path)
    elif action == "counterpart":
        # A schema-only scan need not have produced a matching contract.
        check_show(runner, files, contract(last_schema))
    elif action == "schema":
        assert schema(last_schema) in files
        check_show(runner, files, schema(last_schema))
    else:
        assert action in ("contract", "repeat")
        path = contract(last_contract)
        assert path in files
        output = check_show(runner, files, path)
        if action == "repeat":
            assert snapshot() == before
            assert check_show(runner, files, path) == output
    assert snapshot() == before, (step, action)


# Seed 11 reviews CompactBlock after only its schema has been drafted.
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6, 7, 8, 10, 11])
def test_draft_review_after_rename(runner, seed):
    models = list(MODELS)
    last_contract = last_schema = models[0]
    rename(last_contract)
    discover(runner, SCANS["both"], last_contract)
    model = models[1]
    rename(model)

    actions = random.Random(seed).choices(list(WEIGHTS), list(WEIGHTS.values()), k=50)
    for step, action in enumerate(actions, 1):
        if action == "rename":
            model = models[(models.index(model) + 1) % len(models)]
            rename(model)
        elif action in SCANS:
            tools = SCANS[action]
            discover(runner, tools, model)
            if "pact" in tools:
                last_contract = model
            if "ledger" in tools:
                last_schema = model
        else:
            check_review(runner, action, step, last_contract, last_schema)
