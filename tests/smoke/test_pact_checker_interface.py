"""Check the Pact checker declarations and documentation against their contract."""

import ast
import json
import re
from pathlib import Path

import pytest


CONTRACT_DIR = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "src_cartographer_compatibility_pact_checker"
)
CONTRACT = json.loads((CONTRACT_DIR / "interface.json").read_text(encoding="utf-8"))
FUNCTIONS = {function["name"]: function for function in CONTRACT["functions"]}
SOURCE = (CONTRACT_DIR / "interface.py").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def interface():
    return ast.parse(SOURCE)


@pytest.fixture(scope="module")
def declarations(interface):
    return {
        node.name: node for node in interface.body if isinstance(node, ast.FunctionDef)
    }


def test_declarations(interface, declarations):
    classes = {node.name for node in interface.body if isinstance(node, ast.ClassDef)}
    assert classes == {item["name"] for item in CONTRACT["types"]}
    assert declarations.keys() == FUNCTIONS.keys()

    for name, function in FUNCTIONS.items():
        node = declarations[name]
        inputs = [f"{arg['name']}: {arg['type_ref']}" for arg in function["inputs"]]
        assert ast.unparse(node.args) == ", ".join(inputs)
        assert node.returns is not None
        assert ast.unparse(node.returns) == function["output_type"]


def _assert_invariants(source):
    lines = source.splitlines()
    heading = "# Module invariants:"
    assert lines.count(heading) == 1
    invariants = []
    for line in lines[lines.index(heading) + 1 :]:
        match = re.fullmatch(r"# +- +(.+)", line)
        if not match:
            break
        invariants.append(match.group(1))
    assert set(invariants) == set(CONTRACT["invariants"])


def test_module_invariants():
    _assert_invariants(SOURCE)


def test_invariant_location():
    footer = "\n# Notes:\n"
    bullets = [f"#   - {rule}\n" for rule in CONTRACT["invariants"]]
    header = "# Module invariants:\n" + "".join(bullets[:-1])
    _assert_invariants(header + bullets[-1] + footer + "#   - Unrelated note\n")
    with pytest.raises(AssertionError):
        _assert_invariants(header + footer + bullets[-1])


def _section(node, heading):
    doc = ast.get_docstring(node)
    assert doc
    assert doc.splitlines().count(heading) <= 1
    for block in doc.split("\n\n"):
        title, _, body = block.partition("\n")
        if title == heading:
            return [line.strip() for line in body.splitlines()]
    return []


@pytest.mark.parametrize("name", FUNCTIONS)
def test_conditions(declarations, name):
    for key in ("preconditions", "postconditions"):
        expected = [f"- {rule}" for rule in FUNCTIONS[name][key]]
        assert _section(declarations[name], f"{key.capitalize()}:") == expected


@pytest.mark.parametrize("name", FUNCTIONS)
def test_errors(declarations, name):
    expected = []
    for error in FUNCTIONS[name]["error_cases"]:
        expected.append(
            f"- {error['name']} ({error['error_type']}): {error['condition']}"
        )
        for key, value in error["error_data"].items():
            expected.append(f"{key}: {value}")
    assert _section(declarations[name], "Errors:") == expected


def _assert_side_effects(node, function):
    doc = ast.get_docstring(node)
    assert doc
    effects = ", ".join(function["side_effects"]) or "none"
    assert sum(line.startswith("Side effects:") for line in doc.splitlines()) == 1
    assert f"Side effects: {effects}" in doc.splitlines()


def test_side_effects(declarations):
    for name, function in FUNCTIONS.items():
        _assert_side_effects(declarations[name], function)


def test_conflicting_documentation(declarations):
    node = declarations["check"]
    doc = ast.get_docstring(node)
    assert doc
    _assert_side_effects(node, FUNCTIONS["check"])
    assert _section(node, "Errors:")

    def amended(extra):
        return ast.parse(f"def check():\n    {doc + extra!r}").body[0]

    with pytest.raises(AssertionError):
        _section(amended("\n\nErrors:\n  - No errors"), "Errors:")
    with pytest.raises(AssertionError):
        _assert_side_effects(amended("\nSide effects: none"), FUNCTIONS["check"])
