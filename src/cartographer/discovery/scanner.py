"""Source code scanner orchestrator."""

from __future__ import annotations

from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from pathlib import Path

from cartographer.config.loader import CartographerConfig
from cartographer.drafters.pact_drafter import _slugify
from cartographer.discovery.plugins.base import ScannerPlugin
from cartographer.discovery.plugins.declaration_scanner import (
    CSharpScanner,
    PhpScanner,
    RustScanner,
)
from cartographer.discovery.plugins.python_scanner import PythonScanner
from cartographer.discovery.plugins.typescript_scanner import TypeScriptScanner
from cartographer.discovery.plugins.javascript_scanner import JavaScriptScanner
from cartographer.discovery.plugins.ruby_scanner import RubyScanner
from cartographer.discovery.plugins.go_scanner import GoScanner
from cartographer.discovery.plugins.java_scanner import JavaScanner
from cartographer.discovery.pact_keys import PactKeyScanner
from cartographer.discovery.env_vars import EnvVarScanner
from cartographer.discovery.sensitive_fields import SensitiveFieldScanner
from cartographer.models import DiscoveredComponent, DiscoveryResult


LANGUAGE_PLUGINS: dict[str, type[ScannerPlugin]] = {
    "python": PythonScanner,
    "typescript": TypeScriptScanner,
    "javascript": JavaScriptScanner,
    "ruby": RubyScanner,
    "go": GoScanner,
    "java": JavaScanner,
    "php": PhpScanner,
    "rust": RustScanner,
    "csharp": CSharpScanner,
}

LANGUAGE_EXTENSIONS: dict[str, list[str]] = {
    "python": [".py"],
    "typescript": [".ts", ".tsx"],
    "javascript": [".js", ".jsx", ".mjs", ".cjs"],
    "ruby": [".rb"],
    "go": [".go"],
    "java": [".java"],
    "php": [".php"],
    "rust": [".rs"],
    "csharp": [".cs"],
}


def _collect_files(
    dirs: list[str],
    extensions: list[str],
    exclude: list[str],
    base: Path,
) -> list[Path]:
    """Collect all files matching extensions under the given directories."""
    files: list[Path] = []
    for d in dirs:
        root = base / d
        if not root.exists():
            continue
        for ext in extensions:
            for f in root.rglob(f"*{ext}"):
                if any(part in exclude for part in f.parts):
                    continue
                files.append(f)
    return sorted(files)


def _read_source(path: Path) -> str:
    data = path.read_bytes()
    encoding = "utf-16" if data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)) else "utf-8-sig"
    content = data.decode(encoding, errors="replace")
    return content.replace("\r\n", "\n").replace("\r", "\n")


def _name_hints(
    components: list[DiscoveredComponent],
    hints: list[tuple[str, DiscoveredComponent]],
) -> None:
    """Reserve legacy Pact IDs first, independent of configured language order."""
    used = {_slugify(component.name) for component in components}
    reserved = used | {_slugify(hint.name) for _, hint in hints}
    ordered = sorted(hints, key=lambda item: (item[1].source_file, item[1].line))
    for lang, hint in ordered:
        if _slugify(hint.name) in used:
            base = f"{hint.name}_{lang}"
            name = base
            index = 2
            while _slugify(name) in reserved:
                name = f"{base}_{index}"
                index += 1
            hint.name = name
            reserved.add(_slugify(name))
        used.add(_slugify(hint.name))


def scan_source(config: CartographerConfig, base_dir: Path) -> DiscoveryResult:
    """Run all applicable source scanners against the configured directories."""
    result = DiscoveryResult()
    source = config.targets.source
    hints: list[tuple[str, DiscoveredComponent]] = []

    for lang in source.languages:
        plugin_cls = LANGUAGE_PLUGINS.get(lang)
        extensions = LANGUAGE_EXTENSIONS.get(lang)
        if plugin_cls is None or extensions is None:
            continue

        files = _collect_files(source.dirs, extensions, source.exclude, base_dir)
        if not files:
            continue

        plugin = plugin_cls()
        for f in files:
            try:
                content = _read_source(f)
            except OSError:
                continue
            file_result = plugin.scan(f, content)
            result.models.extend(file_result.models)
            result.routes.extend(file_result.routes)
            if isinstance(plugin, (PhpScanner, RustScanner, CSharpScanner)):
                hints.extend((lang, component) for component in file_result.components)
            else:
                result.components.extend(file_result.components)

    _name_hints(result.components, hints)
    result.components.extend(component for _, component in hints)

    # Cross-language scanners
    all_files: list[Path] = []
    for lang in source.languages:
        extensions = LANGUAGE_EXTENSIONS.get(lang, [])
        all_files.extend(
            _collect_files(source.dirs, extensions, source.exclude, base_dir)
        )

    pact_scanner = PactKeyScanner(config.compatibility.pact_key_format)
    env_scanner = EnvVarScanner()
    sensitive_scanner = SensitiveFieldScanner()

    for f in all_files:
        try:
            content = _read_source(f)
        except OSError:
            continue
        result.pact_keys.extend(pact_scanner.scan(f, content))
        result.env_vars.extend(env_scanner.scan(f, content))
        result.sensitive_fields.extend(sensitive_scanner.scan(f, content))

    return result
