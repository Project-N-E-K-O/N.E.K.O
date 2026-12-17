#!/usr/bin/env python3
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Static check: enforce prompt-i18n and frontend/backend copy boundaries.

Three rules in one tool:

INLINE_PROMPT_NON_EN
   Any string passed to an LLM call site (``ainvoke`` / ``create`` /
   ``update_session`` / ``connect(instructions=)`` / etc.) and any
   module-level constant whose name (case-insensitive) contains
   ``prompt`` / ``instruction`` / ``system_`` MUST be English-bodied.
   The trigger is CJK character ratio (CJK Unified + Kana + Hangul) above
   30% over non-whitespace characters. The threshold leaves room for short
   embedded examples (real Chinese user phrases inside an otherwise-English
   prompt -- see PR #974 for the reference fix).

I18N_NOT_IN_CONFIG
   Any dict literal outside ``config/`` whose keys form a multi-language map
   -- at least two of ``{'zh', 'en', 'ja', 'ko', 'ru', 'zh-CN', 'zh-TW',
   'es', 'pt'}`` AND including ``'en'`` -- with non-ASCII literal text values
   (flat ``dict[lang, str]`` or nested literal containers such as
   ``dict[lang, dict[...]]`` / ``dict[lang, tuple[...]]``) is flagged.
   Frontend UI copy belongs in frontend locale bundles (``static/locales/*.json``
   or ``frontend/plugin-manager/src/i18n/``) with stable structured keys from
   the backend; only LLM prompts, character lines, persisted backend text, or
   standalone non-SPA callback pages belong in ``config/prompts/prompts_*.py``.
   Pre-existing nested dicts outside ``config/`` are ratcheted in
   ``LEGACY_NESTED_I18N_EXEMPTIONS`` (may only shrink, never grow).

PROMPT_UI_COPY
   Guard against putting frontend UI display copy into ``config/prompts/`` or
   serving ``config.prompts`` prose directly as HTTP error / UI notification
   payloads:
   1. Inside ``config/prompts/**/*.py``, module-level constants/functions with
      explicit frontend-UI display names (e.g. ``*_TOAST*``, ``*_BUTTON_LABEL*``,
      ``*_UI_TEXT*``, ``*_UI_ERROR*``, ``*_FRONTEND*``, ``*_MODAL_TITLE*``)
      and HTML UI snippets (``<!DOCTYPE html>``, ``data-i18n``, HTML tags like
      ``<html>``/``<div>...</div>``/``<button>...</button>``) are flagged.
   2. Outside ``config/``, passing symbols imported from ``config.prompts``
      into ``HTTPException(..., detail=...)`` or explicit UI payload keys
      (``ui_notice``, ``toast``, ``button_label``, ``modal_title``, etc.) is
      flagged.

Suppression
-----------
Append ``# noqa: INLINE_PROMPT_NON_EN``, ``# noqa: I18N_NOT_IN_CONFIG``, or
``# noqa: PROMPT_UI_COPY`` to any line spanned by the offending node (start
line through end line -- useful for triple-quoted strings and multi-line dicts).
Bare ``# noqa`` matches any code in this script. Use sparingly and leave a
brief rationale (for example, standalone non-SPA OAuth HTML callback pages).

Known boundaries
----------------
This tool is a lightweight AST heuristic, not a Python interpreter or full
inter-procedural control-flow analyzer:
- Scope tracking runs in source order within each scope; late module imports
  placed below functions that reference them, ``global``/``nonlocal``
  rebindings across nested scopes, and multi-hop dynamic aliasing are out of
  scope.
- ``# noqa`` matching scans source lines (consistent with sibling repo guards),
  not tokenized comments.
- ``PROMPT_UI_COPY`` checks explicit UI naming/HTML in ``config/prompts/`` and
  ``HTTPException``/UI payload references to ``config.prompts``; plain
  single-language error strings still rely on code review.

Output
------
Every violation prints as ``path:line:col  CODE  message``. Exit 1 on any
violation, 0 otherwise.

Usage:
    python scripts/check_prompt_hygiene.py [paths...]
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path
from typing import Iterable, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_PATHS: list[str] = ["."]

# Directories never descended into during general scanning. ``config/prompts/``
# is handled separately by ``PromptUiCopyChecker``; other files under ``config/``
# remain out of scope. ``plugin/`` payloads are third-party; ``tests/`` uses
# multi-lang fixtures intentionally; ``frontend/``, ``static/``, ``templates/``
# do not host backend Python LLM call sites.
EXCLUDE_DIRS = {
    ".venv", "venv",
    ".git", "__pycache__", ".tox", ".mypy_cache", ".ruff_cache", ".pytest_cache",
    "dist", "build", "node_modules",
    "frontend", "static", "templates",
    "config", "plugin", "tests",
    "local_server",  # subprocess-spawned TTS / telemetry servers -- no LLM call sites
}

# Directories excluded even when scanning inside ``config/prompts/`` or external
# target roots (caches and virtualenvs only).
ALWAYS_EXCLUDE_DIRS = {
    ".venv", "venv",
    ".git", "__pycache__", ".tox", ".mypy_cache", ".ruff_cache", ".pytest_cache",
    "dist", "build", "node_modules",
}

# This script defines the language-code set and UI patterns as part of its
# rules, which would make it trip on itself. Skip it.
EXCLUDE_FILES = {
    "scripts/check_prompt_hygiene.py",
}

# Ratchet for pre-existing nested multi-language dicts outside ``config/``
# (map of repo-relative POSIX path -> exact count of legacy nested dicts).
# Flat multi-language dicts are never exempt. Any new file or any increase in
# count fails immediately; shrinking a file without updating this table fails
# on whole-repo runs with ``STALE_EXEMPTION`` so the debt may only shrink.
LEGACY_NESTED_I18N_EXEMPTIONS: dict[str, int] = {
    "main_logic/topic/delivery.py": 1,
    "main_logic/topic/signals.py": 1,
    "main_routers/game_router/drawing_guess.py": 1,
    "memory/temporal.py": 1,
    "utils/legacy_persona_presets.py": 3,
    "utils/persona_presets.py": 9,
    "utils/web_scraper/proactive_candidate.py": 1,
    "utils/web_scraper/youtube_feed.py": 1,
}

# CJK ratio threshold. Strings above this are considered "non-English-bodied".
# 30% gives room for inlined real-language examples inside an otherwise-
# English prompt. Tweaking down is safe; tweaking up is risky.
CJK_THRESHOLD = 0.30

# Language codes recognised as i18n keys. Union of codes used by
# config/prompts/prompts_*.py (zh / zh-CN / zh-TW / en / ja / ko / ru) plus es/pt
# (used by static/locales).
LANG_CODES = {"zh", "zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
REQUIRED_LANG_KEY = "en"
MIN_LANG_KEYS = 2

# Variable / constant name regex. Case-insensitive substring match.
# False-positives at the name level are filtered by CJK_THRESHOLD on value.
PROMPT_NAME_RE = re.compile(r"prompt|instruction|system_", re.IGNORECASE)

# High-signal frontend UI display identifiers that do not belong inside
# ``config/prompts/``. Deliberately avoids linguistic terms such as bare
# ``MODAL`` (modal verbs in emotion heuristics) and LLM-facing wording like
# ``UI_LOCATION_LABELS`` or ``PERMISSION_BUTTONS_ONLY_TEXT``.
UI_SYMBOL_NAME_RE = re.compile(
    r"(?:^|_)(?:FRONTEND|TOAST|TOASTS|SNACKBAR|HUD|TOOLTIP|TOOLTIPS|BADGE|BADGES|"
    r"BANNER|BANNERS|POPUP|POPUPS|WIDGET|WIDGETS|SIDEBAR|NAVBAR|TOOLBAR|DROPDOWN|"
    r"CHECKBOX|SLIDER|TAB_LABEL|TAB_TITLE|HTML_PAGE|HTML_TEMPLATE|"
    r"BUTTON_LABEL|BUTTON_LABELS|BUTTON_TEXT|BUTTON_TEXTS|BTN_LABEL|BTN_TEXT|"
    r"CONFIRM_BTN|CANCEL_BTN|SUBMIT_BTN|ACTION_BUTTON|ACTION_BTN)(?:$|_)|"
    r"(?:^|_)UI_(?:TEXT|COPY|LABEL|LABELS|TITLE|TITLES|MSG|MESSAGE|MESSAGES|"
    r"NOTICE|NOTICES|ERROR|ERRORS|HINT|HINTS|TIP|TIPS|WARNING|WARNINGS|"
    r"OPTION|OPTIONS|CHOICE|CHOICES|STATUS|CARD|PANEL|HEADER|SUBTITLE|"
    r"DESC|DESCRIPTION|PLACEHOLDER|ALERT|CONFIRM|MODAL|DIALOG|BUTTON|BTN)(?:$|_)|"
    r"(?:^|_)(?:PAGE|FORM|MODAL|DIALOG|CONFIRM|ALERT)_(?:TITLE|SUBTITLE|LABEL|LABELS|"
    r"HINT|ERROR|TEXT|COPY|DESC|MSG|MESSAGE|BODY|HEADER|BTN|BUTTON)(?:$|_)",
    re.IGNORECASE,
)

# HTML UI document / markup patterns inside ``config/prompts/`` literals.
# Avoids flagging tool docs that mention a lone DOM tag like ``<select>``.
HTML_UI_SNIPPET_RE = re.compile(
    r"<!doctype\s+html|<\s*(?:html|head|body|style|script)\b|data-i18n\b|"
    r"<\s*(?:div|span|button)\b[^>]*>.*</\s*(?:div|span|button)\s*>",
    re.IGNORECASE | re.DOTALL,
)

# Dict keys whose values are frontend-rendered UI copy payloads and must not be
# fed localized strings imported from ``config.prompts``.
UI_PAYLOAD_KEYS = {
    "ui_notice", "ui_message", "ui_error",
    "toast", "toast_message",
    "button_label", "confirm_label", "cancel_label",
    "modal_title", "dialog_title",
    "tooltip", "badge_text", "banner_text",
}

# Method names whose call argument trees we inspect for inline prompts.
# Match the last component of an Attribute (``foo.ainvoke``) or a Name
# (``ainvoke``). Includes LangChain (.ainvoke / .invoke / .astream / .stream),
# OpenAI (.chat.completions.create), Anthropic (.messages.create),
# OmniRealtimeClient (.update_session / .connect / .prime_context /
# .prompt_ephemeral), and Gemini (.generate_content / .generate).
LLM_METHOD_NAMES = {
    "ainvoke", "invoke", "astream", "stream",
    "create",
    "update_session",
    "prime_context",
    "prompt_ephemeral",
    "connect",
    "generate", "generate_content",
}

# Keys whose values count as prompt content inside dict-literal messages
# like ``{"role": "system", "content": "..."}``.
PROMPT_FIELD_KEYS = {
    "content", "instructions", "system",
    "system_prompt", "system_instruction",
}

# Same set, used for kwargs (``ainvoke(..., system="...")``).
PROMPT_KWARGS = PROMPT_FIELD_KEYS

# LangChain message wrapper class names. ``SystemMessage(content=...)``
# and friends are unwrapped to their content arg.
LC_MESSAGE_NAMES = {"SystemMessage", "HumanMessage", "AIMessage", "ChatMessage"}

# CJK ranges: CJK Unified, Hiragana, Katakana, Hangul Syllables.
CJK_RANGES = (
    ("一", "鿿"),
    ("぀", "ゟ"),
    ("゠", "ヿ"),
    ("가", "힣"),
)

CODE_INLINE = "INLINE_PROMPT_NON_EN"
CODE_I18N = "I18N_NOT_IN_CONFIG"
CODE_UI_COPY = "PROMPT_UI_COPY"
CODE_STALE_EXEMPTION = "STALE_EXEMPTION"


def _has_non_ascii(s: str) -> bool:
    """Return True if ``s`` contains any non-ASCII character (codepoint > 127).

    Used to distinguish genuine i18n content (translated prose with CJK,
    Cyrillic, accented Latin) from code-mapping dicts whose values are
    pure-ASCII identifiers like 'cmn-CN' or 'Chinese'.
    """
    return any(ord(ch) > 127 for ch in s)


def _cjk_ratio(s: str) -> float:
    """Fraction of non-whitespace chars that are CJK (Unified, Kana, Hangul)."""
    cjk = 0
    total = 0
    for ch in s:
        if ch.isspace():
            continue
        total += 1
        for lo, hi in CJK_RANGES:
            if lo <= ch <= hi:
                cjk += 1
                break
    return cjk / total if total else 0.0


def _has_noqa(line: str, code: str) -> bool:
    """Return True if ``line`` contains ``# noqa`` or ``# noqa: ...,CODE,...``.

    Tolerates a trailing explanatory comment after the noqa, e.g.
    ``# noqa: CODE  # rationale``. The codes block stops at the next
    ``#`` or end-of-line -- matching ruff/flake8 behaviour.
    """
    m = re.search(r"#\s*noqa\b(?:\s*:\s*([A-Za-z0-9_,\s]+?))?(?=#|$)", line)
    if not m:
        return False
    raw = m.group(1)
    if raw is None or not raw.strip():
        return True
    codes = {c.strip() for c in raw.split(",") if c.strip()}
    return code in codes


def _span_has_noqa(source_lines: list[str], start: int, end: int, code: str) -> bool:
    """Return True if any source line in ``[start, end]`` suppresses ``code``."""
    if start <= 0:
        return False
    last = min(max(end, start), len(source_lines))
    for ln in range(start, last + 1):
        if _has_noqa(source_lines[ln - 1], code):
            return True
    return False


def _string_value(node: ast.AST | None) -> str | None:
    """Return literal string content of a Constant or JoinedStr (f-string).

    Returns None if ``node`` is not string-shaped. For f-strings, only literal
    constant segments contribute -- interpolated expressions are skipped.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for v in node.values:
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                parts.append(v.value)
        return "".join(parts)
    return None


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_literal_data_container(node: ast.AST | None) -> bool:
    """Return True if ``node`` is a literal string or container of literal data.

    Rejects dynamic expressions (calls, names, lambdas) so handler dispatch
    tables like ``{"en": handle_en, "zh": handle_zh}`` are not mistaken for
    localized text tables.
    """
    if node is None:
        return False
    if _string_value(node) is not None:
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool, type(None))):
        return True
    if isinstance(node, ast.Dict):
        if not node.keys:
            return False
        for k, v in zip(node.keys, node.values):
            if k is None or not isinstance(k, ast.Constant):
                return False
            if not _is_literal_data_container(v):
                return False
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        if not node.elts:
            return False
        return all(_is_literal_data_container(el) for el in node.elts)
    return False


def _container_has_non_ascii_text(node: ast.AST | None) -> bool:
    """Return True if any string literal nested inside ``node`` has non-ASCII text."""
    if node is None:
        return False
    s = _string_value(node)
    if s is not None:
        return _has_non_ascii(s)
    if isinstance(node, ast.Dict):
        return any(_container_has_non_ascii_text(v) for v in node.values)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(_container_has_non_ascii_text(el) for el in node.elts)
    return False


def _call_method_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute):
        return f.attr
    if isinstance(f, ast.Name):
        return f.id
    return None


def _dotted_name(node: ast.AST) -> str | None:
    """Resolve ``Name`` / nested ``Attribute`` chains to a dotted string."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


class _PromptScope:
    """Lexical scope bindings for ``config.prompts`` import resolution."""

    def __init__(self, *, is_class: bool = False) -> None:
        self.is_class = is_class
        self.prompt_syms: set[str] = set()
        self.prompt_mod_prefixes: set[str] = set()
        self.prompt_mod_aliases: set[str] = set()
        self.shadowed: set[str] = set()


def _lookup_scopes(scopes: list[_PromptScope]) -> Iterator[_PromptScope]:
    """Yield scopes visible for free-name lookup from innermost to outermost.

    Matches Python's execution model: the current (innermost) scope is always
    searched, while enclosing class-body scopes are skipped for nested
    functions, methods, lambdas, and comprehensions.
    """
    if not scopes:
        return
    yield scopes[-1]
    for scope in reversed(scopes[:-1]):
        if not scope.is_class:
            yield scope


def _bind_target_names(target: ast.AST) -> Iterator[str]:
    """Yield every plain ``Name`` identifier bound by an assignment/target AST."""
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            yield from _bind_target_names(elt)
    elif isinstance(target, ast.Starred):
        yield from _bind_target_names(target.value)


def _function_arg_names(args: ast.arguments) -> set[str]:
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _resolve_dotted_prompt_ref(dotted: str, scopes: list[_PromptScope]) -> tuple[bool, str | None]:
    """Resolve a dotted attribute chain against active lexical scopes.

    Returns ``(handled, ref)``:
    - ``(True, ref)`` when ``dotted`` refers to a non-exempt ``config.prompts`` symbol;
    - ``(True, None)`` when ``dotted`` is explicitly exempt (e.g. ``normalize_*``)
      or its root identifier is shadowed by a non-prompt local binding;
    - ``(False, None)`` when ``dotted`` is unrelated to ``config.prompts``.
    """
    root = dotted.split(".", 1)[0]
    tail = dotted.rsplit(".", 1)[-1]
    for scope in _lookup_scopes(scopes):
        for prefix in scope.prompt_mod_prefixes:
            if dotted == prefix or dotted.startswith(prefix + "."):
                if dotted != prefix and tail.startswith("normalize_"):
                    return True, None
                return True, dotted
        if root in scope.prompt_syms:
            return True, dotted
        if root in scope.shadowed:
            return True, None
    return False, None


def _resolve_name_prompt_ref(name: str, scopes: list[_PromptScope]) -> str | None:
    """Resolve a bare ``Name`` against active lexical scopes."""
    for scope in _lookup_scopes(scopes):
        if name in scope.prompt_syms or name in scope.prompt_mod_aliases:
            return name
        if name in scope.shadowed:
            return None
    return None


def _resolve_module_alias(name: str, scopes: list[_PromptScope]) -> bool:
    """Return True if ``name`` currently resolves to a ``config.prompts`` module alias."""
    for scope in _lookup_scopes(scopes):
        if name in scope.prompt_mod_aliases:
            return True
        if name in scope.prompt_syms or name in scope.shadowed:
            return False
    return False


def _find_prompt_ref(expr: ast.AST, scopes: list[_PromptScope]) -> str | None:
    """Return the first non-exempt ``config.prompts`` reference inside ``expr``."""
    if isinstance(expr, ast.Attribute):
        dotted = _dotted_name(expr)
        if dotted is not None:
            handled, ref = _resolve_dotted_prompt_ref(dotted, scopes)
            if handled:
                return ref
        # Fallback for attribute chains rooted in calls/subscripts, e.g. f(X).attr.
        return _find_prompt_ref(expr.value, scopes)

    if isinstance(expr, ast.Name):
        return _resolve_name_prompt_ref(expr.id, scopes)

    if isinstance(expr, ast.Lambda):
        for default in (*expr.args.defaults, *expr.args.kw_defaults):
            if default is not None:
                ref = _find_prompt_ref(default, scopes)
                if ref is not None:
                    return ref
        lam_scope = _PromptScope()
        lam_scope.shadowed.update(_function_arg_names(expr.args))
        return _find_prompt_ref(expr.body, [*scopes, lam_scope])

    if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        comp_scope = _PromptScope()
        comp_scopes = [*scopes, comp_scope]
        for idx, gen in enumerate(expr.generators):
            iter_scopes = scopes if idx == 0 else comp_scopes
            ref = _find_prompt_ref(gen.iter, iter_scopes)
            if ref is not None:
                return ref
            comp_scope.shadowed.update(_bind_target_names(gen.target))
            for if_clause in gen.ifs:
                ref = _find_prompt_ref(if_clause, comp_scopes)
                if ref is not None:
                    return ref
        if isinstance(expr, ast.DictComp):
            return _find_prompt_ref(expr.key, comp_scopes) or _find_prompt_ref(expr.value, comp_scopes)
        return _find_prompt_ref(expr.elt, comp_scopes)

    for child in ast.iter_child_nodes(expr):
        ref = _find_prompt_ref(child, scopes)
        if ref is not None:
            return ref
    return None


class PromptHygieneChecker(ast.NodeVisitor):
    """AST checker for backend Python files outside ``config/``.

    Uses single-pass source-order lexical scope tracking (module, class,
    function, lambda, comprehension) with single-step direct alias propagation.
    See module docstring ``Known boundaries`` for deliberate non-goals.
    """

    def __init__(self, path: Path, source_lines: list[str]) -> None:
        self.path = path
        self.source_lines = source_lines
        self.violations: list[tuple[int, int, str, str]] = []
        self.nested_i18n_hits: list[tuple[int, int, list[str]]] = []
        self._scopes: list[_PromptScope] = []
        self._in_i18n_dict_depth = 0

    def _has_active_prompt_imports(self) -> bool:
        return any(
            s.prompt_syms or s.prompt_mod_prefixes or s.prompt_mod_aliases
            for s in _lookup_scopes(self._scopes)
        )

    def _current_scope(self) -> _PromptScope:
        return self._scopes[-1]

    def _record_shadowed(self, names: Iterable[str]) -> None:
        scope = self._current_scope()
        for name in names:
            scope.prompt_syms.discard(name)
            scope.prompt_mod_aliases.discard(name)
            scope.prompt_mod_prefixes = {
                p for p in scope.prompt_mod_prefixes if p.split(".", 1)[0] != name
            }
            scope.shadowed.add(name)

    def _record_prompt_alias(self, name: str, *, is_module_alias: bool) -> None:
        scope = self._current_scope()
        scope.shadowed.discard(name)
        if is_module_alias:
            scope.prompt_syms.discard(name)
            scope.prompt_mod_prefixes.add(name)
            scope.prompt_mod_aliases.add(name)
        else:
            scope.prompt_mod_aliases.discard(name)
            scope.prompt_mod_prefixes = {
                p for p in scope.prompt_mod_prefixes if p.split(".", 1)[0] != name
            }
            scope.prompt_syms.add(name)

    def _register_prompt_import(self, node: ast.Import | ast.ImportFrom) -> None:
        scope = self._current_scope()
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "config.prompts":
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    self._record_prompt_alias(local, is_module_alias=True)
            elif mod.startswith("config.prompts."):
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    if alias.name.startswith("normalize_"):
                        self._record_shadowed((local,))
                    else:
                        self._record_prompt_alias(local, is_module_alias=False)
            elif mod == "config":
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    if alias.name == "prompts":
                        self._record_prompt_alias(local, is_module_alias=True)
                    else:
                        self._record_shadowed((local,))
            else:
                self._record_shadowed(
                    alias.asname or alias.name.split(".", 1)[0]
                    for alias in node.names
                    if alias.name != "*"
                )
        else:
            for alias in node.names:
                if alias.name == "config.prompts" or alias.name.startswith("config.prompts."):
                    if alias.asname:
                        self._record_prompt_alias(alias.asname, is_module_alias=True)
                    else:
                        scope.shadowed.discard("config")
                        scope.prompt_syms.discard("config")
                        scope.prompt_mod_prefixes.add(alias.name)
                elif alias.asname is None and (alias.name == "config" or alias.name.startswith("config.")):
                    # Re-importing the same ``config`` package preserves previously
                    # imported ``config.prompts.*`` prefixes bound on ``config`` while
                    # clearing any stale non-package symbol previously bound to ``config``.
                    scope.shadowed.discard("config")
                    scope.prompt_syms.discard("config")
                else:
                    local = alias.asname or alias.name.split(".", 1)[0]
                    self._record_shadowed((local,))

    def visit_Module(self, node: ast.Module) -> None:
        self._scopes.append(_PromptScope())
        try:
            for stmt in node.body:
                self._check_module_assign(stmt)
                self.visit(stmt)
        finally:
            self._scopes.pop()

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self._register_prompt_import(node)

    def visit_Import(self, node: ast.Import) -> None:
        self._register_prompt_import(node)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            if arg.annotation is not None:
                self.visit(arg.annotation)
        if node.args.vararg is not None and node.args.vararg.annotation is not None:
            self.visit(node.args.vararg.annotation)
        if node.args.kwarg is not None and node.args.kwarg.annotation is not None:
            self.visit(node.args.kwarg.annotation)
        if node.returns is not None:
            self.visit(node.returns)
        scope = _PromptScope()
        scope.shadowed.update(_function_arg_names(node.args))
        self._scopes.append(scope)
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scopes.pop()
        self._record_shadowed((node.name,))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)
        scope = _PromptScope()
        scope.shadowed.update(_function_arg_names(node.args))
        self._scopes.append(scope)
        try:
            self.visit(node.body)
        finally:
            self._scopes.pop()

    def _visit_comprehension(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
    ) -> None:
        # First generator's iter executes in the enclosing scope; subsequent
        # generators, filters, and result expressions execute in the comprehension scope.
        if node.generators:
            self.visit(node.generators[0].iter)
        comp_scope = _PromptScope()
        self._scopes.append(comp_scope)
        try:
            for idx, gen in enumerate(node.generators):
                if idx > 0:
                    self.visit(gen.iter)
                self.visit(gen.target)
                self._record_shadowed(_bind_target_names(gen.target))
                for if_clause in gen.ifs:
                    self.visit(if_clause)
            if isinstance(node, ast.DictComp):
                self.visit(node.key)
                self.visit(node.value)
            else:
                self.visit(node.elt)
        finally:
            self._scopes.pop()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw)
        self._scopes.append(_PromptScope(is_class=True))
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._scopes.pop()
        self._record_shadowed((node.name,))

    def _classify_rhs_prompt_binding(self, value: ast.AST) -> tuple[bool, bool]:
        """Return ``(has_prompt_ref, is_module_alias)`` for an assignment RHS."""
        if not self._has_active_prompt_imports():
            return False, False
        if isinstance(value, ast.Name) and _resolve_module_alias(value.id, self._scopes):
            return True, True
        return _find_prompt_ref(value, self._scopes) is not None, False

    def visit_Assign(self, node: ast.Assign) -> None:
        # Evaluate RHS first, then visit and bind each target left-to-right per Python semantics.
        self.visit(node.value)
        rhs_has_prompt, rhs_is_module = self._classify_rhs_prompt_binding(node.value)
        for target in node.targets:
            self.visit(target)
            if rhs_has_prompt and isinstance(target, ast.Name):
                self._record_prompt_alias(target.id, is_module_alias=rhs_is_module)
            else:
                self._record_shadowed(_bind_target_names(target))

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.annotation)
        if node.value is not None:
            self.visit(node.value)
            rhs_has_prompt, rhs_is_module = self._classify_rhs_prompt_binding(node.value)
            self.visit(node.target)
            if rhs_has_prompt and isinstance(node.target, ast.Name):
                self._record_prompt_alias(node.target.id, is_module_alias=rhs_is_module)
            else:
                self._record_shadowed(_bind_target_names(node.target))
        else:
            self.visit(node.target)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        self.visit(node.target)
        self._record_shadowed(_bind_target_names(node.target))
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self.visit(node.iter)
        self.visit(node.target)
        self._record_shadowed(_bind_target_names(node.target))
        for stmt in node.body:
            self.visit(stmt)
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
                self._record_shadowed(_bind_target_names(item.optional_vars))
        for stmt in node.body:
            self.visit(stmt)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
                self._record_shadowed(_bind_target_names(item.optional_vars))
        for stmt in node.body:
            self.visit(stmt)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.type is not None:
            self.visit(node.type)
        if node.name:
            self._record_shadowed((node.name,))
        for stmt in node.body:
            self.visit(stmt)

    def _check_module_assign(self, stmt: ast.AST) -> None:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                self._maybe_check_named(target, stmt.value)
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                self._maybe_check_named(stmt.target, stmt.value)

    def _maybe_check_named(self, target: ast.AST, value: ast.AST) -> None:
        if not isinstance(target, ast.Name):
            return
        if not PROMPT_NAME_RE.search(target.id):
            return
        s = _string_value(value)
        if s is None:
            return
        self._flag_inline(value, s, source=f"const {target.id}")

    # Rule (a): LLM call argument analysis, plus HTTPException UI-copy check.
    def visit_Call(self, node: ast.Call) -> None:
        method = _call_method_name(node)
        if method in LLM_METHOD_NAMES:
            for arg in node.args:
                self._scan_prompt_args(arg)
            for kw in node.keywords:
                if kw.arg in PROMPT_KWARGS:
                    s = _string_value(kw.value)
                    if s is not None:
                        self._flag_inline(kw.value, s, source=f"kwarg {kw.arg}=")
                elif kw.arg == "messages":
                    self._scan_prompt_args(kw.value)

        if method == "HTTPException" and self._has_active_prompt_imports():
            detail_expr: ast.AST | None = None
            if len(node.args) >= 2:
                detail_expr = node.args[1]
            for kw in node.keywords:
                if kw.arg == "detail":
                    detail_expr = kw.value
                    break
            if detail_expr is not None:
                ref = _find_prompt_ref(detail_expr, self._scopes)
                if ref is not None:
                    self._flag_ui_copy_usage(
                        node,
                        f"HTTPException detail references config.prompts symbol `{ref}`; "
                        "return a stable error_code/key + params (or single-language English fallback) "
                        "and localize user-facing API errors in frontend locale bundles.",
                    )

        self.generic_visit(node)

    def _scan_prompt_args(self, node: ast.AST) -> None:
        # List/tuple of messages -> recurse.
        if isinstance(node, (ast.List, ast.Tuple)):
            for el in node.elts:
                self._scan_prompt_args(el)
            return
        # Dict literal {"role": ..., "content": "..."}.
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                kname = _const_str(k)
                if kname in PROMPT_FIELD_KEYS:
                    s = _string_value(v)
                    if s is not None:
                        self._flag_inline(v, s, source=f'dict["{kname}"]')
            return
        # SystemMessage(content="...") / HumanMessage("...").
        if isinstance(node, ast.Call):
            method = _call_method_name(node)
            if method in LC_MESSAGE_NAMES:
                if node.args:
                    s = _string_value(node.args[0])
                    if s is not None:
                        self._flag_inline(node.args[0], s, source=f"{method}()")
                for kw in node.keywords:
                    if kw.arg == "content":
                        s = _string_value(kw.value)
                        if s is not None:
                            self._flag_inline(
                                kw.value, s, source=f"{method}(content=)"
                            )
            return
        # Bare string at top level (e.g. ainvoke("..."), prime_context(text)).
        if isinstance(node, (ast.Constant, ast.JoinedStr)):
            s = _string_value(node)
            if s is not None:
                self._flag_inline(node, s, source="positional arg")

    # Rule i18n: dict literal that looks like a flat or nested language map,
    # plus UI payload dict keys populated from config.prompts.
    def visit_Dict(self, node: ast.Dict) -> None:
        if self._has_active_prompt_imports():
            for k, v in zip(node.keys, node.values):
                kname = _const_str(k)
                if kname in UI_PAYLOAD_KEYS and v is not None:
                    ref = _find_prompt_ref(v, self._scopes)
                    if ref is not None:
                        self._flag_ui_copy_usage(
                            v,
                            f"UI payload key `{kname}` references config.prompts symbol `{ref}`; "
                            "pass a stable i18n key + params (and optional English fallback) "
                            "and localize UI copy in frontend locale bundles.",
                        )

        flagged_here = False
        if self._in_i18n_dict_depth == 0:
            keys: list[str | None] = [_const_str(k) for k in node.keys]
            if keys and all(k is not None for k in keys):
                keys_set: set[str] = {k for k in keys if k is not None}
                lang_keys = keys_set & LANG_CODES
                if len(lang_keys) >= MIN_LANG_KEYS and REQUIRED_LANG_KEY in lang_keys:
                    flat_values = [_string_value(v) for v in node.values]
                    if all(v is not None for v in flat_values):
                        # Filter out code-mapping dicts (lang -> short ASCII code/name
                        # like 'zh' -> 'cmn-CN' or 'zh' -> 'Chinese').
                        if any(_has_non_ascii(v) for v in flat_values if v is not None):
                            flagged_here = self._flag_i18n(node, sorted(lang_keys), nested=False)
                    elif (
                        all(_is_literal_data_container(v) for v in node.values)
                        and any(_container_has_non_ascii_text(v) for v in node.values)
                    ):
                        # Do not set flagged_here: an outer nested dict exempted by
                        # LEGACY_NESTED_I18N_EXEMPTIONS or a header-line noqa must
                        # never suppress checks on newly added child multi-lang dicts
                        # (especially flat dicts, which are never legacy-exempt).
                        if not self._is_noqa(node, CODE_I18N):
                            lineno = getattr(node, "lineno", 0) or 0
                            col = (getattr(node, "col_offset", 0) or 0) + 1
                            self.nested_i18n_hits.append((lineno, col, sorted(lang_keys)))

        if flagged_here:
            self._in_i18n_dict_depth += 1
            try:
                self.generic_visit(node)
            finally:
                self._in_i18n_dict_depth -= 1
        else:
            self.generic_visit(node)

    # ---- helpers ----

    def _flag_inline(self, node: ast.AST, s: str, source: str) -> None:
        ratio = _cjk_ratio(s)
        if ratio < CJK_THRESHOLD:
            return
        if self._is_noqa(node, CODE_INLINE):
            return
        lineno = getattr(node, "lineno", 0) or 0
        col = (getattr(node, "col_offset", 0) or 0) + 1
        msg = (
            f"inline prompt at {source} has {ratio:.0%} CJK characters "
            f"(threshold {int(CJK_THRESHOLD * 100)}%); rewrite the body in English "
            f"or move the multi-language LLM prompt into config/prompts/prompts_*.py "
            f"(frontend UI copy belongs in frontend locale bundles instead)."
        )
        self.violations.append((lineno, col, CODE_INLINE, msg))

    def _flag_i18n(self, node: ast.Dict, lang_keys: list[str], *, nested: bool) -> bool:
        if self._is_noqa(node, CODE_I18N):
            return False
        lineno = getattr(node, "lineno", 0) or 0
        col = (getattr(node, "col_offset", 0) or 0) + 1
        self.violations.append((lineno, col, CODE_I18N, _format_i18n_message(lang_keys, nested=nested)))
        return True

    def _flag_ui_copy_usage(self, node: ast.AST, msg: str) -> None:
        if self._is_noqa(node, CODE_UI_COPY):
            return
        lineno = getattr(node, "lineno", 0) or 0
        col = (getattr(node, "col_offset", 0) or 0) + 1
        self.violations.append((lineno, col, CODE_UI_COPY, msg))

    def _is_noqa(self, node: ast.AST, code: str) -> bool:
        start = getattr(node, "lineno", 0) or 0
        end = getattr(node, "end_lineno", start) or start
        return _span_has_noqa(self.source_lines, start, end, code)


