"""Independent acceptance tests for the public source-only discovery command."""

import json
from contextlib import chdir

import pytest
import yaml
from click.testing import CliRunner


@pytest.fixture
def project(tmp_path):
    root = tmp_path.resolve() / "project"
    root.mkdir()
    return root


def write_files(root, files):
    for relative, contents in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")


def discover(project, **source_settings):
    from cartographer.cli.main import main

    if source_settings:
        config = {"targets": {"source": source_settings}}
        write_files(project, {"cartographer.yaml": yaml.safe_dump(config)})

    home = project.parent / "home"
    home.mkdir()
    runner = CliRunner(
        env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    )
    with chdir(project):
        result = runner.invoke(main, ["discover", "--no-live"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return project / ".cartographer" / "drafts"


def read_yaml(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# Class names and literal component IDs differ on purpose. A guessed key
# from a declaration cannot stand in for the literal the operator must review.
SOURCES = {
    "src/HarborGauge.php": (
        '<?php\n\nclass HarborGauge {\n    public const KEY = "PACT:Berth:assign";\n}\n'
    ),
    "lib/buildings/trail.rs": (
        "pub struct TrailBeacon {\n    pub height: u32,\n}\n\n"
        'pub const KEY: &str = "PACT:Path:trace";\n'
    ),
    "app/SignalFlag.cs": (
        "public class SignalFlag\n{\n"
        '    public const string Key = "PACT:Bridge:raise";\n'
        "}\n"
    ),
    "src/tide.ts": '\nexport const key = "PACT:Tide:read";\n',
    "lib/mooring.js": '"use strict";\nconst key = "PACT:Mooring:tieOff";\n',
    "src/DockLog.java": (
        "public class DockLog {\n"
        '    static final String KEY = "PACT:DockLog:recordArrival";\n'
        "}\n"
    ),
    "lib/ferry.py": '"""Ferry timetable."""\n\nKEY = "PACT:Fare:quote"\n',
    "app/office.rb": 'class HarborOffice\n  KEY = "PACT:Cargo:weigh"\nend\n',
    "src/light.go": 'package quay\n\nconst key = "PACT:Light:dim"\n',
}

# Direct oracle from the literals and their one-based positions above.
REFERENCES = {
    "php": ("PACT:Berth:assign", "src/HarborGauge.php", 4),
    "rust": ("PACT:Path:trace", "lib/buildings/trail.rs", 5),
    "csharp": ("PACT:Bridge:raise", "app/SignalFlag.cs", 3),
    "typescript": ("PACT:Tide:read", "src/tide.ts", 2),
    "javascript": ("PACT:Mooring:tieOff", "lib/mooring.js", 2),
    "java": ("PACT:DockLog:recordArrival", "src/DockLog.java", 2),
    "python": ("PACT:Fare:quote", "lib/ferry.py", 3),
    "ruby": ("PACT:Cargo:weigh", "app/office.rb", 2),
    "go": ("PACT:Light:dim", "src/light.go", 3),
}

DECLARATIONS = {"php": "HarborGauge", "rust": "TrailBeacon", "csharp": "SignalFlag"}


def excluded_source(language):
    """Give excluded files the same discoverable syntax and distinct findings."""
    key, filename, _ = REFERENCES[language]
    contents = SOURCES[filename].replace(key, key + "Ignored")
    if language in DECLARATIONS:
        name = DECLARATIONS[language]
        contents = contents.replace(name, "Ignored" + name)
    return contents


def assert_references(project, drafts, source_root, selected):
    manifest = drafts / "sentinel" / "manifest_draft.json"
    entries = json.loads(manifest.read_text(encoding="utf-8"))["entries"]
    assert all(type(entry["line"]) is int for entry in entries)
    actual = {
        (
            entry["pact_key"],
            entry["component_id"],
            entry["method_id"],
            (project / entry["source_file"]).resolve(),
            entry["line"],
        )
        for entry in entries
    }
    expected = set()
    for language in selected:
        key, filename, line = REFERENCES[language]
        _, component, method = key.split(":")
        expected.add((key, component, method, source_root / filename, line))
    assert actual == expected


def assert_declarations(project, drafts, source_root, selected, excluded):
    component_map = drafts / "constrain" / "component_map_draft.yaml"
    # Constrain uses lowercase draft identifiers for these class and struct names.
    expected = {
        (name.lower(), source_root / REFERENCES[language][1])
        for language, name in DECLARATIONS.items()
        if language in selected
    }
    components = []
    if expected or component_map.exists():
        components = read_yaml(component_map)["components"]
    actual = {
        (component["name"], (project / component["source_file"]).resolve())
        for component in components
        if component.get("source_file")
    }
    assert expected <= actual
    forbidden_paths = {project / path for path in excluded}
    forbidden_paths.update(
        source_root / filename
        for language, (_, filename, _) in REFERENCES.items()
        if language not in selected
    )
    assert {path for _, path in actual}.isdisjoint(forbidden_paths)


def test_default_discovery_admits_mixed_sources_and_skips_excluded_dirs(project):
    """Missing extensions, guessed key locations, or scanning build outputs change the drafts."""
    excluded = {
        "src/node_modules/IgnoredHarborGauge.php": excluded_source("php"),
        "lib/render/build/art.rs": excluded_source("rust"),
        "app/assets/dist/IgnoredSignalFlag.cs": excluded_source("csharp"),
        "src/.venv/copy.py": excluded_source("python"),
        "examples/sample.rb": excluded_source("ruby"),
    }
    write_files(project, SOURCES)
    write_files(project, excluded)
    drafts = discover(project)
    assert_references(project, drafts, project, REFERENCES)
    assert_declarations(project, drafts, project, REFERENCES, excluded)


@pytest.mark.parametrize(
    "languages",
    [("php", "ruby"), ("rust",), ("csharp",), ("ruby",)],
    ids=["php-and-ruby", "rust", "csharp", "legacy-ruby-only"],
)
def test_explicit_selection_limits_source_findings(project, languages):
    """Each selector admits its files, even alongside a legacy selector, and rejects its neighbors."""
    source_root = project / "packages"
    write_files(source_root, SOURCES)
    excluded = {
        "packages/src/generated/IgnoredHarborGauge.php": excluded_source("php"),
        "packages/app/generated/art.rs": excluded_source("rust"),
        "packages/lib/generated/IgnoredSignalFlag.cs": excluded_source("csharp"),
        "packages/app/generated/copy.rb": excluded_source("ruby"),
        "src/elsewhere.rb": 'KEY = "PACT:Elsewhere:skip"\n',
    }
    write_files(project, excluded)
    drafts = discover(
        project, dirs=["packages"], languages=list(languages), exclude=["generated"]
    )
    assert_references(project, drafts, source_root, languages)
    assert_declarations(project, drafts, source_root, languages, excluded)


def test_rails_route_and_active_record_model_keep_their_sources(project):
    """Dropping either Rails parser, or attributing its finding to another file, fails."""
    route_file = "config/routes.rb"
    model_file = "app/models/orchard.rb"
    write_files(
        project,
        {
            "Gemfile": 'gem "rails"\n',
            route_file: (
                "Rails.application.routes.draw do\n"
                '  get "/orchards", to: "orchards#index"\n'
                "end\n"
            ),
            "app/controllers/orchards_controller.rb": (
                "class OrchardsController < ApplicationController\n"
                "  def index\n"
                "    render json: Orchard.all\n"
                "  end\n"
                "end\n"
            ),
            model_file: (
                "# frozen_string_literal: true\n"
                "\n"
                "class Orchard < ApplicationRecord\n"
                "  validates :name, presence: true\n"
                "end\n"
            ),
        },
    )
    drafts = discover(project, dirs=["app", "config"], languages=["ruby"])

    baton = read_yaml(drafts / "baton" / "baton_draft.yaml")
    routes = {
        (route["method"].upper(), route["path"])
        for node in baton["nodes"]
        if node.get("framework") == "rails"
        and (project / node["source_file"]).resolve() == project / route_file
        for route in node["routes"]
    }
    assert ("GET", "/orchards") in routes

    schemas = [
        read_yaml(path) for path in (drafts / "ledger" / "schemas").glob("*_draft.yaml")
    ]
    models = {
        (
            schema["model_name"],
            schema["orm"],
            (project / schema["source_file"]).resolve(),
            schema["line"],
        )
        for schema in schemas
    }
    assert ("Orchard", "activerecord", project / model_file, 3) in models


@pytest.mark.parametrize("languages", [["python", "php"], ["php", "python"]])
def test_same_name_hint_preserves_pact_methods(project, languages):
    write_files(
        project,
        {
            "src/gauge.py": "class Gauge:\n    def read(self):\n        return 1\n",
            "src/Gauge.php": "<?php\nclass Gauge {}\nclass Beacon {}\n",
        },
    )
    drafts = discover(project, languages=languages)
    contracts = drafts / "pact" / "contracts"
    assert read_yaml(contracts / "beacon_draft.yaml")["component_id"] == "beacon"
    legacy = read_yaml(contracts / "gauge_draft.yaml")
    assert "read" in legacy["interface"]
    hint = read_yaml(contracts / "gauge_php_draft.yaml")
    assert hint["component_id"] == "gauge_php"
    assert hint["interface"] == {}


def test_hint_suffix_does_not_replace_another_declaration(project):
    write_files(
        project,
        {
            "src/first.rs": "struct Gauge;\n",
            "src/second.rs": "struct Gauge;\n",
            "src/third.rs": "struct Gauge_rust;\n",
        },
    )
    drafts = discover(project, languages=["rust"])
    contracts = drafts / "pact" / "contracts"
    sources = {
        path.name: (project / read_yaml(path)["source_file"]).resolve()
        for path in contracts.glob("*_draft.yaml")
    }
    assert sources == {
        "gauge_draft.yaml": project / "src/first.rs",
        "gauge_rust_2_draft.yaml": project / "src/second.rs",
        "gauge_rust_draft.yaml": project / "src/third.rs",
    }


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_csharp_source_encoding_preserves_declaration_and_marker(project, encoding):
    filename = REFERENCES["csharp"][1]
    path = project / filename
    path.parent.mkdir()
    path.write_bytes(SOURCES[filename].encode(encoding))
    drafts = discover(project, languages=["csharp"])
    assert_references(project, drafts, project, ["csharp"])
    assert_declarations(project, drafts, project, ["csharp"], {})


def test_php_template_only_reports_php_classes_but_keeps_script_markers(project):
    write_files(
        project,
        {
            "src/HarborGauge.php": (
                "<?php class HarborGauge {} ?>\n"
                "<script>\n"
                "class BrowserGauge {}\n"
                'const key = "PACT:Berth:assign";\n'
                "</script>\n"
                "<?php\nfinal class Beacon {}\n"
            )
        },
    )
    drafts = discover(project, languages=["php"])
    assert_references(project, drafts, project, ["php"])
    components = read_yaml(drafts / "constrain" / "component_map_draft.yaml")
    assert {item["name"] for item in components["components"]} == {
        "harborgauge",
        "beacon",
    }
