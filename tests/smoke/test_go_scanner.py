"""Smoke tests for Go model, route, and component discovery."""

from pathlib import Path

import pytest

from cartographer.discovery.plugins.go_scanner import GoScanner
from cartographer.models import ComponentType, Confidence


@pytest.mark.parametrize(
    ("tag", "orm"),
    [('gorm:"primaryKey"', "gorm"), ('db:"id"', "sqlx")],
    ids=["gorm", "sqlx"],
)
def test_single_orm_file(tag, orm):
    source = (
        "package catalog\n\n"
        "type Options struct{}\n"
        "type Item struct {\n"
        f"    ID uint `{tag}`\n"
        "}\n"
    )
    result = GoScanner().scan(Path("catalog/item.go"), source)

    (model,) = result.models
    assert (model.name, model.orm) == ("Item", orm)
    assert (model.source_file, model.line) == ("catalog/item.go", 4)
    assert model.confidence == Confidence.HIGH


def test_orm_tags_are_local_to_each_struct():
    source = """package catalog

type Shelf struct {
    Code string `db:"code"`
}
type Options struct{}
type Item struct {
    ID uint `gorm:"primaryKey"`
}
type Label struct {
    Text string `db:"text" gorm:"column:text"`
}
"""
    result = GoScanner().scan(Path("catalog/models.go"), source)

    assert [
        (model.name, model.orm, model.source_file, model.line)
        for model in result.models
    ] == [
        ("Shelf", "sqlx", "catalog/models.go", 3),
        ("Item", "gorm", "catalog/models.go", 7),
        ("Label", "gorm", "catalog/models.go", 10),
    ]


def test_exported_fields_keep_declaration_order_and_types():
    source = """package catalog

type Item struct {
    ID uint `gorm:"primaryKey"`
    cached bool

    // Optional display name
    Name *string
    Codes []int
}
"""
    result = GoScanner().scan(Path("catalog/item.go"), source)

    (model,) = result.models
    assert [(field.name, field.type) for field in model.fields] == [
        ("ID", "uint"),
        ("Name", "*string"),
        ("Codes", "[]int"),
    ]


def test_http_methods_and_literal_paths():
    source = """package catalog

func routes() {
    router.Get("/items/{id}", show)
    router.PoSt("/items", create)
    mux.HandleFunc("/search/", search)
    mux.Handle("/files/", files)
}
"""
    result = GoScanner().scan(Path("catalog/routes.go"), source)

    assert [
        (route.method, route.path, route.source_file, route.line)
        for route in result.routes
    ] == [
        ("GET", "/items/{id}", "catalog/routes.go", 4),
        ("POST", "/items", "catalog/routes.go", 5),
        ("ANY", "/search/", "catalog/routes.go", 6),
        ("ANY", "/files/", "catalog/routes.go", 7),
    ]


def test_grouped_gin_route():
    source = """package catalog

func routes() {
    group := router.Group("/catalog")
    group.DELETE("/items/:id", remove)
}
"""
    result = GoScanner().scan(Path("catalog/routes.go"), source)

    (route,) = result.routes
    assert route.framework == "gin"
    assert (route.method, route.path) == ("DELETE", "/items/:id")
    assert (route.source_file, route.line) == ("catalog/routes.go", 5)


def test_only_exported_non_models_are_library_components():
    source = """package catalog

type Item struct {
    ID uint `db:"id"`
}
type Options struct{}
type cache struct{}
"""
    result = GoScanner().scan(Path("catalog/types.go"), source)

    assert [model.name for model in result.models] == ["Item"]
    assert [
        (component.name, component.type, component.confidence)
        for component in result.components
    ] == [("Options", ComponentType.LIBRARY, Confidence.LOW)]
