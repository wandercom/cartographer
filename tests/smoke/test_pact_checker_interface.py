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


def test_module_invariants():
    invariants = re.findall(r"^# +- +(.+)$", SOURCE, re.MULTILINE)
    assert set(invariants) == set(CONTRACT["invariants"])


def _section(node, heading):
    doc = ast.get_docstring(node)
    assert doc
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


@pytest.mark.parametrize("name", ["check", "_check_contracts", "_check_source"])
def test_errors(declarations, name):
    expected = []
    for error in FUNCTIONS[name]["error_cases"]:
        expected.append(
            f"- {error['name']} ({error['error_type']}): {error['condition']}"
        )
        for key, value in error["error_data"].items():
            expected.append(f"{key}: {value}")
    assert _section(declarations[name], "Errors:") == expected


def test_side_effects(declarations):
    for name, function in FUNCTIONS.items():
        doc = ast.get_docstring(declarations[name])
        assert doc
        effects = ", ".join(function["side_effects"]) or "none"
        assert f"Side effects: {effects}" in doc.splitlines()