def _docstring_constant(body: list[ast.stmt]) -> ast.Constant | None:
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[0].value
    return None


class PromptUiCopyChecker(ast.NodeVisitor):
    """AST checker for ``config/prompts/**/*.py`` to block frontend UI copy."""

    def __init__(self, path: Path, source_lines: list[str]) -> None:
        self.path = path
        self.source_lines = source_lines
        self.violations: list[tuple[int, int, str, str]] = []
        self._docstring_ids: set[int] = set()

    def _record_docstring(self, body: list[ast.stmt]) -> None:
        doc = _docstring_constant(body)
        if doc is not None:
            self._docstring_ids.add(id(doc))

    def visit_Module(self, node: ast.Module) -> None:
        self._record_docstring(node.body)
        for stmt in node.body:
            self._check_top_level_symbol(stmt)
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._record_docstring(node.body)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._record_docstring(node.body)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._record_docstring(node.body)
        self.generic_visit(node)

    def _check_top_level_symbol(self, stmt: ast.AST) -> None:
        names: list[str] = []
        start = getattr(stmt, "lineno", 0) or 0
        end = getattr(stmt, "end_lineno", start) or start

        if isinstance(stmt, ast.Assign):
            names = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            names = [stmt.target.id]
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = [stmt.name]
            # Limit suppression to the signature header rather than the whole body.
            if stmt.body:
                first_body_line = getattr(stmt.body[0], "lineno", start) or start
                end = max(start, first_body_line - 1)

        for name in names:
            if not UI_SYMBOL_NAME_RE.search(name):
                continue
            if _span_has_noqa(self.source_lines, start, end, CODE_UI_COPY):
                continue
            col = (getattr(stmt, "col_offset", 0) or 0) + 1
            msg = (
                f"symbol `{name}` in config/prompts looks like frontend UI display copy; "
                "move UI text (buttons, form/option labels, cards, toasts, user-facing API errors) "
                "to frontend locale bundles (static/locales/*.json or frontend/plugin-manager/src/i18n/) "
                "and return stable structured keys + params from the backend. "
                "If this is genuinely LLM-facing or a standalone non-SPA callback page, "
                "rename it clearly or suppress with `# noqa: PROMPT_UI_COPY` and a rationale."
            )
            self.violations.append((start, col, CODE_UI_COPY, msg))

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        s = _string_value(node)
        if s:
            self._check_html_snippet(node, s)
        # Skip visiting inner Constant children to avoid duplicate reports on one f-string.
        for v in node.values:
            if not isinstance(v, ast.Constant):
                self.visit(v)

    def visit_Constant(self, node: ast.Constant) -> None:
        if id(node) in self._docstring_ids:
            return
        if isinstance(node.value, str):
            self._check_html_snippet(node, node.value)

    def _check_html_snippet(self, node: ast.AST, text: str) -> None:
        m = HTML_UI_SNIPPET_RE.search(text)
        if not m:
            return
        start = getattr(node, "lineno", 0) or 0
        end = getattr(node, "end_lineno", start) or start
        if _span_has_noqa(self.source_lines, start, end, CODE_UI_COPY):
            return
        col = (getattr(node, "col_offset", 0) or 0) + 1
        snippet = m.group(0).replace("\n", " ")[:40]
        msg = (
            f"HTML/UI markup literal ({snippet!r}) found inside config/prompts; "
            "frontend UI markup and copy belong in frontend templates/locale bundles, "
            "not config/prompts/prompts_*.py. For standalone non-SPA callback pages "
            "(e.g. OAuth HTML), add `# noqa: PROMPT_UI_COPY` with a rationale."
        )
        self.violations.append((start, col, CODE_UI_COPY, msg))


