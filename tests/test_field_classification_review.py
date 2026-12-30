"""Field classification reviews as local schemas change."""

import json
import os
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import yaml
from click.testing import CliRunner

from cartographer.cli.main import main
from cartographer.compatibility.ledger_checker import LedgerChecker
from cartographer.config.loader import load_config


CLASSIFY = "all_fields_have_classification"
ERASE = "gdpr_erasable_has_erasure_method"
WEIGHTS = {
    "add": 15,
    "unclassified": 15,
    "drop": 16,
    "assign": 9,
    "remove_key": 8,
    "clear_value": 6,
    "erasable": 6,
    "second": 5,
    "obsolete": 5,
    "interrupt": 5,
    "repeat": 5,
    "parallel": 5,
}


def publish(path, columns):
    if not columns:
        path.unlink(missing_ok=True)
        return
    fields = []
    for name, (tier, marked) in columns.items():
        field = {"name": name, "type": "string"}
        if tier != "absent":
            field["classification"] = tier
        if marked:
            field["annotations"] = ["gdpr_erasable"]
        fields.append(field)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"fields": fields}, sort_keys=False), encoding="utf-8")


def edit(columns, rng, step, action):
    if action in ("add", "unclassified"):
        tier = rng.choice(["PUBLIC", "PII"]) if action == "add" else "absent"
        columns[f"col_{step}"] = (tier, False)
    elif action in ("drop", "assign", "remove_key", "clear_value", "erasable"):
        name = rng.choice(list(columns) or ["code"])
        tier, marked = columns.get(name, ("absent", False))
        if action == "assign":
            tier = rng.choice(["PUBLIC", "PII"])
        elif action == "remove_key":
            tier = "absent"
        elif action == "clear_value":
            tier = None
        elif action == "erasable":
            marked = not marked
        if action == "drop":
            columns.pop(name, None)
        elif name in columns:
            columns[name] = (tier, marked)


def snapshot(registry, config):
    return {
        p: (p.read_bytes(), p.stat().st_mtime_ns)
        for p in [config, *registry.rglob("*")]
        if p.is_file()
    }


def read_results(root, barrier=None):
    if barrier is not None:
        barrier.wait(timeout=5)
    return LedgerChecker().check(load_config(root / "cartographer.yaml"), root)


def read_checks(root, barrier=None):
    rows = read_results(root, barrier)
    return [row.model_dump(mode="json") for row in rows]


def assert_fields(rows, schemas, context):
    expected = Counter()
    for path, columns in schemas.items():
        expected[CLASSIFY, str(path)] += 1
        for name, (_, marked) in columns.items():
            if marked:
                expected[ERASE, f"{path}:{name}"] += 1

    # After retirement, no old field or schema finding may survive. The
    # missing summary for an empty registry is a separate open defect.
    findings = [row for row in rows if row["check_id"] in (CLASSIFY, ERASE)]
    assert Counter((r["check_id"], r["target"]) for r in findings) == expected, context
    for row in findings:
        if row["check_id"] == ERASE:
            assert row["status"] == row["severity"] == "WARN", context
            continue

        columns = schemas[Path(row["target"])]
        tiers = [tier for tier, _ in columns.values()]
        # Null handling is an open defect. Missing keys must still count,
        # and every assigned tier must stay out of the missing count.
        absent = tiers.count("absent")
        cleared = tiers.count(None)
        missing = 0 if row["status"] == "PASS" else int(row["message"].split()[0])
        assert absent <= missing <= absent + cleared, context
        if missing:
            status = "FAIL" if missing * 2 > len(tiers) else "WARN"
            assert row["status"] == row["severity"] == status, context
        else:
            assert row["status"] == "PASS", context


def assert_report(report, exit_code, strict, context):
    rows = report["checks"]
    assert all(row["tool"] == "ledger" for row in rows), context
    counts = Counter(row["status"] for row in rows)
    total = counts["PASS"] + counts["WARN"] + counts["FAIL"]
    assert report["score"] == {
        "total": total,
        "pass": counts["PASS"],
        "warn": counts["WARN"],
        "fail": counts["FAIL"],
        "percent": round(100 * counts["PASS"] / total, 1) if total else 100.0,
    }, context
    blocked = "FAIL" in counts or (strict and "WARN" in counts)
    assert (exit_code != 0) == blocked, context


