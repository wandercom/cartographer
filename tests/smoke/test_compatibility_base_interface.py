"""Check the generated compatibility checker declarations against their contract."""

import ast
import json
from pathlib import Path

import pytest

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"
BASE = CONTRACTS / "src_cartographer_compatibility_base"
CONTRACT = json.loads((BASE / "interface.json").read_text(encoding="utf-8"))
SOURCE = (BASE / "interface.py").read_text(encoding="utf-8")
MODULE = ast.parse(SOURCE)
COMMENTS = [line[1:].strip() for line in SOURCE.splitlines() if line.startswith("#")]
CLASSES = {node.name: node for node in MODULE.body if isinstance(node, ast.ClassDef)}
FUNCTIONS = {
    node.name: node for node in MODULE.body if isinstance(node, ast.FunctionDef)
}
OPERATIONS = {item["name"]: item for item in CONTRACT["functions"]}


def test_required_declarations():
    types = {item["name"] for item in CONTRACT["types"]}
    assert types <= CLASSES.keys()
    assert OPERATIONS.keys() <= FUNCTIONS.keys()

    _assert_exports(COMMENTS, types)


def _assert_exports(comments, types):
    (exports,) = [line for line in comments if line.startswith("__all__")]
    key, value = exports.split("=", 1)
    assert key.strip() == "__all__"
    names = ast.literal_eval(value)
    assert set(names) == types | OPERATIONS.keys()


def test_abstract_checker():
    (checker,) = CONTRACT["types"]
    assert ast.get_docstring(CLASSES[checker["name"]]) == checker["description"]
    for invariant in CONTRACT["invariants"]:
        assert f"- {invariant}" in COMMENTS


def test_tool_name_guarantee():
    tool_name = FUNCTIONS["tool_name"]
    assert tool_name.returns is not None
    assert ast.unparse(tool_name.returns) == OPERATIONS["tool_name"]["output_type"]
    doc = ast.get_docstring(tool_name)
    assert doc is not None
    _assert_postconditions(doc)


def _entries(doc, heading):
    lines = doc.splitlines()
    assert lines.count(heading) == 1
    entries = []
    for line in lines[lines.index(heading) + 1 :]:
        if line and not line[0].isspace():
            break
        if line.strip():
            entries.append(line.strip())
    return entries


def _assert_postconditions(doc):
    assert _entries(doc, "Postconditions:") == [
        f"- {condition}" for condition in OPERATIONS["tool_name"]["postconditions"]
    ]
    for condition in OPERATIONS["tool_name"]["postconditions"]:
        assert f"- {condition}" in doc


def test_check_signature():
    check = FUNCTIONS["check"]
    operation = OPERATIONS["check"]
    expected = [f"{arg['name']}: {arg['type_ref']}" for arg in operation["inputs"]]
    assert ast.unparse(check.args) == ", ".join(expected)
    assert check.returns is not None
    assert ast.unparse(check.returns) == operation["output_type"]


@pytest.mark.parametrize("name", OPERATIONS)
def test_unimplemented_error(name):
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc is not None
    _assert_errors(name, doc)


def _assert_errors(name, doc):
    entries = []
    for error in OPERATIONS[name]["error_cases"]:
        expected = f"{error['name']} ({error['error_type']}): {error['condition']}"
        assert f"- {expected}" in doc
        entries.append(f"- {expected}")
    assert _entries(doc, "Errors:") == entries


@pytest.mark.parametrize("name", OPERATIONS)
def test_side_effects(name):
    (effect,) = OPERATIONS[name]["structured_side_effects"]
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc is not None
    _assert_effects(doc, effect)


def _assert_effects(doc, effect):
    assert f"Side effects: {effect['kind']}" in doc.splitlines()
    effects = [
        line.strip()
        for line in doc.splitlines()
        if line.strip().startswith("Side effects:")
    ]
    assert effects == [f"Side effects: {effect['kind']}"]


def test_reject_export_prefix():
    types = {item["name"] for item in CONTRACT["types"]}
    _assert_exports(COMMENTS, types)
    renamed = [line.replace("__all__", "__all__extra") for line in COMMENTS]
    with pytest.raises(AssertionError):
        _assert_exports(renamed, types)


def test_reject_empty_name_exception():
    doc = ast.get_docstring(FUNCTIONS["tool_name"])
    assert doc is not None
    _assert_postconditions(doc)
    (condition,) = OPERATIONS["tool_name"]["postconditions"]
    changed = doc.replace(condition, condition + " or an empty string")
    with pytest.raises(AssertionError):
        _assert_postconditions(changed)


@pytest.mark.parametrize("name", OPERATIONS)
def test_reject_error_contradiction(name):
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc is not None
    _assert_errors(name, doc)
    (error,) = OPERATIONS[name]["error_cases"]
    condition = error["condition"]
    changed = doc.replace(
        condition, condition + " but NotImplementedError is never raised"
    )
    with pytest.raises(AssertionError):
        _assert_errors(name, changed)


@pytest.mark.parametrize("name", OPERATIONS)
def test_reject_conflicting_effects(name):
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc is not None
    (effect,) = OPERATIONS[name]["structured_side_effects"]
    _assert_effects(doc, effect)
    with pytest.raises(AssertionError):
        _assert_effects(doc + "\nSide effects: writes", effect)