def _format_i18n_message(lang_keys: list[str], *, nested: bool, extra_note: str = "") -> str:
    kind = "nested multi-language dict" if nested else "multi-language dict"
    base = (
        f"{kind} (keys: {', '.join(lang_keys)}) must not live in regular backend code. "
        "If this is frontend UI copy (buttons, form/option labels, cards, toasts, "
        "user-facing API errors), move it to frontend locale bundles "
        "(static/locales/*.json or frontend/plugin-manager/src/i18n/) and return a "
        "stable structured key/error_code + params. "
        "Only LLM prompts, character lines, persisted backend text, or standalone "
        "non-SPA callback pages belong in config/prompts/prompts_*.py."
    )
    return f"{base} {extra_note}".strip()


def _rel_to_repo_posix(path: Path) -> str | None:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return None


def _is_under_config_prompts(path: Path, base_root: Path) -> bool:
    """Return True if ``path`` sits under a ``config/prompts`` tree.

    For files inside the repository, checks the repo-relative path. For explicit
    external targets (e.g. ``/tmp/project/config/prompts/nested/cards.py`` or
    scanning ``nested/`` directly), inspects the resolved directory ancestors so
    deep subtrees remain classified as prompt-config modules while directory
    exclusion still operates strictly on relative path segments.
    """
    del base_root  # kept for call-site symmetry with _is_excluded_*
    rel_repo = _rel_to_repo_posix(path)
    if rel_repo is not None:
        return rel_repo.startswith("config/prompts/")

    parent_parts = path.resolve().parent.parts
    for idx in range(len(parent_parts) - 1):
        if parent_parts[idx] == "config" and parent_parts[idx + 1] == "prompts":
            return True
    return False


