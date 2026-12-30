"""Line-based component hints for languages with declaration-only coverage."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from cartographer.discovery.plugins.base import ScannerPlugin
from cartographer.models import (
    ComponentType,
    Confidence,
    DiscoveredComponent,
    DiscoveryResult,
)


class _DeclarationScanner(ScannerPlugin):
    language: str
    declaration: re.Pattern[str]

    def _lines(self, content: str) -> Iterator[tuple[int, str]]:
        yield from enumerate(content.split("\n"), start=1)

    def scan(self, file_path: Path, content: str) -> DiscoveryResult:
        result = DiscoveryResult()
        for line_number, line in self._lines(content):
            match = self.declaration.match(line.lstrip())
            if match:
                result.components.append(
                    DiscoveredComponent(
                        name=match["name"],
                        source_file=str(file_path),
                        line=line_number,
                        type=ComponentType.LIBRARY,
                        confidence=Confidence.LOW,
                        note=f"Possible {self.language} {match['kind']} declaration",
                    )
                )
        return result


# Require a delimiter after the entire simple name to avoid reporting a prefix.
_NAME = r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?=[ \t{(<:;]|$)"


class PhpScanner(_DeclarationScanner):
    language = "PHP"
    declaration = re.compile(
        r"(?:(?:abstract|final|readonly)\s+)*(?P<kind>class)\s+" + _NAME,
        re.IGNORECASE | re.ASCII,
    )
    _opening = re.compile(r"<\?php(?=\s|$)", re.IGNORECASE | re.ASCII)

    def _lines(self, content: str) -> Iterator[tuple[int, str]]:
        in_php = False
        for number, line in super()._lines(content):
            while line:
                if not in_php:
                    opening = self._opening.search(line)
                    if not opening:
                        break
                    line = line[opening.end() :]
                code, closing, line = line.partition("?>")
                yield number, code
                in_php = not closing


class RustScanner(_DeclarationScanner):
    language = "Rust"
    declaration = re.compile(
        r"(?:pub(?:\((?:crate|self|super)\))?\s+)?(?P<kind>struct)\s+" + _NAME
    )


class CSharpScanner(_DeclarationScanner):
    language = "C#"
    declaration = re.compile(
        r"(?:(?:public|internal|private|protected|abstract|sealed|static|partial|"
        r"readonly|ref|file|new|unsafe)\s+)*(?P<kind>class|struct)\s+" + _NAME
    )
