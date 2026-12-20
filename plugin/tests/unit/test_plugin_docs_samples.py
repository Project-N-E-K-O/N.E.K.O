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
from bisect import bisect_right
from pathlib import Path

import pytest
import tomli_w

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


# Files a page shows apart from the plugin, or that a later step creates.
_FILES_SHOWN_ELSEWHERE = (
    ".github/workflows/verify.yml is missing", "[plugin.ui].panel[0].entry path does not exist",
)


def _whole_plugins() -> list:
    """Each whole plugin with the TOML a reader puts next to it.

    That is the TOML of its own section, or of the section right before when its own has none.
    """
    found = []
    for folder in ("plugins", "zh-CN/plugins", "ja/plugins"):
        for page in sorted((DOCS / folder).glob("*.md")):
            text = page.read_text(encoding="utf-8")
            blocks = list(_FENCE.finditer(text))
            # A heading is a line outside every block; "# plugin.toml" inside one is not.
            starts = [0, *(
                match.start() for match in re.finditer(r"^##+ ", text, re.M)
                if not any(block.start() < match.start() < block.end() for block in blocks)
            )]
            sections: list[list] = [[] for _ in starts]
            for block in blocks:
                sections[bisect_right(starts, block.start()) - 1].append(block)
            for index, section in enumerate(sections):
                for block in section:
                    if block[2] != "python" or not re.search(r"^@neko_plugin$", block[3], re.M):
                        continue
                    near = [other for other in section if other[2] == "toml"]
                    if not near and index:
                        near = [other for other in sections[index - 1] if other[2] == "toml"]
                    line = text.count("\n", 0, block.start()) + 1
                    found.append(pytest.param(
                        textwrap.dedent(block[3]), [textwrap.dedent(other[3]) for other in near],
                        id=f"{page.relative_to(DOCS).as_posix()}:{line}",
                    ))
    return found


def _add_tables(manifest: dict, tables: dict) -> None:
    for key, value in tables.items():
        if isinstance(value, dict) and isinstance(manifest.get(key), dict):
            _add_tables(manifest[key], value)
        else:
            manifest[key] = value


def _assemble(code: str, tables: list[str], plugin_dir: Path, repo_root: Path) -> None:
    """Write the files a reader ends up with: a new project, the code, and the tables shown with it."""
    names = [node.name for node in ast.parse(code).body if isinstance(node, ast.ClassDef) and any(
        isinstance(decorator, ast.Name) and decorator.id == "neko_plugin" for decorator in node.decorator_list
    )]
    adapter = "NekoAdapterPlugin" in code
    generate_plugin(
        PluginSpec(plugin_id="sample", plugin_type="adapter" if adapter else "plugin", quick_start=not adapter),
        plugin_dir, repo_root=repo_root,
    )
    (plugin_dir / "__init__.py").write_text(code, encoding="utf-8")
    manifest = tomllib.loads((plugin_dir / "plugin.toml").read_text(encoding="utf-8"))
    for text in tables:
        shown = tomllib.loads(text)
        if text.startswith("# config.example.toml"):
            (plugin_dir / "config.example.toml").write_text(text, encoding="utf-8")
        elif "project" not in shown and "dependencies" not in shown:  # those two belong to pyproject.toml
            _add_tables(manifest, shown)
    # The sample's folder and class names are the test's, so is the line that names them.
    manifest["plugin"].update(id="sample", entry=f"plugin.plugins.sample:{names[-1]}")
    (plugin_dir / "plugin.toml").write_text(tomli_w.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(("code", "tables"), _whole_plugins())
def test_a_whole_plugin_passes_check(code: str, tables: list[str], tmp_path: Path) -> None:
    plugin_dir = tmp_path / "sample"
    _assemble(code, tables, plugin_dir, tmp_path)
    # With its tables in place, a sample must not draw a warning either: an undeclared permission
    # or a misspelled key is only a warning.
    levels = {"error", "warning"} if tables else {"error"}
    assert not [
        message for level, message in validate_plugin_dir(plugin_dir)
        if level in levels and not message.startswith(_FILES_SHOWN_ELSEWHERE)
    ]