def _rel_parts_for_exclusion(path: Path, base_root: Path) -> tuple[str, ...]:
    """Return path parts relative to REPO_ROOT (or ``base_root`` if outside repo).

    Matching exclusion names on relative parts rather than absolute ``path.parts``
    prevents the guard from silently scanning 0 files when the checkout itself
    lives under a directory named ``build`` or ``.claude``.
    """
    resolved = path.resolve()
    try:
        return resolved.relative_to(REPO_ROOT).parts
    except ValueError:
        pass
    try:
        return resolved.relative_to(base_root.resolve()).parts
    except ValueError:
        return (path.name,)


def _is_excluded_general(path: Path, base_root: Path) -> bool:
    rel_parts = _rel_parts_for_exclusion(path, base_root)
    if set(rel_parts) & EXCLUDE_DIRS:
        return True
    rel_repo = _rel_to_repo_posix(path)
    if rel_repo is not None and rel_repo in EXCLUDE_FILES:
        return True
    return False


def _is_excluded_prompt_config(path: Path, base_root: Path) -> bool:
    rel_parts = _rel_parts_for_exclusion(path, base_root)
    return bool(set(rel_parts) & ALWAYS_EXCLUDE_DIRS)


def _iter_targets(paths: Iterable[Path]) -> Iterator[tuple[Path, str]]:
    """Yield ``(file_path, mode)`` where ``mode`` is ``'general'`` or ``'prompt_config'``."""
    seen: set[Path] = set()
    for target in paths:
        resolved_target = target.resolve()
        if resolved_target.is_file():
            if resolved_target.suffix != ".py" or resolved_target in seen:
                continue
            base_root = resolved_target.parent
            if _is_under_config_prompts(resolved_target, base_root):
                if not _is_excluded_prompt_config(resolved_target, base_root):
                    seen.add(resolved_target)
                    yield resolved_target, "prompt_config"
            elif not _is_excluded_general(resolved_target, base_root):
                seen.add(resolved_target)
                yield resolved_target, "general"
        elif resolved_target.is_dir():
            for f in sorted(resolved_target.rglob("*.py")):
                rf = f.resolve()
                if rf in seen:
                    continue
                if _is_under_config_prompts(rf, resolved_target):
                    if not _is_excluded_prompt_config(rf, resolved_target):
                        seen.add(rf)
                        yield rf, "prompt_config"
                elif not _is_excluded_general(rf, resolved_target):
                    seen.add(rf)
                    yield rf, "general"


