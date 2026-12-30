"""Render static pytest controls."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from cartographer.compliance.registry import ControlDef


def render_static_tests(
    controls: list[ControlDef], out_dir: Path, base_dir: Path | None = None
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if base_dir is None:
        base_dir = out_dir.parent.parent
    root = os.path.relpath(base_dir.resolve(), out_dir.resolve())
    paths: list[Path] = []
    for control in controls:
        if control.validation_test is None or control.validation_test.style != "static_assertion":
            continue
        identifier = json.dumps(control.id, ensure_ascii=False)[1:-1]
        header = f'"""Generated compliance test for {identifier}."""'
        stem = f"test_{_slug(control.id)}"
        path = out_dir / f"{stem}.py"
        # Reuse only this control's file, including across separate framework runs.
        suffix = 1
        while path.is_symlink() or path.exists():
            if not path.is_symlink() and path.is_file():
                with path.open("rb") as existing:
                    if existing.readline().rstrip(b"\r\n") == header.encode():
                        break
            suffix += 1
            path = out_dir / f"{stem}_{suffix}.py"
        if path in paths:
            continue
        path.write_text(_render_control(control, header, path.stem, root))
        paths.append(path)
    return paths


def _render_control(control: ControlDef, header: str, name: str, root: str) -> str:
    vt = control.validation_test
    assert vt is not None
    params = dict(vt.params)
    args = ", ".join(f"{key}={value!r}" for key, value in sorted(params.items()))
    call = f"ASSERTIONS[{vt.assertion!r}](BASE_DIR{', ' if args else ''}{args})"
    return f'''{header}

from pathlib import Path

from cartographer.compliance.render.assertions import ASSERTIONS


BASE_DIR = (Path(__file__).resolve().parent / {root!r}).resolve()


def {name}():
    {control.title!r}
    {call}
'''


def _slug(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", value.lower()).strip("_")
