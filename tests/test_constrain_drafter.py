"""Acceptance tests for draft files produced from discovery results."""

import pytest
import yaml

from cartographer.drafters.constrain_drafter import ConstrainDrafter
from cartographer.models import (
    DiscoveredComponent,
    DiscoveredEnvVar,
    DiscoveredModel,
    DiscoveredSensitiveField,
    DiscoveryResult,
)


@pytest.fixture
def model():
    return DiscoveredModel(name="Record", source_file="records.py", line=1)


def sensitive_field(line, classification="PII"):
    return DiscoveredSensitiveField(
        field_name=f"field_{line}",
        source_file="records.py",
        line=line,
        pattern_matched="field_",
        classification_hint=classification,
    )


def draft(tmp_path, **findings):
    ConstrainDrafter().draft(DiscoveryResult(**findings), tmp_path)
    return tmp_path / "constrain"


def read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_returns_all_written_paths(tmp_path, model):
    result = DiscoveryResult(models=[model], sensitive_fields=[sensitive_field(2)])
    paths = ConstrainDrafter().draft(result, tmp_path)

    directory = tmp_path / "constrain"
    assert paths == [
        directory / "prompt_draft.md",
        directory / "component_map_draft.yaml",
        directory / "constraints_draft.yaml",
        directory / "trust_policy_draft.yaml",
        directory / "schema_hints_draft.yaml",
    ]
    assert set(paths) == {path for path in directory.iterdir() if path.is_file()}


def test_prompt_closes_with_draft_warning(tmp_path):
    prompt = (draft(tmp_path) / "prompt_draft.md").read_text(encoding="utf-8")
    closing = prompt.strip().splitlines()[-1]
    assert "draft" in closing
    assert "not a substitute for running Constrain" in closing


def test_prompt_lists_first_30_components(tmp_path):
    components = [
        DiscoveredComponent(name=f"Unit{i:02}", source_file="units.py", line=i)
        for i in range(1, 32)
    ]
    directory = draft(tmp_path, components=components)
    prompt = (directory / "prompt_draft.md").read_text(encoding="utf-8")
    entries = [line for line in prompt.splitlines() if line.startswith("- ")]
    assert len(entries) == 30
    for component, entry in zip(components[:30], entries, strict=True):
        assert component.name in entry


def test_component_map_is_marked_as_draft(tmp_path):
    component_map = read_yaml(draft(tmp_path) / "component_map_draft.yaml")
    assert component_map["_draft"] is True


def test_no_constraints_without_sensitive_fields(tmp_path):
    directory = draft(tmp_path)
    assert not (directory / "constraints_draft.yaml").exists()


def test_sensitive_field_protection_is_mandatory(tmp_path):
    directory = draft(tmp_path, sensitive_fields=[sensitive_field(2)])
    constraints = read_yaml(directory / "constraints_draft.yaml")
    assert [rule["severity"] for rule in constraints] == ["must"]


def test_trust_floor(tmp_path):
    policy = read_yaml(draft(tmp_path) / "trust_policy_draft.yaml")
    assert policy["trust"]["floor"] == 0.15


def test_trust_classifications_are_sorted_and_distinct(tmp_path):
    fields = [
        sensitive_field(2, "PII"),
        sensitive_field(3, "AUTH"),
        sensitive_field(4, "PII"),
    ]
    directory = draft(tmp_path, sensitive_fields=fields)
    policy = read_yaml(directory / "trust_policy_draft.yaml")
    assert policy["classifications"] == ["AUTH", "PII"]


def test_trust_defaults_to_public(tmp_path):
    policy = read_yaml(draft(tmp_path) / "trust_policy_draft.yaml")
    assert policy["classifications"] == ["PUBLIC"]


def test_model_alone_generates_schema_hints(tmp_path, model):
    directory = draft(tmp_path, models=[model])
    assert (directory / "schema_hints_draft.yaml").is_file()


def test_environment_alone_lists_only_identified_backends(tmp_path):
    variables = [
        DiscoveredEnvVar(name="MODE", source_file="config.py", line=1),
        DiscoveredEnvVar(
            name="STORE_PATH", source_file="config.py", line=2, backend_hint="file"
        ),
    ]
    directory = draft(tmp_path, env_vars=variables)
    hints = read_yaml(directory / "schema_hints_draft.yaml")
    backends = hints["storage_backends"]
    assert [(b["env_var"], b["type"]) for b in backends] == [("STORE_PATH", "file")]


def test_schema_keeps_first_50_field_hints(tmp_path, model):
    fields = [sensitive_field(i) for i in range(1, 52)]
    directory = draft(tmp_path, models=[model], sensitive_fields=fields)
    hints = read_yaml(directory / "schema_hints_draft.yaml")
    assert [hint["field"] for hint in hints["field_hints"]] == [
        field.field_name for field in fields[:50]
    ]
