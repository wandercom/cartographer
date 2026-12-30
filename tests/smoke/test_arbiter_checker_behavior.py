"""Registry selection and file checks for Arbiter compatibility reports."""

from pathlib import Path

import pytest

from cartographer.compatibility.arbiter_checker import ArbiterChecker
from cartographer.config.loader import CartographerConfig
from cartographer.models import Severity


def test_tool_name():
    assert ArbiterChecker().tool_name == "arbiter"


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("custom", "custom"),
        (None, ".arbiter/registry"),
        (None, ".arbiter"),
    ],
    ids=["relative", "nested", "fallback"],
)
def test_registry_selection(tmp_path, configured, expected):
    config = CartographerConfig()
    config.stack.arbiter_registry = configured
    if configured:
        (tmp_path / ".arbiter/registry").mkdir(parents=True)
    registry = tmp_path / expected
    registry.mkdir(parents=True)
    graph = registry / "access_graph.json"
    graph.write_text("{}", encoding="utf-8")

    (result,) = ArbiterChecker().check(config, tmp_path)

    assert result.status == "PASS"
    assert Path(result.target) == graph


def test_missing_registry(tmp_path):
    (result,) = ArbiterChecker().check(CartographerConfig(), tmp_path)

    assert result.tool == "arbiter"
    assert result.check_id == "arbiter_registry_exists"
    assert result.severity == Severity.INFO
    assert result.status == "INFO"


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / ".arbiter" / "registry"
    path.mkdir(parents=True)
    return path


def test_project_graph_without_ledger(tmp_path, registry):
    graph = tmp_path / "access_graph.json"
    graph.write_text("{}", encoding="utf-8")

    (result,) = ArbiterChecker().check(CartographerConfig(), tmp_path)

    assert Path(result.target) == graph
    assert result.status == "PASS"


def test_project_ledger_after_missing_graph(tmp_path, registry):
    ledger = tmp_path / "trust_ledger.json"
    ledger.write_text("[]", encoding="utf-8")

    results = ArbiterChecker().check(CartographerConfig(), tmp_path)

    assert {Path(r.target).name: r.status for r in results} == {
        "access_graph.json": "FAIL",
        "trust_ledger.json": "PASS",
    }


@pytest.mark.parametrize(
    ("filename", "other"),
    [
        ("access_graph.json", "trust_ledger.json"),
        ("trust_ledger.json", "access_graph.json"),
    ],
    ids=["graph", "ledger"],
)
@pytest.mark.parametrize("problem", ["malformed", "unreadable"])
def test_invalid_registry_file(tmp_path, registry, filename, other, problem):
    # A valid project copy must not mask a bad registry file.
    (tmp_path / filename).write_text("{}", encoding="utf-8")
    (registry / other).write_text("{}", encoding="utf-8")
    bad_file = registry / filename
    if problem == "malformed":
        bad_file.write_text("{", encoding="utf-8")
    else:
        bad_file.mkdir()

    results = ArbiterChecker().check(CartographerConfig(), tmp_path)

    by_name = {Path(r.target).name: r for r in results}
    assert by_name[other].status == "PASS"
    assert by_name[filename].status == "FAIL"
    if problem == "malformed":
        assert by_name[filename].message == "Invalid JSON"
