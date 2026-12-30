"""Source inventories across edits to several roots and their exclusions."""

import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner


ROOTS = ("src", "lib", "app", "extra")
DEFAULT_EXCLUSIONS = ("node_modules", ".venv", "dist", "build")
OUTPUT_DIRS = (*DEFAULT_EXCLUSIONS, "generated")
LANGUAGES = {".rs": "rust", ".cs": "csharp"}
INITIAL = {
    Path("src/generated.rs"): "Edge",
    Path("lib/generated.rs/inner.cs"): "Inner",
    Path("lib/buildings/base.rs"): "Base",
    Path("app/leaf.cs"): "Leaf",
    Path("src/build/copy.rs"): "Copy",
    Path("lib/nested/dist/stub.cs"): "Stub",
    Path("extra/other.rs"): "Other",
}
WEIGHTS = {
    "generate": 12,
    "neighbor": 10,
    "move": 8,
    "delete": 6,
    "roots": 8,
    "exclude": 8,
    "languages": 7,
    "missing": 6,
    "repeat": 7,
    "interrupted": 6,
    "parallel": 6,
    "defaults": 6,
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    root = tmp_path.resolve() / "project"
    root.mkdir()
    return root


def source(path, name):
    if path.suffix == ".part":
        return f"pub struct {name}".encode()
    if path.suffix == ".rs":
        declaration = f"pub struct {name};"
    else:
        declaration = f"public class {name} {{}}"
    return f"{declaration}\n// PACT:{name}:read\n".encode()


def write_source(project, path, name):
    target = project / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source(path, name))


def assert_discovery(project, files, settings, action):
    from cartographer.cli.main import main

    config = yaml.safe_dump({"targets": {"source": settings}}).encode()
    config_path = project / "cartographer.yaml"
    config_path.write_bytes(config)
    with chdir(project):
        result = CliRunner().invoke(
            main,
            ["discover", "--no-live", "--only", "sentinel,constrain"],
            catch_exceptions=False,
        )
    assert result.exit_code == 0, result.output
    assert config_path.read_bytes() == config, action

    # Select from the recorded edits, independently of the directory walk.
    roots = settings.get("dirs", ROOTS[:3])
    languages = settings.get("languages", LANGUAGES.values())
    excluded = set(settings.get("exclude", DEFAULT_EXCLUSIONS))
    references = Counter()
    declarations = Counter()
    for path, name in files.items():
        assert (project / path).read_bytes() == source(path, name), action
        if path.parts[0] not in roots or LANGUAGES.get(path.suffix) not in languages:
            continue
        if excluded.intersection(path.parent.parts):
            continue
        references[path, f"PACT:{name}:read", name, "read", 2] += 1
        declarations[path, name.lower()] += 1

    drafts = project / ".cartographer" / "drafts"
    manifest = drafts / "sentinel" / "manifest_draft.json"
    component_map = drafts / "constrain" / "component_map_draft.yaml"
    entries = json.loads(manifest.read_bytes())["entries"]
    components = yaml.safe_load(component_map.read_bytes())["components"]

    def relative(row):
        return (project / row["source_file"]).relative_to(project)

    actual_references = Counter(
        (relative(e), e["pact_key"], e["component_id"], e["method_id"], e["line"])
        for e in entries
    )
    actual_declarations = Counter((relative(c), c["name"]) for c in components)
    assert actual_references == references, action
    assert actual_declarations == declarations, action


def test_nested_exclusions_across_roots(project):
    files = {}
    for index, root in enumerate(ROOTS):
        files[Path(root, "nested/generated/a/b/item.rs")] = f"Hidden{index}"
        files[Path(root, "nested/generated_sources/item.rs")] = f"Visible{index}"
    for path, name in files.items():
        write_source(project, path, name)
    settings = {"dirs": list(ROOTS), "exclude": ["generated"]}
    assert_discovery(project, files, settings, "nested outputs")


def test_replacing_default_exclusions(project):
    for path, name in INITIAL.items():
        write_source(project, path, name)
    for excluded in (["generated"], [], ["build", "dist"]):
        assert_discovery(project, INITIAL, {"exclude": excluded}, excluded)


def edit_sources(project, files, kind, rng, index):
    root = rng.choice(ROOTS)
    suffix = rng.choice(list(LANGUAGES))
    folder = rng.choice(OUTPUT_DIRS)
    name = f"Item{index}"
    filename = f"part{rng.randrange(3)}{suffix}"
    if kind in ("move", "delete"):
        added = [path for path in files if path not in INITIAL]
        if not added:
            return
        old = rng.choice(added)
        if kind == "delete":
            (project / old).unlink()
            del files[old]
        else:
            in_output = any(part in OUTPUT_DIRS for part in old.parent.parts)
            dest = "kept" if in_output else folder
            path = Path(root, dest, old.name)
            (project / path).parent.mkdir(parents=True, exist_ok=True)
            (project / old).replace(project / path)
            files[path] = files.pop(old)
    elif kind == "parallel":
        left, right = rng.sample(ROOTS, 2)
        pair = {
            Path(left, folder, filename): name + "Left",
            Path(right, folder, filename): name + "Right",
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(write_source, project, path, label)
                for path, label in pair.items()
            ]
            for job in jobs:
                job.result()
        files.update(pair)
    else:
        if kind == "neighbor":
            folder += "s"
        if kind == "interrupted":
            filename += ".part"
        path = Path(root, "nested", folder, "a", "b", filename)
        write_source(project, path, name)
        files[path] = name


@pytest.mark.parametrize("seed", range(1, 11))
def test_source_inventory_after_edits(project, seed):
    files = INITIAL.copy()
    for path, name in files.items():
        write_source(project, path, name)
    settings = {}
    assert_discovery(project, files, settings, (seed, "initial"))
    actions = random.Random(seed)
    for step in range(1, 51):
        kind = actions.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
        rng = random.Random(actions.getrandbits(32))
        if kind == "roots":
            settings["dirs"] = rng.sample(ROOTS, rng.randint(2, len(ROOTS)))
        elif kind == "exclude":
            count = rng.randint(0, len(OUTPUT_DIRS))
            settings["exclude"] = rng.sample(OUTPUT_DIRS, count)
        elif kind == "languages":
            count = rng.randint(1, len(LANGUAGES))
            settings["languages"] = rng.sample(list(LANGUAGES.values()), count)
        elif kind == "defaults":
            settings.clear()
        elif kind not in ("missing", "repeat"):
            edit_sources(project, files, kind, rng, step)

        current = settings.copy()
        if kind == "missing":
            current["dirs"] = ["missing", *settings.get("dirs", ROOTS[:3])]
        for _ in range(2 if kind == "repeat" else 1):
            assert_discovery(project, files, current, (seed, step, kind))