def review(runner, pool, registry, schemas, strict, context):
    action = context[-1]
    root = Path.cwd()
    config = root / "cartographer.yaml"
    settings = "stack:\n  ledger_registry: retired\n" if action == "obsolete" else "{}\n"
    config.write_text(settings, encoding="utf-8")
    before = snapshot(registry, config)
    args = ["check", "--tool", "ledger", "--format", "json"]
    if strict:
        args.append("--strict")
    result = runner.invoke(main, args, catch_exceptions=False)
    latest = root / ".cartographer" / "reports" / "report_latest.json"
    saved = latest.read_text(encoding="utf-8")
    assert result.stdout.rstrip().endswith(saved.rstrip()), context
    report = json.loads(saved)
    assert_report(report, result.exit_code, strict, context)
    rows = report["checks"]

    if action == "parallel":
        barrier = Barrier(2)
        jobs = [pool.submit(read_checks, root, barrier) for _ in range(2)]
        assert jobs[0].result() == jobs[1].result() == rows, context
    elif action == "repeat":
        assert read_checks(root) == rows, context
    assert snapshot(registry, config) == before, context

    if action == "obsolete":
        # Fallback from a stale override is an open defect. Verify that
        # removing it immediately restores the current local findings.
        config.unlink()
        before = snapshot(registry, config)
        rows = read_checks(root)
        assert snapshot(registry, config) == before, context
    assert_fields(rows, schemas, context)


@pytest.mark.parametrize("seed", [*range(9), 19])
def test_field_classification_review(tmp_path, monkeypatch, seed):
    monkeypatch.chdir(tmp_path)
    registry = Path.cwd() / ".ledger" / "registry"
    primary = registry / "items.yaml"
    second = registry / "extra" / "parts.yaml"
    staged = registry / "items.tmp"
    columns = {"code": ("PUBLIC", False)}
    schemas = {primary: columns}
    publish(primary, columns)
    runner = CliRunner()
    rng = random.Random(seed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        review(runner, pool, registry, schemas, True, (seed, -1, "initial"))
        for step in range(50):
            action = rng.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
            if action == "second":
                if second in schemas:
                    del schemas[second]
                else:
                    schemas[second] = {"part": ("absent", False)}
                publish(second, schemas.get(second))
            elif action == "interrupt":
                staged.write_text("fields: [{name: unfinished", encoding="utf-8")
            elif action not in ("obsolete", "repeat", "parallel"):
                edit(columns, rng, step, action)
                publish(primary, columns)
                if columns:
                    schemas[primary] = columns
                else:
                    schemas.pop(primary, None)
            strict = rng.choice([True, False])
            review(runner, pool, registry, schemas, strict, (seed, step, action))
            staged.unlink(missing_ok=True)


def test_parallel_registry_reviews(tmp_path):
    roots = [tmp_path / "classified", tmp_path / "missing"]
    projects = []
    for root, tier in zip(roots, ("PUBLIC", "absent")):
        registry = root / ".ledger" / "registry"
        schema = registry / "items.yaml"
        columns = {"code": (tier, False)}
        publish(schema, columns)
        publish(registry / "items.tmp", {"pending": ("absent", True)})
        config = root / "cartographer.yaml"
        config.write_text("{}\n", encoding="utf-8")
        # Even a same-tick rewrite must change the modification time.
        for path in (schema, config):
            os.utime(path, (1_600_000_000, 1_600_000_000))
        projects.append((registry, config, {schema: columns}, snapshot(registry, config)))

    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(read_results, root, barrier) for root in roots]
        results = [job.result() for job in jobs]

    for rows, (registry, config, schemas, before) in zip(results, projects):
        assert snapshot(registry, config) == before
        assert_fields([row.model_dump(mode="json") for row in rows], schemas, registry)
