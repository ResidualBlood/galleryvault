from __future__ import annotations

from galleryvault.app.main import app


def _iter_routes(routes):
    for route in routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _iter_routes(original.routes)
            continue
        nested = getattr(route, "routes", None)
        if nested:
            yield from _iter_routes(nested)
            continue
        yield route


def _registered(method: str, path: str) -> bool:
    for route in _iter_routes(app.routes):
        methods = getattr(route, "methods", None) or set()
        if getattr(route, "path", None) == path and method in methods:
            return True
    return False


def test_removed_gallery_routes() -> None:
    removed = [
        ("GET", "/api/galleries/categories"),
        ("POST", "/api/galleries/{identifier}/favorite"),
        ("POST", "/api/galleries/{identifier}/read"),
        ("POST", "/api/galleries/{identifier}/progress"),
    ]
    for method, path in removed:
        assert not _registered(method, path), f"{method} {path} should be removed"


def test_preserved_gallery_routes() -> None:
    preserved = [
        ("GET", "/api/galleries/{identifier}/favorite"),
        ("PUT", "/api/galleries/{identifier}/progress"),
    ]
    for method, path in preserved:
        assert _registered(method, path), f"{method} {path} should stay registered"
