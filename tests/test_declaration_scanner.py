"""Component hints from PHP, Rust, and C# declarations."""

from pathlib import Path

from cartographer.discovery.plugins.declaration_scanner import (
    CSharpScanner,
    PhpScanner,
    RustScanner,
)
from cartographer.models import ComponentType, Confidence


def test_embedded_declaration_is_ignored():
    result = RustScanner().scan(Path("shape.rs"), "// struct Circle;\n")

    assert result.components == []


def test_non_ascii_name_does_not_yield_an_ascii_prefix():
    result = RustScanner().scan(Path("shape.rs"), "struct Carré;\n")

    assert result.components == []


def test_indented_declaration_hint_metadata():
    source = "namespace Shapes\n{\n    public class Circle {}\n}\n"
    result = CSharpScanner().scan(Path("Circle.cs"), source)

    (hint,) = result.components
    assert hint.line == 3
    assert hint.type == ComponentType.LIBRARY
    assert hint.confidence == Confidence.LOW


def test_php_regions_on_one_line_exclude_template_text():
    source = "<?php class Circle {} ?>class Template {}<?php class Square {} ?>\n"
    result = PhpScanner().scan(Path("shapes.php"), source)

    assert [hint.name for hint in result.components] == ["Circle", "Square"]


def test_rust_restricted_visibility_struct():
    result = RustScanner().scan(Path("shape.rs"), "pub(crate) struct Circle;\n")

    assert [hint.name for hint in result.components] == ["Circle"]


def test_csharp_struct():
    result = CSharpScanner().scan(Path("Point.cs"), "public struct Point {}\n")

    assert [hint.name for hint in result.components] == ["Point"]
