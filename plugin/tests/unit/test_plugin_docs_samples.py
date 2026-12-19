"""The samples in the plugin docs are copied as they are, by people and by coding agents.

Nothing here runs a sample. A whole plugin goes through ``neko-plugin check`` in
a freshly generated project; every block has to parse, and what it imports from
the SDK has to exist.
"""
from __future__ import annotations

import ast
import importlib
import re
import textwrap
import tomllib
from pathlib import Path

import pytest

from plugin.neko_plugin_cli.commands.validate_cmd import validate_plugin_dir
from plugin.neko_plugin_cli.templates.generator import PluginSpec, generate_plugin

pytestmark = pytest.mark.plugin_unit

DOCS = Path(__file__).resolve().parents[3] / "docs"
_FENCE = re.compile(r"^([ \t]*)```(\w+)[^\n]*\n(.*?)^\1```[ \t]*$", re.S | re.M)


def _blocks(language: str) -> list:
    found = []
    for folder in ("plugins", "zh-CN/plugins", "ja/plugins"):
        for page in sorted((DOCS / folder).glob("*.md")):
            text = page.read_text(encoding="utf-8")
            for match in _FENCE.finditer(text):
                if match[2] == language:
                    line = text.count("\n", 0, match.start()) + 1
                    found.append(pytest.param(
                        textwrap.dedent(match[3]), id=f"{page.relative_to(DOCS).as_posix()}:{line}",
                    ))
    return found


def _parse(code: str) -> ast.Module:
    try:
        return ast.parse(code)
    except SyntaxError:
        # A fragment from inside a method may await or return.
        return ast.parse("async def _():\n" + textwrap.indent(code, "    "))


@pytest.mark.parametrize("code", _blocks("python"))
def test_a_python_sample_parses_and_imports_what_the_sdk_has(code: str) -> None:
    for node in ast.walk(_parse(code)):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "plugin":
            if node.module.startswith("plugin.plugins."):
                continue  # the plugin's own modules
            # Nothing below these two is meant for plugins.
            assert node.module in {"plugin.sdk.plugin", "plugin.sdk.adapter"}, ast.unparse(node)
            exported = importlib.import_module(node.module).__all__
            assert {alias.name for alias in node.names} <= set(exported), ast.unparse(node)


@pytest.mark.parametrize("text", _blocks("toml"))
def test_a_toml_sample_parses(text: str) -> None:
    tomllib.loads(text)


@pytest.mark.parametrize("code", [
    block for block in _blocks("python") if re.search(r"^@neko_plugin$", block.values[0], re.M)
])
def test_a_whole_plugin_passes_check(code: str, tmp_path: Path) -> None:
    names = [node.name for node in ast.parse(code).body if isinstance(node, ast.ClassDef) and any(
        isinstance(decorator, ast.Name) and decorator.id == "neko_plugin" for decorator in node.decorator_list
    )]
    plugin_dir = tmp_path / "sample"
    adapter = "NekoAdapterPlugin" in code
    generate_plugin(
        PluginSpec(plugin_id="sample", plugin_type="adapter" if adapter else "plugin", quick_start=not adapter),
        plugin_dir, repo_root=tmp_path,
    )
    (plugin_dir / "__init__.py").write_text(code, encoding="utf-8")
    manifest = plugin_dir / "plugin.toml"
    declared = re.sub(r'^entry = "[^"]*"', f'entry = "plugin.plugins.sample:{names[-1]}"', manifest.read_text("utf-8"), flags=re.M)
    manifest.write_text(declared, encoding="utf-8")
    assert not [message for level, message in validate_plugin_dir(plugin_dir) if level == "error"]
