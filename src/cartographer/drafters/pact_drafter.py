"""Pact artifact drafter — generates draft contracts from discovered components."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from cartographer.drafters.base import Drafter
from cartographer.models import DiscoveredComponent, DiscoveryResult


# Slugs are ASCII. Keep numbered filenames within the 255-byte limit.
_MAX_ID_LENGTH = 255 - len("_draft.yaml")


class PactDrafter(Drafter):
    def draft(self, result: DiscoveryResult, output_dir: Path) -> list[Path]:
        contracts_dir = output_dir / "pact" / "contracts"
        contracts_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []

        # Reserve IDs such as grid_2 before numbering duplicate grid contracts.
        reserved = {_slugify(c.name) for c in result.components}
        next_suffix: dict[str, int] = {}
        for component in result.components:
            contract = _build_contract(component)
            base = contract["component_id"]
            index = next_suffix.get(base, 1)
            if index == 1:
                path = contracts_dir / f"{base}_draft.yaml"
            else:
                while True:
                    suffix = f"_{index}"
                    candidate = base[: _MAX_ID_LENGTH - len(suffix)] + suffix
                    path = contracts_dir / f"{candidate}_draft.yaml"
                    if candidate not in reserved and not path.is_dir():
                        break
                    index += 1
                reserved.add(candidate)
                contract["component_id"] = candidate
            next_suffix[base] = index + 1
            content = yaml.dump(contract, default_flow_style=False, sort_keys=False)
            _write_draft(path, content)
            written.append(path)

        # Task draft
        if result.components:
            task_path = output_dir / "pact" / "task_draft.md"
            task_path.parent.mkdir(parents=True, exist_ok=True)
            _write_draft(task_path, _build_task(result))
            written.append(task_path)

        return written


def _write_draft(path: Path, content: str) -> None:
    # Replace the entry without writing through links to other drafts.
    with TemporaryDirectory(dir=path.parent) as directory:
        draft = Path(directory) / "draft"
        draft.write_text(content)
        draft.replace(path)


def _build_contract(component: DiscoveredComponent) -> dict:
    return {
        "_draft": True,
        "_generated_by": "cartographer",
        "component_id": _slugify(component.name),
        "name": component.name,
        "type": component.type.value,
        "source_file": component.source_file,
        "interface": {
            method: {
                "_confidence": component.confidence.value,
                "_note": "Derived from public method signature",
                "params": {},
                "returns": {},
            }
            for method in component.public_methods
        },
        "data_access": {
            "_confidence": "low",
            "_note": "Must be filled by human — cannot be inferred from source",
            "reads": [],
            "writes": [],
            "rationale": "",
        },
        "authority": {
            "_confidence": "low",
            "_note": "Must be filled by human — cannot be inferred from source",
            "domains": [],
            "rationale": "",
        },
        "dependencies": component.dependencies,
    }


def _build_task(result: DiscoveryResult) -> str:
    component_names = [c.name for c in result.components[:20]]
    return (
        "---\n"
        "_draft: true\n"
        "_generated_by: cartographer\n"
        "---\n\n"
        "# Task\n\n"
        "## System\n\n"
        f"Discovered {len(result.components)} components, "
        f"{len(result.models)} data models, "
        f"{len(result.routes)} API routes.\n\n"
        "## Components\n\n"
        + "\n".join(f"- {name}" for name in component_names)
        + "\n\n## Goal\n\n(Fill in the specific implementation goal)\n"
    )


def _slugify(name: str) -> str:
    import re
    # Convert CamelCase to snake_case
    s = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return re.sub(r"[^a-z0-9_]", "_", s)
