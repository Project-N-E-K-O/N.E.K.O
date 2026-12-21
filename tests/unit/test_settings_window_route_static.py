"""Static checks for the standalone settings window route.

The desktop shell sends one GET to /settings_window before loading it and
loads the page only on a 200 that carries the marker header. A backend
without the route answers that path through the /{lanlan_name} fallback with
a 200 main page, so the header is the only reliable signal, and the route has
to stay registered before the fallback. These checks read the router source
with ast and never import the backend.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES_ROUTER = ROOT / "main_routers" / "pages_router.py"


def _module() -> ast.Module:
    return ast.parse(PAGES_ROUTER.read_text(encoding="utf-8"))


def _get_route_path(func) -> str | None:
    for dec in func.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and isinstance(dec.func.value, ast.Name)
            and dec.func.value.id == "router"
            and dec.func.attr == "get"
            and dec.args
            and isinstance(dec.args[0], ast.Constant)
            and isinstance(dec.args[0].value, str)
        ):
            return dec.args[0].value
    return None


def _routes(tree: ast.Module) -> list[tuple[ast.AST, str]]:
    routes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            path = _get_route_path(node)
            if path:
                routes.append((node, path))
    return routes


def _module_constant(tree: ast.Module, name: str):
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == name for target in node.targets
        ):
            assert isinstance(node.value, ast.Constant), f"{name} must be a literal"
            return node.value.value
    raise AssertionError(f"{name} is not defined in pages_router.py")


@pytest.mark.unit
def test_settings_window_route_is_registered_before_the_character_fallback():
    paths = [path for _node, path in _routes(_module())]
    assert "/settings_window" in paths
    assert "/{lanlan_name}" in paths
    assert paths.index("/settings_window") < paths.index("/{lanlan_name}")


@pytest.mark.unit
def test_settings_window_route_sends_the_marker_header_the_shell_checks():
    tree = _module()
    # The shell compares the header name case-insensitively and the value exactly
    # (lanlan_frd src/main/settings/settings-web-bridge.js).
    assert _module_constant(tree, "SETTINGS_WINDOW_PAGE_HEADER").lower() == "x-neko-page"
    assert _module_constant(tree, "SETTINGS_WINDOW_PAGE_MARKER") == "settings-window"

    func = next(node for node, path in _routes(tree) if path == "/settings_window")
    responses = [
        node for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "TemplateResponse"
    ]
    assert len(responses) == 1
    headers = {kw.arg: kw.value for kw in responses[0].keywords}.get("headers")
    assert isinstance(headers, ast.Dict)
    pairs = {
        (key.id, value.id)
        for key, value in zip(headers.keys, headers.values)
        if isinstance(key, ast.Name) and isinstance(value, ast.Name)
    }
    assert ("SETTINGS_WINDOW_PAGE_HEADER", "SETTINGS_WINDOW_PAGE_MARKER") in pairs