def _parse_file(path: Path) -> tuple[ast.Module | None, list[str]]:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        print(f"{path}: skipped -- {e}", file=sys.stderr)
        return None, []
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as e:
        print(f"{path}:{e.lineno}: syntax error -- {e.msg}", file=sys.stderr)
        return None, []
    return tree, source.splitlines()


def scan_paths(paths: Iterable[Path]) -> tuple[list[tuple[Path, int, int, str, str]], dict[str, int]]:
    """Scan ``paths`` and return ``(violations, stats)``.

    ``stats`` counts scanned files per mode (``general_files``,
    ``prompt_config_files``) so tests can assert non-zero coverage.
    """
    target_list = [p.resolve() for p in paths]
    checking_whole_repo = len(target_list) == 1 and target_list[0] == REPO_ROOT

    violations: list[tuple[Path, int, int, str, str]] = []
    observed_nested: dict[str, int] = {}
    stats = {"general_files": 0, "prompt_config_files": 0}

    for file, mode in _iter_targets(target_list):
        tree, lines = _parse_file(file)
        if tree is None:
            continue

        if mode == "prompt_config":
            stats["prompt_config_files"] += 1
            ui_checker = PromptUiCopyChecker(file, lines)
            ui_checker.visit(tree)
            for lineno, col, code, msg in ui_checker.violations:
                violations.append((file, lineno, col, code, msg))
            continue

        stats["general_files"] += 1
        checker = PromptHygieneChecker(file, lines)
        checker.visit(tree)
        for lineno, col, code, msg in checker.violations:
            violations.append((file, lineno, col, code, msg))

        rel_repo = _rel_to_repo_posix(file)
        if checker.nested_i18n_hits:
            if rel_repo is not None:
                observed_nested[rel_repo] = len(checker.nested_i18n_hits)
            allowed = LEGACY_NESTED_I18N_EXEMPTIONS.get(rel_repo, 0) if rel_repo is not None else 0
            if len(checker.nested_i18n_hits) > allowed:
                all_lines = ", ".join(str(ln) for ln, _, _ in checker.nested_i18n_hits)
                extra_note = (
                    f"(legacy nested-dict budget for {rel_repo} is {allowed}, "
                    f"found {len(checker.nested_i18n_hits)} at lines {all_lines})"
                    if allowed
                    else ""
                )
                for lineno, col, lang_keys in checker.nested_i18n_hits[allowed:]:
                    violations.append(
                        (
                            file,
                            lineno,
                            col,
                            CODE_I18N,
                            _format_i18n_message(lang_keys, nested=True, extra_note=extra_note),
                        )
                    )

    if checking_whole_repo:
        for rel_path, expected in sorted(LEGACY_NESTED_I18N_EXEMPTIONS.items()):
            actual = observed_nested.get(rel_path, 0)
            if actual < expected:
                msg = (
                    f"LEGACY_NESTED_I18N_EXEMPTIONS[{rel_path!r}] expects {expected} "
                    f"nested dict(s), but only {actual} found; lower the budget or "
                    "remove the entry in scripts/check_prompt_hygiene.py."
                )
                violations.append((REPO_ROOT / rel_path, 1, 1, CODE_STALE_EXEMPTION, msg))

    return violations, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Enforce prompt-i18n and frontend/backend copy boundaries: "
            "inline prompts must be English; multi-language dicts must not live "
            "in regular backend code; frontend UI copy must not live in config/prompts/."
        )
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="Files/directories to scan (default: entire repo).",
    )
    args = parser.parse_args(argv)

    raw_paths = args.paths or DEFAULT_PATHS
    targets = [Path(p) if Path(p).is_absolute() else REPO_ROOT / p for p in raw_paths]

    violations, _stats = scan_paths(targets)
    for file, lineno, col, code, msg in violations:
        try:
            rel = file.relative_to(REPO_ROOT)
        except ValueError:
            rel = file
        print(f"{rel}:{lineno}:{col}  {code}  {msg}")

    if violations:
        print(
            f"\n{len(violations)} prompt-hygiene violation(s) found.\n"
            "Rules:\n"
            "  - Inline LLM prompts MUST be English-only (INLINE_PROMPT_NON_EN).\n"
            "  - Multi-language dicts MUST NOT live in regular backend code (I18N_NOT_IN_CONFIG):\n"
            "    frontend UI copy -> static/locales/*.json or frontend/plugin-manager/src/i18n/;\n"
            "    backend LLM prompts/character lines/persisted text -> config/prompts/prompts_*.py.\n"
            "  - Frontend UI display copy MUST NOT be placed in config/prompts/ or served via\n"
            "    HTTPException/UI payload keys from config.prompts (PROMPT_UI_COPY).\n"
            "To override a verified exception on a single node, append `# noqa: <CODE>` with a rationale.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
