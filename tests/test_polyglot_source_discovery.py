"""Independent acceptance tests for the public source-only discovery command."""

from contextlib import chdir

import pytest
import yaml
from click.testing import CliRunner


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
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
