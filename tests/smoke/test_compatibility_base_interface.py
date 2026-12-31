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

    (exports,) = [line for line in COMMENTS if line.startswith("__all__")]
    names = ast.literal_eval(exports.split("=", 1)[1])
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
    for error in OPERATIONS[name]["error_cases"]:
        expected = f"{error['name']} ({error['error_type']}): {error['condition']}"
        assert f"- {expected}" in doc


@pytest.mark.parametrize("name", OPERATIONS)
def test_side_effects(name):
    (effect,) = OPERATIONS[name]["structured_side_effects"]
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc is not None
    assert f"Side effects: {effect['kind']}" in doc.splitlines()
