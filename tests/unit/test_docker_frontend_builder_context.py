"""The Docker frontend-builder stage must copy every repo path the frontend builds read.

Both Dockerfiles build three frontends in a stage that copies a hand-picked
list of directories (the frontend projects plus a few ``static/`` subdirs).
When a frontend source file starts importing something outside its own project
directory that is not in that list, ``npm run build-only`` / ``npm run build``
fails with ``UNRESOLVED_IMPORT`` inside Docker only -- the dev build and the
desktop build run against the full checkout and stay green. The Docker Build
workflow does not run on pull requests, so the breakage first shows up on main
(#3851: ``static/plugin-ui-sdk/display.js?raw`` added by #3643).

This test statically resolves the cross-project relative imports and checks
that the frontend-builder stage of both Dockerfiles copies a directory that
contains each target, at the same path under ``/src``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path, PurePosixPath

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILES = ("Dockerfile", "Dockerfile.full")
BUILD_ROOT = PurePosixPath("/src")

# What each frontend build in the Docker stage actually reads:
#  - plugin-manager runs `build-only` (plain `vite build`): type-only imports are
#    erased and test / e2e files are not part of the bundle -- except in .vue
#    files, where @vue/compiler-sfc reads the imported types used by
#    defineProps<T>() / defineEmits<T>(), so .vue keeps type imports. This is
#    deliberately approximate: a .vue type import used only for e.g. ref<T>()
#    is also kept (over-reports), and types reached through an imported .ts
#    file are not followed (see the known limits below).
#  - react-neko-chat runs `tsc -b && vite build`; tsconfig.app.json includes the
#    *.test.ts(x) files, so tests and type-only imports must resolve as well.
#  - app-shell runs `tsc --noEmit && node scripts/build.mjs`; tsconfig.json
#    includes src/**/*.ts (including *.test.ts), ../shared-contracts/**/*.ts,
#    and vite.config.ts, so tests and type-only imports must resolve as well.
FRONTENDS = {
    "app-shell": {"include_tests": True, "include_type_imports": True, "runs_tsc": True},
    "plugin-manager": {"include_tests": False, "include_type_imports": False, "runs_tsc": False},
    "react-neko-chat": {"include_tests": True, "include_type_imports": True, "runs_tsc": True},
}
SCRIPT_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"}
STYLE_SUFFIXES = {".css", ".scss", ".sass", ".less"}
SOURCE_SUFFIXES = SCRIPT_SUFFIXES | STYLE_SUFFIXES | {".vue"}
# Besides src/, the Docker builds also read these files at the project root:
# `vite build` loads vite.config.* (bundling its relative imports) and
# index.html, and both `vite build` and `tsc -b` follow the tsconfig chain
# (`extends`, `references`, `files` / `include`). Root *.d.ts files are pulled in
# by tsconfig includes.
ROOT_ENTRY_GLOBS = ("vite.config.*", "index.html", "*.d.ts")
TEST_FILE = re.compile(r"\.(test|spec|e2e)\.[^.]+$")
TEST_DIRS = {"e2e", "__tests__", "tests"}

# Module specifiers in script sources: `import ... from '...'`,
# `export ... from '...'`, side-effect `import '...'`, dynamic `import('...')`
# (comments such as /* @vite-ignore */ allowed before the argument),
# `import.meta.glob('...')` and `new URL('...', ...)`. Only literal relative
# paths are checked; template literals with `${}` cannot be resolved statically.
# JS / TS comments are stripped first (_strip_js_comments), so a `//` comment
# with quotes or parentheses inside an import clause cannot hide the import.
# `/// <reference path="...">` is read before stripping.
# Known limits (none of these occur in either frontend today): asset URLs in a
# .vue <template> (`<img src="../...">`), build scripts run from package.json
# (e.g. scripts/*.mjs), paths built at runtime (path.resolve(...)), scss
# `@use` / `@forward` and the second path of `@import 'a', 'b'`, and types
# reached through an imported .ts file from a .vue defineProps<T>() are not
# followed. The comment lexer treats `/` after any other `)` as division (only
# `if` / `while` / `for` / `with` heads are tracked). A tsconfig `include`
# inherited through `extends` is not applied.
# Also approximate (rare forms; listed rather than handled):
#  - a template literal nested inside `${ }` that contains `/*` (e.g.
#    `a${x ? `/*` : ''}`) opens a fake block comment and can hide later imports;
#  - tsconfig `files` / `include` paths outside the project are required for
#    plugin-manager too, although its `vite build` does not read them
#    (over-reports); for react-neko-chat those outside files are only checked
#    as paths, their own imports are not scanned;
#  - `/// <reference path>` counts for plugin-manager as well (over-reports) and
#    is matched before comments are stripped, so such a line inside `/** */`
#    also counts;
#  - a project tsconfig without `files` / `include` is treated as `**/*` even
#    when it is only an `extends` base, and that scan also picks up .js / .css /
#    .html under e.g. public/ or scripts/ (tsc itself only compiles TS files).
# _builder_copies handles shell-form local COPY and rejects unsupported forms.
# _covered assumes exact destinations, without ADD or COPY --exclude.
# The deployment contract checks .dockerignore separately. A glob with a wildcard in a
# directory segment (e.g. `static/icon?/*.svg`) may over-report.
# Group "type" captures a leading `type` keyword (type-only import / export).
# The clause between `import`/`export` and `from` may span lines (multi-line
# named imports) but never another import/export statement, so a bare
# `export type { Foo }` cannot swallow the value import on the next line.
# `typeof import('...')` is captured as a type reference ("tof"), so it is kept
# only where type imports matter (react-neko-chat's `tsc -b`).
# Known approximation (errs on the safe side): a bare `import('...')` in a type
# position, e.g. `type X = import('...').Y`, counts as a runtime reference and
# may ask for a COPY the build does not strictly need.
# `import.meta.glob([...])` arrays are handled by GLOB_ARRAY so that every
# literal in the array is checked, not just the first.
SPECIFIER = re.compile(
    r"""(?:
        \b(?:import|export)\s+(?P<type>type\s+)?(?:(?:(?!\b(?:import|export)\b)[^'"`;=()])*?\s+from\s+)?
      | (?P<tof>\btypeof\s+import\s*\(\s*(?:/\*.*?\*/\s*)*)
      | (?<!typeof\s)\bimport\s*\(\s*(?:/\*.*?\*/\s*)*
      | (?P<glob>\bimport\.meta\.glob\s*\(\s*)
      | \bnew\s+URL\s*\(\s*
    )(?P<q>['"`])(?P<spec>\.\.?/[^'"`$]+)(?P=q)""",
    re.VERBOSE | re.DOTALL,
)
# The array body skips whole string literals, so a `]` inside a pattern such as
# './[ab].json' does not end the array early.
GLOB_ARRAY = re.compile(
    r"""\bimport\.meta\.glob\s*\(\s*\[(?P<items>(?:[^\]'"`]|'[^']*'|"[^"]*"|`[^`]*`)*)\]"""
)
LITERAL = re.compile(r"""(?P<q>['"`])(?P<spec>!?\.\.?/[^'"`$]+)(?P=q)""")


TRIPLE_SLASH_PATH = re.compile(r"""^[ \t]*///[ \t]*<reference\s+path\s*=\s*(['"])(?P<spec>[^'"]+)\1""", re.M)
CSS_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?(['"]?)(?P<spec>\.\.?/[^'")\s;]+)\1""")
CSS_URL = re.compile(r"""\burl\(\s*(['"]?)(?P<spec>\.\.?/[^'")\s]+)\1\s*\)""")
HTML_REF = re.compile(r"""\b(?:src|href)\s*=\s*(['"])(?P<spec>\.\.?/[^'"]+)\1""")
VUE_BLOCK = re.compile(
    r"<(?P<tag>script|style)\b(?P<attrs>[^>]*?)(?<!/)>(?P<body>.*?)</(?P=tag)\s*>", re.S | re.I
)
VUE_SELF_CLOSING = re.compile(r"<(?:script|style)\b(?P<attrs>[^>]*?)/>", re.I)
VUE_LANG = re.compile(r"""\blang\s*=\s*(['"])(?P<lang>\w+)\1""")
# Style languages with `//` line comments (plain CSS only has /* */).
LINE_COMMENT_STYLES = {"scss", "sass", "less"}
VUE_SRC = re.compile(r"""\bsrc\s*=\s*(['"])(?P<spec>\.\.?/[^'"]+)\1""")

# A `/` starts a regex literal (not division) after these characters or keywords.
_REGEX_AFTER_CHARS = set("(,=:[!&|?{};+-*%~^>")  # `>` covers `=>`
_REGEX_AFTER_WORDS = {
    "return", "typeof", "case", "do", "else", "in", "of", "new", "delete",
    "void", "throw", "yield", "await", "instanceof",
}
# `(...)` after these keywords closes a statement head, so a `/` right after
# its `)` starts a regex literal (`if (x) /re/.test(y)`), not a division.
_CONTROL_WORDS = {"if", "while", "for", "with"}


def _blank(text: str) -> str:
    """Replace everything except newlines with spaces (keeps line numbers)."""
    return re.sub(r"[^\n]", " ", text)


def _strip_js_comments(text: str) -> str:
    """Blank out // and /* */ comments, leaving strings and regex literals intact.

    A small lexer rather than a regex, so that `//` inside a string
    ('https://...') or a regex literal is not taken for a comment, and quotes
    or parentheses inside a comment cannot derail the import matching.
    Template literals are copied up to the next unescaped backtick; nested
    templates inside `${}` are not tracked (good enough for import scanning).
    """
    out: list[str] = []
    n = len(text)
    i = 0
    prev = ""  # last significant (non-space) code character emitted
    parens: list[bool] = []  # for each open `(`: does it follow a control keyword?
    word = ""  # identifier ending at `prev`, if any
    word_open = False
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = text.find("\n", i)
            j = n if j < 0 else j
            out.append(_blank(text[i:j]))
            i = j
            continue
        if c == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blank(text[i:j]))
            i = j
            continue
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                elif c != "`" and text[j] == "\n":
                    break  # unterminated ordinary string: stop at end of line
                j += 1
            j = min(j + 1, n)
            out.append(text[i:j])
            i = j
            prev, word, word_open = c, "", False
            continue
        if c == "/" and (
            prev == "" or prev in _REGEX_AFTER_CHARS or (word in _REGEX_AFTER_WORDS and prev == word[-1:])
        ):
            j = i + 1
            in_class = False
            while j < n and text[j] != "\n":
                ch = text[j]
                if ch == "\\":
                    j += 2
                    continue
                if in_class:
                    in_class = ch != "]"
                elif ch == "[":
                    in_class = True
                elif ch == "/":
                    break
                j += 1
            j = min(j + 1, n)
            out.append(text[i:j])
            i = j
            prev, word, word_open = ")", "", False  # a regex is an operand
            continue
        out.append(c)
        if c == "(":
            parens.append(word in _CONTROL_WORDS and prev == word[-1:])
        if c.isspace():
            word_open = False
        elif c == ")" and parens and parens.pop():
            prev, word, word_open = ";", "", False  # end of `if (...)`: a regex may follow
        else:
            if c.isalnum() or c in "_$":
                word = word + c if word_open else c
                word_open = True
            else:
                word, word_open = "", False
            prev = c
        i += 1
    return "".join(out)


def _strip_css_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", lambda m: _blank(m.group(0)), text, flags=re.S)


# A Vite dev server may serve installed dependencies or broad parent directories.
# Only ignore literal directory declarations in server.fs.allow. The same URL
# in a plugin or a build-time read must still appear in the COPY check.
VITE_FS_ALLOW = re.compile(r"\bserver\s*:\s*\{[^{}]*\bfs\s*:\s*\{\s*allow\s*:\s*\[[^\]]*\]")
VITE_ALLOW_DIRECTORY = re.compile(
    r"""(?<=[,\[])\s*fileURLToPath\(\s*new\s+URL\(\s*(['"])[^'"]*\1\s*,\s*import\.meta\.url\s*\)\s*\)\s*(?=[,\]])"""
)


def _script_specifiers(text: str, include_type_imports: bool, *, vite_config: bool = False) -> list[str]:
    refs = [m.group("spec") for m in TRIPLE_SLASH_PATH.finditer(text)]
    source = _strip_js_comments(text)
    if vite_config:
        source = VITE_FS_ALLOW.sub(lambda m: VITE_ALLOW_DIRECTORY.sub("", m.group()), source)
    return refs + _specifiers(source, include_type_imports)


def _style_specifiers(text: str, lang: str = "css") -> list[str]:
    # scss / sass / less also have `//` line comments; the JS lexer handles
    # both comment forms and leaves quoted strings alone.
    text = _strip_js_comments(text) if lang in LINE_COMMENT_STYLES else _strip_css_comments(text)
    found = [(m.start(), m.group("spec")) for m in CSS_IMPORT.finditer(text)]
    found += [(m.start(), m.group("spec")) for m in CSS_URL.finditer(text)]
    # `@import url(...)` matches both patterns; keep each path once, in order.
    return list(dict.fromkeys(_strip_query(spec) for _, spec in sorted(found)))


def _html_specifiers(text: str) -> list[str]:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return [_strip_query(m.group("spec")) for m in HTML_REF.finditer(text)]


def _blank_sfc_comments(text: str) -> str:
    """Blank `<!-- -->` at the top level of an SFC, not inside <script>/<style>."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("<!--", i):
            j = text.find("-->", i + 4)
            j = len(text) if j < 0 else j + 3
            out.append(_blank(text[i:j]))
            i = j
            continue
        block = VUE_BLOCK.match(text, i)
        if block:
            out.append(block.group(0))  # block bodies are handled by their own lexer
            i = block.end()
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _file_specifiers(path: Path, include_type_imports: bool) -> list[str]:
    """Relative references a build reads from one file, by file type."""
    text = path.read_text(encoding="utf-8")
    if path.stem == "vite.config" and path.suffix in SCRIPT_SUFFIXES:
        return _script_specifiers(text, include_type_imports, vite_config=True)
    return _text_specifiers(text, path.suffix, include_type_imports)


def _text_specifiers(text: str, suffix: str, include_type_imports: bool) -> list[str]:
    suffix = suffix.lower()
    if suffix in SCRIPT_SUFFIXES:
        return _script_specifiers(text, include_type_imports)
    if suffix in STYLE_SUFFIXES:
        return _style_specifiers(text, suffix[1:])
    if suffix == ".html":
        return _html_specifiers(text)
    if suffix == ".vue":
        specs: list[str] = []
        # compiler-sfc ignores commented-out blocks
        text = _blank_sfc_comments(text)
        # self-closing tags only count outside <script>/<style> bodies
        top_level = VUE_BLOCK.sub(lambda m: _blank(m.group(0)), text)
        for block in VUE_SELF_CLOSING.finditer(top_level):
            specs += [_strip_query(m.group("spec")) for m in VUE_SRC.finditer(block.group("attrs"))]
        for block in VUE_BLOCK.finditer(text):
            # <style src="..."> / <script src="..."> pull in an external file
            specs += [_strip_query(m.group("spec")) for m in VUE_SRC.finditer(block.group("attrs"))]
            body = block.group("body")
            if block.group("tag").lower() == "script":
                # compiler-sfc reads the types used by defineProps<T>() etc.
                specs += _script_specifiers(body, True)
            else:
                lang = VUE_LANG.search(block.group("attrs"))
                specs += _style_specifiers(body, lang.group("lang").lower() if lang else "css")
        return specs
    return []


def _load_jsonc(path: Path) -> dict:
    """tsconfig files are JSON with comments and trailing commas."""
    text = _strip_js_comments(path.read_text(encoding="utf-8-sig"))
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    return json.loads(text)


def _tsconfig_specifiers(path: Path) -> tuple[list[str], list[str] | None]:
    """(other tsconfigs via extends / references, input paths via files / include)."""
    data = _load_jsonc(path)
    specs: list[str] = []
    extends = data.get("extends", [])
    for spec in [extends] if isinstance(extends, str) else extends:
        if spec.startswith("."):  # bare names are npm packages
            # TypeScript appends .json to a relative extends that lacks it
            specs.append(spec if spec.endswith(".json") else spec + ".json")
    for ref in data.get("references", []):
        ref_path = Path(os.path.normpath(path.parent / ref["path"]))
        specs.append(ref["path"] + ("/tsconfig.json" if ref_path.suffix != ".json" else ""))
    inputs = [p for key in ("files", "include") for p in data.get(key, [])]
    if "files" not in data and "include" not in data:
        return specs, None  # tsc then compiles everything under the config's dir
    return specs, inputs


def _strip_query(spec: str) -> str:
    return spec.split("?", 1)[0].split("#", 1)[0]


def _specifiers(text: str, include_type_imports: bool) -> list[str]:
    """Relative paths the build resolves, in source order.

    `?raw` / `#hash` suffixes are stripped from module specifiers; glob patterns
    are kept as-is because `?` is a wildcard there.
    """
    found: list[tuple[int, str]] = []
    for match in SPECIFIER.finditer(text):
        if (match.group("type") or match.group("tof")) and not include_type_imports:
            continue
        spec = match.group("spec")
        found.append((match.start(), spec if match.group("glob") else _strip_query(spec)))
    for match in GLOB_ARRAY.finditer(text):
        for item in LITERAL.finditer(match.group("items")):
            # vite glob negation patterns ('!../x') exclude files, never read them
            if not item.group("spec").startswith("!"):
                found.append((match.start("items") + item.start(), item.group("spec")))
    return [spec for _, spec in sorted(found)]


def _is_test_file(path: Path, project: Path) -> bool:
    rel = path.relative_to(project)
    return bool(TEST_FILE.search(path.name)) or any(part in TEST_DIRS for part in rel.parts)


def _cross_project_targets(name: str) -> dict[str, list[str]]:
    """Repo-relative targets outside the project dir -> importing files."""
    cfg = FRONTENDS[name]
    project = ROOT / "frontend" / name
    targets: dict[str, list[str]] = {}

    pending: list[Path] = []
    seen: set[Path] = set()

    def enqueue(path: Path) -> None:
        if path in seen or not path.is_file() or "node_modules" in path.parts:
            return
        if path.suffix not in SOURCE_SUFFIXES and path.suffix != ".html":
            return
        if not cfg["include_tests"] and _is_test_file(path, project):
            return
        seen.add(path)
        pending.append(path)

    def resolve_in_project(target: Path) -> Path | None:
        """The file an in-project specifier loads (extension / index lookup)."""
        if target.is_file():
            return target
        # TS sources import siblings by their emitted name: './x.js' -> x.ts
        ts_twin = {".js": ".ts", ".jsx": ".tsx", ".mjs": ".mts", ".cjs": ".cts"}.get(target.suffix)
        if ts_twin and target.with_suffix(ts_twin).is_file():
            return target.with_suffix(ts_twin)
        for suffix in (*sorted(SCRIPT_SUFFIXES), ".vue"):
            if target.with_name(target.name + suffix).is_file():
                return target.with_name(target.name + suffix)
            if (target / f"index{suffix}").is_file():
                return target / f"index{suffix}"
        return None

    def add(path: Path, specs: list[str]) -> None:
        for spec in specs:
            target = Path(os.path.normpath(path.parent / spec))
            if target.is_relative_to(project):
                # Always copied, but follow it: e.g. vite.config.ts importing
                # ./build/preset.ts, which may import a shared repo file.
                if not any(ch in spec for ch in "*?[{"):
                    local = resolve_in_project(target)
                    if local is not None:
                        enqueue(local)
                continue
            # Outside the repo can never be copied from the build context; keep
            # it as a visible (uncoverable) entry instead of crashing.
            rel = target.relative_to(ROOT).as_posix() if target.is_relative_to(ROOT) else str(target)
            targets.setdefault(rel, []).append(path.relative_to(ROOT).as_posix())

    for path in sorted((project / "src").rglob("*")):
        enqueue(path)
    for pattern in ROOT_ENTRY_GLOBS:
        for path in sorted(project.glob(pattern)):
            enqueue(path)

    # Follow the tsconfig chain from the project's tsconfig.json. Only
    # extends / references are tsconfigs; files / include are inputs, which
    # `tsc -b` compiles (so they are scanned too where the build runs tsc).
    configs = [project / "tsconfig.json"]
    seen_configs: set[Path] = set()
    while configs:
        tsconfig = configs.pop()
        if tsconfig in seen_configs or not tsconfig.is_file():
            continue
        seen_configs.add(tsconfig)
        refs, inputs = _tsconfig_specifiers(tsconfig)
        if inputs is None:
            # Default include ("**/*") -- only meaningful for a project's own
            # tsconfig; an extended base config outside the project is not compiled.
            inputs = ["**/*"] if tsconfig.is_relative_to(project) else []
        add(tsconfig, refs)
        configs += [Path(os.path.normpath(tsconfig.parent / spec)) for spec in refs]
        outside = [p for p in inputs if not Path(os.path.normpath(tsconfig.parent / p)).is_relative_to(project)]
        add(tsconfig, outside)
        if cfg["runs_tsc"]:
            for pattern in inputs:
                base = Path(os.path.normpath(tsconfig.parent / pattern))
                if not base.is_relative_to(project):
                    continue
                if base.is_dir():
                    matches = base.rglob("*")
                elif any(ch in pattern for ch in "*?"):
                    try:
                        matches = list(tsconfig.parent.glob(pattern))
                    except ValueError:  # e.g. 'src/**.ts', which tsc rejects too
                        matches = []
                else:
                    matches = [base]
                for path in sorted(matches):
                    enqueue(path)

    while pending:
        path = pending.pop()
        add(path, _file_specifiers(path, cfg["include_type_imports"]))
    return targets


def _builder_instructions(dockerfile: str) -> list[str]:
    """Logical instructions of the frontend-builder stage, in execution order."""
    text = (ROOT / "docker" / dockerfile).read_text(encoding="utf-8")
    # Like Docker: drop comment lines first (they never take part in line
    # continuation), then join backslash-continued instructions. Otherwise a
    # comment ending in `\` would swallow the next FROM and lose the stage
    # boundary.
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    lines = re.sub(r"\\\s*\n", " ", text).splitlines()
    instructions = []
    in_stage = False
    for line in lines:
        stripped = line.strip()
        if re.match(r"FROM\s", stripped, re.IGNORECASE):
            in_stage = bool(re.search(r"\bAS\s+frontend-builder\b", stripped, re.IGNORECASE))
            if in_stage:
                instructions.append(stripped)
            continue
        if in_stage and stripped:
            instructions.append(stripped)
    return instructions


def _builder_copies(dockerfile: str, *, before: int | None = None) -> list[tuple[str, PurePosixPath]]:
    """Local source/destination pairs, optionally as seen by an earlier build step."""
    copies: list[tuple[str, PurePosixPath]] = []
    for stripped in _builder_instructions(dockerfile)[:before]:
        if not re.match(r"COPY\s", stripped, re.IGNORECASE):
            continue
        tokens = stripped.split()[1:]
        flags = [a for a in tokens if a.startswith("--")]
        if any(f.lower().startswith("--from") for f in flags):
            continue  # copies from another stage / image, not the build context
        args = [a for a in tokens if not a.startswith("--")]
        if (
            not args
            or args[0].startswith("[")
            or any(a.startswith("<<") for a in args)
            or len(args) < 2
        ):
            raise AssertionError(
                f"{dockerfile}: unsupported or malformed COPY syntax in frontend-builder: {stripped!r}"
            )
        dst = PurePosixPath(args[-1])
        for src in args[:-1]:
            copies.append((src.rstrip("/"), dst))
    assert copies, f"{dockerfile}: 没解析出 frontend-builder 阶段的 COPY，解析规则已失效"
    return copies


def _covered(target: str, copies: list[tuple[str, PurePosixPath]]) -> bool:
    for src, dst in copies:
        if (target == src or target.startswith(src + "/")) and dst == BUILD_ROOT / src:
            return True
    return False


def test_vite_dev_server_allowlist_is_not_an_asset_import(tmp_path):
    text = """
        const build = fileURLToPath(new URL('../../static/css/neko-ui.css', import.meta.url))
        export default { server: { port: 5173, fs: { allow: [
          // A dev server may serve these directories without bundling them.
          fileURLToPath(new URL('../../node_modules', import.meta.url)),
          fileURLToPath(new URL('../../static', import.meta.url)),
          readFileSync(fileURLToPath(new URL('../../allow.txt', import.meta.url))),
        ] } } }
        const later = new URL('../../static/icons/icon.svg', import.meta.url)
    """
    vite = tmp_path / "vite.config.ts"
    vite.write_text(text, encoding="utf-8")
    assert _file_specifiers(vite, True) == [
        "../../static/css/neko-ui.css", "../../allow.txt", "../../static/icons/icon.svg",
    ]
    assert "../../node_modules" in _text_specifiers(text, ".ts", True)


def test_scanner_still_sees_the_known_cross_project_imports():
    # 防假绿：解析规则失效时下面的检查会因为"什么都没扫到"而通过。
    targets = _cross_project_targets("plugin-manager")
    assert "static/plugin-ui-sdk/display.js" in targets
    assert any(t.startswith("static/assets/tutorial/") for t in targets)
    # 仅类型导入在 build-only 下会被擦除，不应计入（只核对已知的这几个文件，
    # 以后真有值导入并补了 COPY，不应让这条自检误报）
    type_only = {
        "frontend/plugin-manager/src/composables/usePluginDisplay.ts",
        "frontend/plugin-manager/src/composables/usePluginDisplayDialog.ts",
        "frontend/plugin-manager/src/composables/pluginDisplaySession.ts",
    }
    for path in type_only:
        assert (ROOT / path).is_file(), f"{path} 不存在了，请更新这条自检"
    leaked = {t: f for t, f in targets.items() if type_only & set(f)}
    assert not leaked, f"仅类型导入被当成了运行时引用：{leaked}"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import a from '../../x/a.js?raw'", ("", "../../x/a.js?raw")),
        ("import {\n  a,\n  b,\n} from \"../y\"", ("", "../y")),
        ("import type { T } from '../t'", ("type", "../t")),
        ("export type { T } from '../t'", ("type", "../t")),
        ("export * from '../e'", ("", "../e")),
        ("import '../side.css'", ("", "../side.css")),
        ("import('../d')", ("", "../d")),
        ("import(/* @vite-ignore */ '../dc')", ("", "../dc")),
        ("import(`../tl`)", ("", "../tl")),
        ("import.meta.glob('../g/*.json')", ("", "../g/*.json")),
        ("type M = typeof import('../ti')", ("type", "../ti")),
        ("type M = typeof import(/* c */ '../tc')", ("type", "../tc")),
        ("new URL('../u.png', import.meta.url)", ("", "../u.png")),
        # 不带 from 的 export type 不能吞掉下一行的值导入
        ("export type { Foo }\nimport bar from '../x.js'", ("", "../x.js")),
        ("export { a }\nimport b from '../x.js'", ("", "../x.js")),
        ("import(`../${name}`)", None),
        ("export type Foo = { a: string }\nconst q = 1", None),
    ],
)
def test_specifier_regex(source, expected):
    matches = list(SPECIFIER.finditer(source))
    if expected is None:
        assert not matches, [m.group(0) for m in matches]
        return
    assert len(matches) == 1, [m.group(0) for m in matches]
    kind = "type" if (matches[0].group("type") or matches[0].group("tof")) else ""
    assert (kind, matches[0].group("spec")) == expected


@pytest.mark.parametrize("frontend", sorted(FRONTENDS))
def test_type_references_follow_each_frontends_build(frontend):
    # plugin-manager 只跑 vite build，类型引用会被擦除；react-neko-chat 的
    # tsc -b 仍要解析它们。
    source = (
        "import type { A } from '../../../plugin/a'\n"
        "type B = typeof import('../../../plugin/b')\n"
        "type D = typeof import(/* note */ '../../../plugin/d')\n"
        "import c from '../../../static/c.js'\n"
    )
    keep_types = FRONTENDS[frontend]["include_type_imports"]
    expected = ["../../../static/c.js"]
    if keep_types:
        expected = [
            "../../../plugin/a",
            "../../../plugin/b",
            "../../../plugin/d",
            "../../../static/c.js",
        ]
    assert _specifiers(source, keep_types) == expected


def test_glob_array_checks_every_literal():
    source = "const m = import.meta.glob(['./local/*.json', '../../../static/feature/*.json', '!../../../static/skip/*.json'])"
    assert _specifiers(source, False) == ["./local/*.json", "../../../static/feature/*.json"]
    assert _specifiers("import.meta.glob(['../ga/*.json'])", False) == ["../ga/*.json"]
    # 字符串里的 ] 不能被当成数组结尾
    bracket = "import.meta.glob(['./local/[ab].json', '../../../static/feature/*.json'])"
    assert _specifiers(bracket, False) == ["./local/[ab].json", "../../../static/feature/*.json"]
    assert _specifiers("import.meta.glob('../g/*.json')", False) == ["../g/*.json"]
    # glob 里的 ? 是通配符，不是 query；模块路径上的 ?raw 才要去掉
    assert _specifiers("import.meta.glob('../../../static/a?/x.png')", False) == [
        "../../../static/a?/x.png"
    ]
    assert _specifiers("import d from '../../x/d.js?raw'", False) == ["../../x/d.js"]


def test_vue_files_keep_type_imports(tmp_path, monkeypatch):
    # .vue 里 defineProps<T>() 用到的导入类型会被 compiler-sfc 读取
    project = tmp_path / "frontend" / "plugin-manager"
    (project / "src").mkdir(parents=True)
    line = "import type {{ X }} from '../../../plugin/sdk/{}'\n"
    (project / "src" / "Comp.vue").write_text(
        "<script setup lang=\"ts\">\n" + line.format("vue-t") + "</script>\n", encoding="utf-8"
    )
    (project / "src" / "util.ts").write_text(line.format("ts-t"), encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert sorted(_cross_project_targets("plugin-manager")) == ["plugin/sdk/vue-t"]


def test_builder_copies_ignore_other_stages_and_join_continuations(tmp_path, monkeypatch):
    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "Dockerfile").write_text(
        "FROM node:24-slim AS frontend-builder\n"
        "COPY --from=other /src/static/x /src/static/x\n"
        "COPY --chown=1:1 \\\n    static/y /src/static/y\n"
        "# Run: docker run \\\n"
        "FROM debian\n"
        "COPY static/z /src/static/z\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _builder_copies("Dockerfile") == [("static/y", PurePosixPath("/src/static/y"))]


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
@pytest.mark.parametrize("frontend", sorted(FRONTENDS))
def test_frontend_builder_copies_every_cross_project_import(dockerfile, frontend):
    copies = _builder_copies(dockerfile)
    missing = {
        target: files
        for target, files in _cross_project_targets(frontend).items()
        if not _covered(target, copies)
    }
    assert not missing, (
        f"docker/{dockerfile} 的 frontend-builder 阶段没有拷这些文件，"
        f"Docker 里构建 {frontend} 会报 UNRESOLVED_IMPORT（Docker Build 不在 PR 上跑，"
        f"要到合并进 main 才会暴露）：{missing}。"
        "在两个 Dockerfile 的 frontend-builder 阶段补 COPY <目录> /src/<目录>。"
    )


def test_builder_copies_handles_multi_source_and_rejects_unsupported_syntax(tmp_path, monkeypatch):
    """Multi-source local COPY checks every source; unsupported JSON-form COPY fails explicitly."""
    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "Dockerfile").write_text(
        "FROM node:24-slim AS frontend-builder\n"
        "COPY --from=other [\"/src/a\", \"/src/b\"]\n"
        "COPY frontend/app-shell missing-extra-dir /src/staging/\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _builder_copies("Dockerfile") == [
        ("frontend/app-shell", PurePosixPath("/src/staging")),
        ("missing-extra-dir", PurePosixPath("/src/staging")),
    ]

    (docker / "Dockerfile").write_text(
        "FROM node:24-slim AS frontend-builder\n"
        "COPY [\"frontend/app-shell\", \"/src/frontend/app-shell\"]\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="unsupported or malformed COPY"):
        _builder_copies("Dockerfile")


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_builder_installs_the_locked_workspaces_before_copying_sources(dockerfile):
    instructions = _builder_instructions(dockerfile)
    assert [line for line in instructions if line.startswith("WORKDIR ")] == ["WORKDIR /src"]
    runs = [(i, line) for i, line in enumerate(instructions) if line.startswith("RUN ")]
    assert len(runs) == 2
    (install_at, install), (build_at, build) = runs
    assert "target=/root/.npm" in install
    assert install.split()[2:4] == ["npm", "ci"]
    assert {"--ignore-scripts", "--include=optional", "--no-audit"} <= set(install.split())
    assert "&&" not in install and "||" not in install
    assert build.startswith("RUN --network=none ")

    # Reconstruct what npm sees in /src using the actual COPY destinations.
    workspaces = {f"frontend/{p}" for p in (*FRONTENDS, "shared-contracts", "shared-yui-guide")}
    manifests = {"package.json", "package-lock.json", *(f"{p}/package.json" for p in workspaces)}
    inputs = _builder_copies(dockerfile, before=install_at)
    assert set(inputs) == {(src, BUILD_ROOT / src) for src in manifests}
    staged = {
        dst.relative_to(BUILD_ROOT).as_posix(): json.loads((ROOT / src).read_text(encoding="utf-8"))
        for src, dst in inputs
    }
    packages = staged["package-lock.json"]["packages"]
    assert set(staged["package.json"]["workspaces"]) == set(packages[""]["workspaces"]) == workspaces
    source_copies = _builder_copies(dockerfile, before=build_at)
    for directory in workspaces:
        manifest = staged[f"{directory}/package.json"]
        link = packages[f"node_modules/{manifest['name']}"]
        assert link.get("link") and link["resolved"] == directory
        assert packages[directory]["version"] == manifest["version"]
        assert _covered(directory, source_copies), f"{directory} is still missing its sources at build time"
        for target in manifest.get("exports", {}).values():
            assert (ROOT / directory / target).is_file(), f"Missing workspace export {directory}/{target}"

    commands = [cmd.split() for cmd in build.removeprefix("RUN --network=none ").split("&&")]
    assert [cmd for cmd in commands if cmd[0] == "npm"] == [
        ["npm", "run", "build-only", "--workspace", "frontend/plugin-manager"],
        ["npm", "run", "build", "--workspace", "frontend/react-neko-chat"],
        ["npm", "run", "build", "--workspace", "frontend/app-shell"],
    ]
    outputs = {
        "frontend/plugin-manager/dist": ["index.html"],
        "static/react/neko-chat": ["neko-chat-window.iife.js", "neko-chat-window.css"],
        "static/dist/app-shell": ["init.js", "neko-pet-shell.iife.js", "neko-chat-shell.iife.js"],
    }
    checked = {cmd[2] for cmd in commands if cmd[:2] == ["test", "-s"]}
    assert {f"{path}/{file}" for path, files in outputs.items() for file in files} <= checked
    runtime = (ROOT / "docker" / dockerfile).read_text(encoding="utf-8")
    transfers = re.findall(r"^COPY\s+--from=frontend-builder\s+(\S+)\s+(\S+)", runtime, re.M)
    assert set(transfers) == {(f"/src/{path}", f"/app/{path}") for path in outputs}


@pytest.mark.parametrize("arch", ["x64", "arm64"])
def test_root_lock_supplies_linux_native_tools_without_install_scripts(arch):
    """A lock regenerated over Windows node_modules can omit Linux optional packages."""
    packages = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    # The two Vite generations use different bundlers. Honor nested installs
    # as well as hoisting, just as Node would resolve the platform binding.
    required = {
        "esbuild": f"@esbuild/linux-{arch}",
        "lightningcss": f"lightningcss-linux-{arch}-gnu",
        "rolldown": f"@rolldown/binding-linux-{arch}-gnu",
        "rollup": f"@rollup/rollup-linux-{arch}-gnu",
    }
    for tool, binding in required.items():
        installs = [PurePosixPath(p) for p in packages if p.endswith(f"node_modules/{tool}")]
        assert installs, f"Expected {tool} in the frontend build graph"
        for install in installs:
            candidates = [(base / "node_modules" / binding).as_posix() for base in (install, *install.parents)]
            package = next((packages[p] for p in candidates if p in packages), None)
            assert package, f"{binding} missing for {install}"
            assert package["version"] == packages[str(install)]["optionalDependencies"][binding]
            assert "linux" in package["os"] and arch in package["cpu"]
            assert package["integrity"].startswith("sha512-")


def test_builder_stages_match_across_runtime_variants():
    assert _builder_instructions("Dockerfile") == _builder_instructions("Dockerfile.full")


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_frontend_builder_copy_sources_exist(dockerfile):
    """Ensure every non-wildcard Stage-1 COPY source path exists in the repo."""
    missing = [
        src
        for src, _ in _builder_copies(dockerfile)
        if not any(ch in src for ch in "*?[") and not (ROOT / src).exists()
    ]
    assert not missing, (
        f"docker/{dockerfile} frontend-builder contains dangling COPY source path(s) "
        f"that no longer exist in the repository: {missing}"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # 注释里的引号 / 括号不能让整条导入漏掉
        ("import {\n  a, // don't touch\n} from '../../../static/x.js'", ["../../../static/x.js"]),
        ("import( // c\n  '../x')", ["../x"]),
        ("import {\n  a, /* (b) 'c' */\n} from '../y'", ["../y"]),
        # 注释里提到的导入不算
        ("// import q from '../q'\n/* import('../r') */", []),
        # 字符串和正则字面量里的 // 不是注释
        ("const u = 'http://a'; import w from '../w'", ["../w"]),
        ("const t = `//${x}`; import v from '../v'", ["../v"]),
        ("const r = /\\/\\/'/g; import z from '../z'", ["../z"]),
        ("const d = a / b; // '\nimport e from '../e'", ["../e"]),
        ("if (x) return /'/.test(y)\nimport f from '../f'", ["../f"]),
        # 字符串 / 模板 / 正则里的 /* 不是块注释开头
        ("const s = '/*'; import g from '../g'; const e = '*/'", ["../g"]),
        ("const s = \"a/*b\"; import h from '../h'", ["../h"]),
        ("const t = `/* ${x}`; import i from '../i'", ["../i"]),
        ("const r = /\\/\\*/; import j from '../j'", ["../j"]),
        ("const r = /a[//]'/; import j2 from '../j2'", ["../j2"]),
        ("const r = /[/*]/; import k from '../k'", ["../k"]),
        # 控制语句的 ) 后面是正则，不是除法；表达式的 ) 后面仍是除法
        ("if (ready) /[/*]/.test(value);\nimport m from '../m'", ["../m"]),
        ("while (x) /\\/\\//.exec(y)\nimport m2 from '../m2'", ["../m2"]),
        ("const a = (b) / 2; // '\nimport n from '../n'", ["../n"]),
        # 箭头函数 => 后面也是正则
        ("const f = (s) => /[/*]/.test(s);\nimport a from '../a'\nconst g = 1 /* x */", ["../a"]),
        ("const f = (s) => /^\\/*/.test(s);\nimport a2 from '../a2'\n/* x */", ["../a2"]),
        ("const h = a > /b/.source.length; import a3 from '../a3'", ["../a3"]),
        # 反过来：注释里的引号 / 反引号不能开出字符串
        ("/* ` */ import l from '../l'", ["../l"]),
    ],
)
def test_comments_are_stripped_before_matching(source, expected):
    assert _script_specifiers(source, False) == expected


def test_triple_slash_reference_path_is_followed():
    source = '/// <reference path="../../../shared/types.d.ts" />\n/// <reference types="vite/client" />\n'
    assert _script_specifiers(source, False) == ["../../../shared/types.d.ts"]


def test_style_and_html_references():
    css = (
        "@import './local.css';\n"
        "@import url('../../../static/a.css');\n"
        "/* url(../../../static/commented.png) */\n"
        ".x { background: url(../../../static/b.png?v=1); }\n"
        ".y { background: url('/static/runtime.png'); }\n"
    )
    assert _style_specifiers(css) == ["./local.css", "../../../static/a.css", "../../../static/b.png"]
    html = (
        '<link rel="icon" href="favicon.ico">\n'
        '<!-- <script src="../commented.js"></script> -->\n'
        '<script type="module" src="/src/main.ts"></script>\n'
        '<link rel="stylesheet" href="../static/c.css">\n'
    )
    assert _html_specifiers(html) == ["../static/c.css"]


def test_root_configs_and_tsconfig_chain_are_scanned(tmp_path, monkeypatch):
    # src/ 以外构建也会读的位置：vite.config、index.html、tsconfig 链、.vue 的 <style>
    project = tmp_path / "frontend" / "react-neko-chat"
    (project / "src").mkdir(parents=True)
    (project / "configs").mkdir()
    (tmp_path / "shared").mkdir()
    (project / "vite.config.ts").write_text(
        "import shared from '../../shared/vite-preset'\nexport default shared\n", encoding="utf-8"
    )
    (project / "index.html").write_text('<script src="../../shared/boot.js"></script>\n', encoding="utf-8")
    (project / "tsconfig.json").write_text(
        '{\n  // JSONC comment\n  "files": [],\n  "references": [{ "path": "./tsconfig.app.json" }, { "path": "./configs" }],\n}\n',
        encoding="utf-8",
    )
    (project / "tsconfig.app.json").write_text(
        '{ "extends": "../../shared/tsconfig.base.json", "include": ["src/**/*", "../../shared/types/**/*"] }',
        encoding="utf-8",
    )
    (project / "configs" / "tsconfig.json").write_text('{ "extends": "@tsconfig/node22/tsconfig.json" }', encoding="utf-8")
    # BOM + extends 不带 .json 后缀
    (tmp_path / "shared" / "tsconfig.base.json").write_text('\ufeff{ "extends": "./tsconfig.root" }', encoding="utf-8")
    (tmp_path / "shared" / "tsconfig.root.json").write_text("{}", encoding="utf-8")
    (project / "src" / "App.vue").write_text(
        "<template><p>don't // stop</p></template>\n"
        "<style>.a { background: url(../../../shared/bg.png) }</style>\n"
        '<style src="../../../shared/ext.css"></style>\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert sorted(_cross_project_targets("react-neko-chat")) == [
        "shared/bg.png",
        "shared/boot.js",
        "shared/ext.css",
        "shared/tsconfig.base.json",
        "shared/tsconfig.root.json",
        "shared/types/**/*",
        "shared/vite-preset",
    ]


def test_vue_blocks_respect_comments_self_closing_and_style_lang():
    vue = (
        '<!-- <style src="../../../shared/old.css"></style> -->\n'
        '<style src="../../../shared/theme.css" />\n'
        '<style lang="scss">\n'
        "// @import '../../../shared/old.scss';\n"
        ".a { background: url(../../../shared/bg.png) }\n"
        "</style>\n"
        '<style src="../../../shared/live.css"></style>\n'
    )
    assert sorted(_text_specifiers(vue, ".vue", False)) == [
        "../../../shared/bg.png",
        "../../../shared/live.css",
        "../../../shared/theme.css",
    ]


def test_scss_line_comments_are_not_dependencies():
    scss = "// @import '../../../shared/old.scss';\n// url(../../../shared/old.png)\n@import '../../../shared/new.scss';\n"
    assert _style_specifiers(scss, "scss") == ["../../../shared/new.scss"]
    # 纯 CSS 没有 // 注释，照旧处理
    assert _style_specifiers("@import '../../../shared/a.css';", "css") == ["../../../shared/a.css"]


def test_in_project_helpers_and_tsconfig_inputs_are_followed(tmp_path, monkeypatch):
    project = tmp_path / "frontend" / "react-neko-chat"
    for d in ("src", "build", "types", "assets"):
        (project / d).mkdir(parents=True)
    # vite.config.ts -> ./build/preset（项目内，不带扩展名）-> 仓库里的共享文件
    (project / "vite.config.ts").write_text("import preset from './build/preset'\n", encoding="utf-8")
    (project / "build" / "preset.ts").write_text("import x from '../../../shared/preset-dep.js'\n", encoding="utf-8")
    # tsconfig 选中的项目内文件再用三斜线引用共享声明；include 里的普通 JSON 不能被当成 tsconfig
    (project / "tsconfig.json").write_text(
        '{ "files": ["./types/entry.d.ts"], "include": ["./assets/data.json", "src"] }', encoding="utf-8"
    )
    (project / "types" / "entry.d.ts").write_text(
        '/// <reference path="../../../shared/types.d.ts" />\n', encoding="utf-8"
    )
    (project / "assets" / "data.json").write_text("[1, 2]", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert sorted(_cross_project_targets("react-neko-chat")) == [
        "shared/preset-dep.js",
        "shared/types.d.ts",
    ]


def test_review_round_edge_cases(tmp_path, monkeypatch):
    # script 字符串里的自闭合 <style src /> 只是示例，不算依赖
    example = "<script>\nconst e = '<style src=\"../../../shared/example.css\" />'\n</script>\n"
    assert _text_specifiers(example, ".vue", False) == []
    # script 字符串里的 <!-- / --> 不能吞掉中间的 import
    vue = "<script setup>\nconst a = '<!--'\nimport x from '../../../shared/x.js'\nconst b = '-->'\n</script>\n"
    assert _text_specifiers(vue, ".vue", False) == ["../../../shared/x.js"]

    project = tmp_path / "frontend" / "react-neko-chat"
    (project / "build").mkdir(parents=True)
    (project / "scripts").mkdir()
    # './build/p.js' 指向 p.ts；tsconfig 没写 files / include 时按 tsc 默认扫整个项目
    (project / "vite.config.ts").write_text("import p from './build/p.js'\n", encoding="utf-8")
    (project / "build" / "p.ts").write_text("import x from '../../../shared/p-dep.js'\n", encoding="utf-8")
    (project / "scripts" / "a.ts").write_text("import y from '../../../shared/a-dep.js'\n", encoding="utf-8")
    (project / "tsconfig.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert sorted(_cross_project_targets("react-neko-chat")) == ["shared/a-dep.js", "shared/p-dep.js"]
    # 非法的 ** 写法不崩溃
    (project / "tsconfig.json").write_text('{ "include": ["src/**.ts"] }', encoding="utf-8")
    assert sorted(_cross_project_targets("react-neko-chat")) == ["shared/p-dep.js"]
