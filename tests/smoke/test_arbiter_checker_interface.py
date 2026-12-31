"""Check the registry checker interface against its sibling JSON contract."""

import ast
import json
from pathlib import Path

CONTRACT_DIR = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "src_cartographer_compatibility_arbiter_checker"
)
CONTRACT = json.loads((CONTRACT_DIR / "interface.json").read_text(encoding="utf-8"))
SOURCE = (CONTRACT_DIR / "interface.py").read_text(encoding="utf-8")
MODULE = ast.parse(SOURCE)
FUNCTIONS = {node.name: node for node in MODULE.body if isinstance(node, ast.FunctionDef)}


def test_declarations():
    classes = {node.name for node in MODULE.body if isinstance(node, ast.ClassDef)}
    assert classes == {item["name"] for item in CONTRACT["types"]}
    assert FUNCTIONS.keys() == {item["name"] for item in CONTRACT["functions"]}

    for function in CONTRACT["functions"]:
        node = FUNCTIONS[function["name"]]
        assert ast.unparse(node.args) == ", ".join(
            f"{arg['name']}: {arg['type_ref']}" for arg in function["inputs"]
        )
        assert ast.unparse(node.returns) == function["output_type"]


def test_module_invariants():
    header = SOURCE.split("# Module invariants:", 1)[1].split("\n\n", 1)[0]
    bullets = {line[1:].strip() for line in header.splitlines() if line.startswith("#")}
    assert bullets == {f"- {invariant}" for invariant in CONTRACT["invariants"]}


def section(name, heading):
    doc = ast.get_docstring(FUNCTIONS[name])
    assert doc
    _, marker, text = doc.partition(f"{heading}:")
    assert marker, f"{name} is missing {heading}"
    body = text.partition("\n\n")[0].partition("\nIdempotent:")[0]
    return [line.strip() for line in body.strip().splitlines()]


def test_postconditions():
    for function in CONTRACT["functions"]:
        expected = {f"- {item}" for item in function["postconditions"]}
        assert set(section(function["name"], "Postconditions")) == expected


def test_error_handling():
    check = next(item for item in CONTRACT["functions"] if item["name"] == "check")
    expected = []
    for error in check["error_cases"]:
        expected.append(
            f"- {error['name']} ({error['error_type']}): {error['condition']}"
        )
        expected.append(f"handling: {error['error_data']['handling']}")
    assert section("check", "Errors") == expected


def test_read_only_side_effects():
    assert CONTRACT["data_access"]["writes"] == []
    for function in CONTRACT["functions"]:
        expected = ", ".join(function["side_effects"]) or "none"
        assert section(function["name"], "Side effects") == [expected]
