"""Behavior of the Ledger checker against local schema registries."""

import yaml

from cartographer.compatibility.ledger_checker import LedgerChecker
from cartographer.config.loader import CartographerConfig, StackConfig
from cartographer.models import Severity


def write_schema(path, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"fields": fields}), encoding="utf-8")


def test_tool_name():
    assert LedgerChecker().tool_name == "ledger"


def test_configured_registry_wins(tmp_path):
    configured = tmp_path / "schemas" / "chosen.yaml"
    write_schema(configured, [{"name": "code", "classification": "PUBLIC"}])
    write_schema(tmp_path / ".ledger" / "registry" / "other.yaml", [{"name": "id"}])
    config = CartographerConfig(stack=StackConfig(ledger_registry="schemas"))

    results = LedgerChecker().check(config, tmp_path)

    assert [r.target for r in results] == [str(configured)]


def test_registry_subdirectory_wins(tmp_path):
    ledger = tmp_path / ".ledger"
    schema = ledger / "registry" / "chosen.yaml"
    write_schema(schema, [{"name": "code", "classification": "PUBLIC"}])
    write_schema(ledger / "other.yaml", [{"name": "id"}])

    results = LedgerChecker().check(CartographerConfig(), tmp_path)

    assert [r.target for r in results] == [str(schema)]


def test_ledger_directory_fallback(tmp_path):
    schema = tmp_path / ".ledger" / "codes.yaml"
    write_schema(schema, [{"name": "code", "classification": "PUBLIC"}])

    results = LedgerChecker().check(CartographerConfig(), tmp_path)

    assert [r.target for r in results] == [str(schema)]


def test_missing_registry_is_informational(tmp_path):
    (result,) = LedgerChecker().check(CartographerConfig(), tmp_path)

    assert result.tool == "ledger"
    assert result.check_id == "ledger_registry_exists"
    assert result.status == "INFO"
    assert result.severity == Severity.INFO


def test_nested_schema_survives_malformed_yaml(tmp_path):
    registry = tmp_path / ".ledger" / "registry"
    schema = registry / "nested" / "codes.yaml"
    write_schema(schema, [{"name": "code", "classification": "PUBLIC"}])
    (registry / "broken.yaml").write_text("fields: [", encoding="utf-8")

    results = LedgerChecker().check(CartographerConfig(), tmp_path)

    assert [(r.target, r.check_id, r.status) for r in results] == [
        (str(schema), "all_fields_have_classification", "PASS"),
    ]


def test_classification_thresholds(tmp_path):
    registry = tmp_path / ".ledger" / "registry"
    complete = registry / "complete.yaml"
    half = registry / "half.yaml"
    majority = registry / "majority.yaml"
    classified = [
        {"name": "code", "classification": "PUBLIC"},
        {"name": "unit", "classification": "PUBLIC"},
    ]
    missing = [{"name": "size"}, {"name": "weight"}]
    write_schema(complete, classified)
    write_schema(half, classified + missing)
    write_schema(majority, classified[:1] + missing)

    results = LedgerChecker().check(CartographerConfig(), tmp_path)

    assert [r.check_id for r in results] == ["all_fields_have_classification"] * 3
    assert [(r.target, r.status, r.severity, r.message) for r in results] == [
        (str(complete), "PASS", Severity.FAIL, "all fields have classification"),
        (str(half), "WARN", Severity.WARN, "2 fields missing classification"),
        (str(majority), "FAIL", Severity.FAIL, "2 fields missing classification"),
    ]


def field_findings(tmp_path, fields):
    schema = tmp_path / ".ledger" / "registry" / "records.yaml"
    write_schema(schema, [{"classification": "PII", **field} for field in fields])
    results = LedgerChecker().check(CartographerConfig(), tmp_path)
    return schema, [
        (r.check_id, r.target, r.status, r.severity)
        for r in results
        if r.check_id != "all_fields_have_classification"
    ]


def test_conflict_requires_both_annotations(tmp_path):
    fields = [
        {
            "name": "locked",
            "annotations": ["gdpr_erasable", {"name": "immutable"}],
            "erasure_method": "anonymize",
        },
        {"name": "fixed", "immutable": True, "gdpr_erasable": False},
        {"name": "editable", "gdpr_erasable": True, "erasure_method": "anonymize"},
    ]

    schema, findings = field_findings(tmp_path, fields)

    assert findings == [
        ("no_annotation_conflicts", f"{schema}:locked", "FAIL", Severity.FAIL),
    ]


def test_missing_erasure_method(tmp_path):
    fields = [
        {"name": "label", "annotations": [{"name": "gdpr_erasable"}]},
        {"name": "note", "annotations": ["gdpr_erasable"], "erasure_method": "delete"},
        {"name": "code"},
    ]

    schema, findings = field_findings(tmp_path, fields)

    assert findings == [
        ("gdpr_erasable_has_erasure_method", f"{schema}:label", "WARN", Severity.WARN),
    ]


def test_missing_retention_policy(tmp_path):
    fields = [
        {"name": "rev", "audit_field": True},
        {"name": "time", "annotations": ["audit_field"], "retention_policy": "1y"},
        {"name": "code", "audit_field": False},
    ]

    schema, findings = field_findings(tmp_path, fields)

    assert findings == [
        ("audit_fields_have_retention_policy", f"{schema}:rev", "WARN", Severity.WARN),
    ]
