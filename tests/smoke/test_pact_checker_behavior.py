"""Behavior checks for Pact contract and Python source findings."""

from cartographer.compatibility.pact_checker import PactChecker
from cartographer.config.loader import CartographerConfig


def write_file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")


def findings(results):
    return {(r.target, r.check_id, r.status, r.severity.value) for r in results}


def test_tool_name():
    assert PactChecker().tool_name == "pact"


def test_contract_directory_precedence(tmp_path):
    for directory in ("pact", "contracts", ".pact"):
        contract = tmp_path / directory / "record.yaml"
        write_file(contract, "{}\n")

        results = PactChecker().check(CartographerConfig(), tmp_path)

        assert {result.target for result in results} == {str(contract)}


def test_nested_contracts_continue_after_invalid_yaml(tmp_path):
    contracts = tmp_path / "contracts" / "nested"
    invalid = contracts / "01-invalid.yaml"
    valid = contracts / "02-valid.yaml"
    write_file(invalid, "data_access: [\n")
    write_file(valid, "data_access: {rationale: read totals}\nauthority: {}\n")

    results = PactChecker().check(CartographerConfig(), tmp_path)

    assert results
    assert results[0].target == str(invalid)
    assert results[0].check_id == "contract_valid_yaml"
    assert results[0].status == results[0].severity == "FAIL"
    assert any(r.target == str(valid) and r.status == "PASS" for r in results)


def test_missing_contract_fields_fail(tmp_path):
    write_file(tmp_path / "contracts" / "empty.yaml", "{}\n")

    results = PactChecker().check(CartographerConfig(), tmp_path)

    assert {(r.check_id, r.status, r.severity.value) for r in results} == {
        ("contract_has_data_access", "FAIL", "FAIL"),
        ("contract_has_authority", "FAIL", "FAIL"),
    }


def test_trimmed_rationale_boundary(tmp_path):
    contracts = tmp_path / "contracts"
    short = contracts / "short.yaml"
    enough = contracts / "enough.yaml"
    for path, rationale in ((short, "  read rows  "), (enough, "read items")):
        write_file(path, f'data_access:\n  rationale: "{rationale}"\nauthority: {{}}\n')

    results = PactChecker().check(CartographerConfig(), tmp_path)

    assert findings(r for r in results if r.status != "PASS") == {
        (str(short), "contract_data_access_rationale_not_vague", "WARN", "WARN"),
    }
    passed = {(r.target, r.check_id) for r in results if r.status == "PASS"}
    assert (str(enough), "contract_has_data_access") in passed


def test_excluded_python_files_have_no_findings(tmp_path):
    config = CartographerConfig()
    config.targets.source.exclude = ["generated"]
    excluded = tmp_path / "src" / "generated" / "record.py"
    write_file(excluded, "class Record:\n    pass\n")

    assert PactChecker().check(config, tmp_path) == []


def test_function_modules_use_configured_key_pattern(tmp_path):
    config = CartographerConfig()
    config.compatibility.pact_key_format = r"KEY-\d+"
    src = tmp_path / "src"
    function = "def total():\n    return 0\n"
    write_file(src / "custom.py", 'KEY = "KEY-42"\n' + function)
    write_file(src / "default.py", 'KEY = "PACT:Rows:total"\n' + function)
    write_file(src / "missing.py", function)

    results = PactChecker().check(config, tmp_path)

    assert findings(results) == {
        (str(src / "default.py"), "source_has_pact_key", "FAIL", "FAIL"),
        (str(src / "missing.py"), "source_has_pact_key", "FAIL", "FAIL"),
    }


def test_missing_handler_severities(tmp_path):
    src = tmp_path / "src"
    for name, params in (("neither.py", "self"), ("event.py", "self, event_handler")):
        write_file(
            src / name,
            "class Record:\n"
            f"    def __init__({params}):\n"
            '        self.key = "PACT:Record:init"\n',
        )

    results = PactChecker().check(CartographerConfig(), tmp_path)

    assert findings(results) == {
        (str(src / "neither.py"), "source_has_event_handler", "FAIL", "FAIL"),
        (str(src / "event.py"), "source_has_log_handler", "WARN", "WARN"),
    }
