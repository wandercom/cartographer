"""Behavior tests for Java source discovery."""

from pathlib import Path

from cartographer.discovery.plugins.java_scanner import JavaScanner
from cartographer.models import ComponentType, Confidence


def test_model_requires_both_entity_marker_and_class():
    scanner = JavaScanner()
    path = Path("src/Inventory.java")
    entity = scanner.scan(path, "package stock;\n@Entity\nclass Crate {}\n")
    ordinary = scanner.scan(Path("src/Shelf.java"), "public class Shelf {}\n")
    marker = scanner.scan(Path("src/Incomplete.java"), "@Entity\n")

    assert [(m.name, m.source_file, m.line) for m in entity.models] == [
        ("Crate", str(path), 3),
    ]
    assert entity.models[0].orm == "jpa"
    assert entity.models[0].confidence == Confidence.HIGH
    assert ordinary.models == []
    assert marker.models == []


def test_entity_fields_keep_java_names_and_lowercase_types():
    source = (
        "@Entity\n"
        "public class Crate {\n"
        '    @Column(name = "label_text")\n'
        "    private String label;\n"
        '    @Column(name = "item_count")\n'
        "    private Integer itemCount;\n"
        "}\n"
    )
    result = JavaScanner().scan(Path("src/Crate.java"), source)

    (model,) = result.models
    assert [(f.name, f.type, f.confidence) for f in model.fields] == [
        ("label", "string", Confidence.HIGH),
        ("itemCount", "integer", Confidence.HIGH),
    ]


def test_direct_and_value_mappings_keep_route_locations():
    path = Path("src/CrateRoutes.java")
    source = (
        "public class CrateRoutes {\n"
        '    @GetMapping("/crates")\n'
        "    public void list() {}\n"
        "\n"
        '    @DeleteMapping(value = "/crates/{id}")\n'
        "    public void remove() {}\n"
        "}\n"
    )
    result = JavaScanner().scan(path, source)

    assert [
        (r.path, r.method, r.source_file, r.line, r.handler) for r in result.routes
    ] == [
        ("/crates", "GET", str(path), 2, "handler@2"),
        ("/crates/{id}", "DELETE", str(path), 5, "handler@5"),
    ]


def test_only_ordinary_classes_become_library_components():
    source = "@Entity\npublic class Crate {}\nclass Shelf {}\n"
    result = JavaScanner().scan(Path("src/Crate.java"), source)

    assert [(c.name, c.type, c.confidence) for c in result.components] == [
        ("Shelf", ComponentType.LIBRARY, Confidence.LOW),
    ]
