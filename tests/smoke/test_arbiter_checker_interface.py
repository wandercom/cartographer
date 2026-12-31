"""Check the registry checker interface against its sibling JSON contract."""

import ast
import json
from pathlib import Path

import pytest

CONTRACT_DIR = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "src_cartographer_compatibility_arbiter_checker"
)
CONTRACT = json.loads((CONTRACT_DIR / "interface.json").read_text(encoding="utf-8"))
SOURCE = (CONTRACT_DIR / "interface.py").read_text(encoding="utf-8")
MODULE = ast.parse(SOURCE)


def declarations(module):
    functions = {}
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert node.name not in functions, f"duplicate {node.name}"
            functions[node.name] = node
    return functions


def signature(inputs):
    parameters = []
    for arg in inputs:
        parameter = f"{arg['name']}: {arg['type_ref']}"
        if not arg["required"]:
            parameter += "=" + (arg["default"] or "None")
        parameters.append(parameter)
    return ast.parse(f"def stub({', '.join(parameters)}): ...").body[0].args


def test_declarations():
    classes = {node.name for node in MODULE.body if isinstance(node, ast.ClassDef)}
    assert classes == {item["name"] for item in CONTRACT["types"]}
    functions = declarations(MODULE)
    assert functions.keys() == {item["name"] for item in CONTRACT["functions"]}

    for function in CONTRACT["functions"]:
        node = functions[function["name"]]
        assert isinstance(node, ast.FunctionDef)
        expected = signature(function["inputs"])
        assert ast.unparse(node.args) == ast.unparse(expected)
        assert ast.dump(node.args) == ast.dump(expected)
        assert ast.unparse(node.returns) == function["output_type"]


def test_module_invariants():
    header = SOURCE.split("# Module invariants:", 1)[1].split("\n\n", 1)[0]
    bullets = {line[1:].strip() for line in header.splitlines() if line.startswith("#")}
    assert bullets == {f"- {invariant}" for invariant in CONTRACT["invariants"]}


def section(name, heading):
    doc = ast.get_docstring(declarations(MODULE)[name])
    return parse_section(doc, name, heading)


def parse_section(doc, name, heading):
    assert doc
    headings = {"Preconditions", "Postconditions", "Errors", "Side effects", "Idempotent"}
    current = None
    found = False
    lines = []
    for line in doc.splitlines():
        title, colon, value = line.partition(":")
        if colon and title in headings:
            current = title
            if current == heading:
                assert not found, f"{name} has duplicate {heading}"
                found = True
            line = value
        line = line.strip()
        if current != heading or not line:
            continue
        if heading == "Postconditions" and lines and not line.startswith("- "):
            lines[-1] += " " + line
        else:
            lines.append(line)
    assert found, f"{name} is missing {heading}"
    return lines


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


@pytest.mark.parametrize("prefix", ["", "async "])
def test_shadowed_check(prefix):
    original = "def check(): ..."
    assert list(declarations(ast.parse(original))) == ["check"]
    with pytest.raises(AssertionError, match="duplicate check"):
        declarations(ast.parse(f"{original}\n{prefix}def check(): ..."))


def test_write_after_blank_line():
    doc = "Side effects: none\n\nWrites to filesystem\nIdempotent: no"
    assert parse_section(doc, "check", "Side effects") == [
        "none",
        "Writes to filesystem",
    ]
    control = "Side effects: none\nIdempotent: no"
    assert parse_section(control, "check", "Side effects") == ["none"]


@pytest.mark.parametrize("separator", [" ", "\n    "])
def test_wrapped_postcondition(separator):
    doc = f"Postconditions:\n  - Returns non-empty{separator}list of CheckResult objects"
    assert parse_section(doc, "check", "Postconditions") == [
        "- Returns non-empty list of CheckResult objects"
    ]


@pytest.mark.parametrize(
    "required, default, expected",
    [(True, "", "base_dir: Path"), (False, "None", "base_dir: Path=None")],
)
def test_parameter_defaults(required, default, expected):
    arg = {
        "name": "base_dir",
        "type_ref": "Path",
        "required": required,
        "default": default,
    }
    assert ast.unparse(signature([arg])) == expected
