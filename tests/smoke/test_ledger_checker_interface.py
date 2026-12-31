"""Published guarantees of the Ledger checker in both interface formats."""

import ast
import json
from pathlib import Path


CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "src_cartographer_compatibility_ledger_checker"
)
SOURCE = (CONTRACT / "interface.py").read_text(encoding="utf-8")
SPEC = json.loads((CONTRACT / "interface.json").read_text(encoding="utf-8"))
FUNCTIONS = {item["name"]: item for item in SPEC["functions"]}
DOCS = {
    node.name: ast.get_docstring(node) or ""
    for node in ast.parse(SOURCE).body
    if isinstance(node, ast.FunctionDef)
}


def assert_invariant(statement):
    assert statement in SPEC["invariants"]
    comments = SOURCE.partition("# Module invariants:")[2].partition("\n\n")[0]
    bullets = [line.removeprefix("#").strip() for line in comments.splitlines()]
    assert f"- {statement}" in bullets


def assert_postcondition(function, statement):
    assert statement in FUNCTIONS[function]["postconditions"]
    section = DOCS[function].partition("Postconditions:")[2].partition("\n\n")[0]
    assert f"- {statement}" in [line.strip() for line in section.splitlines()]


def test_registry_search_order():
    assert_invariant(
        "Registry search order: config.stack.ledger_registry, .ledger/registry, .ledger"
    )
    order = (
        "First checks config.stack.ledger_registry, then falls back to "
        "'.ledger/registry' and '.ledger'"
    )
    assert order in FUNCTIONS["_find_registry"]["description"]
    assert order in DOCS["_find_registry"]
    assert_postcondition(
        "_find_registry", "Checks config.stack.ledger_registry first if present"
    )
    assert_postcondition(
        "_find_registry", "Falls back to '.ledger/registry' then '.ledger' in base_dir"
    )


def test_nonempty_results():
    assert_invariant("check() always returns at least one CheckResult")
    assert_postcondition(
        "check", "Returns a non-empty list containing at least one CheckResult"
    )


def test_missing_registry_info():
    assert_postcondition(
        "check",
        "If no registry found, returns single INFO CheckResult "
        "with check_id 'ledger_registry_exists'",
    )


def test_classification_threshold():
    assert_invariant(
        "Classification FAIL severity when missing_classification "
        "> len(fields) // 2, otherwise WARN"
    )


def test_annotation_conflicts_fail():
    assert_invariant(
        "Annotation conflicts between gdpr_erasable and immutable "
        "always result in FAIL severity"
    )
    assert_postcondition(
        "check", "Annotation conflicts create FAIL results for conflicting fields"
    )


def test_policy_severity():
    assert_invariant("GDPR and audit policy violations result in WARN severity")


def test_missing_erasure_method_warns():
    assert_postcondition(
        "check", "GDPR erasable fields without erasure_method create WARN results"
    )


def test_missing_retention_policy_warns():
    assert_postcondition(
        "check", "Audit fields without retention_policy create WARN results"
    )
