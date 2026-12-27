"""Every top-level directory the code keeps under ``app_docs_dir`` must be
either migrated or known to be regenerable; anything else would be left
behind in the old root by a storage-location migration (see #3336).

Discovery walks the AST rather than matching text, so it also sees names
built from constants, ``os.path.join`` calls and variables that hold the
runtime root (``base = cm.app_docs_dir`` ... ``base / "state"``).
"""

import ast
from pathlib import Path

import pytest

from scripts.source_words import may_name
from utils.storage_migration import (
    MIGRATED_RUNTIME_ENTRY_NAMES,
    REGENERABLE_RUNTIME_ENTRY_NAMES,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_SKIPPED_PARTS = {"tests", ".venv", "node_modules", ".git", ".claude", "dist", "build"}

# Directories that are deliberately neither migrated nor regenerable, with
# the reason. Keep this list short and explained.
DELIBERATELY_UNMIGRATED = {
    # Only explicitly listed children move. The companion scan below checks
    # those children, including the root passed into the hobby modules.
    "companion",
    # At the anchor root this holds the storage policy and the migration
    # checkpoint itself, so it can never move as a whole; what the code keeps
    # below it under the runtime root is checked one level down instead.
    "state",
    # Holds the task agents' working directories (virtual environments,
    # ``node_modules``) and the profile of the browser the browser tools
    # start: both contain links, and the copier stops a whole migration at a
    # link. Its plain files move one by one instead, which is checked below.
    "nekopower",
    # Where familiars write plugins (``utils.config_manager.get_plugin_dev_directory``).
    # Its sources may hold links, which stop a whole migration, and the
    # workbench records each project by absolute path, so a moved copy would
    # not be the registered project anyway.
    "plugin_dev",
}

# Files under state that belong to the anchor root and stay with it, with the
# reason. Only anchor-local state goes here, never user data.
ANCHOR_STATE_FILES = {
    # config_manager.local_state_dir (anchor_root / "state"); the legacy
    # merge reads it from a root that is the anchor there.
    "character_tombstones.json",
}


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """Override the repo-level autouse fixture: this check reads source only."""
    yield


def _mentions_runtime_root(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr == "app_docs_dir":
            return True
        if isinstance(child, ast.Name) and child.id == "app_docs_dir":
            return True
        if isinstance(child, ast.Constant) and child.value == "app_docs_dir":
            return True
    return False


# Calls that return the same path they are given, in another form.
_SAME_PATH_FUNCTIONS = {
    "Path",
    "PurePath",
    "PosixPath",
    "WindowsPath",
    "PurePosixPath",
    "PureWindowsPath",
    "str",
    "fspath",
    "abspath",
    "normpath",
    "realpath",
    "expanduser",
}
_SAME_PATH_METHODS = {"resolve", "absolute", "expanduser"}
# Given several arguments, these join them like os.path.join.
_PATH_CONSTRUCTORS = {"Path", "PurePath", "PosixPath", "WindowsPath", "PurePosixPath", "PureWindowsPath"}


def _call_name(node: ast.AST) -> str:
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _joined_call_args(node: ast.AST) -> list[ast.AST] | None:
    """``[base, part, ...]`` for a call that joins paths; ``None`` otherwise.

    ``os.path.join(base, ...)``, ``base.joinpath(...)`` and a path
    constructor given more than one argument (``Path(base, "state")``).
    """
    name = _call_name(node)
    if name == "joinpath" and isinstance(node.func, ast.Attribute):
        return [node.func.value, *node.args]
    if name == "join" and node.args:
        return list(node.args)
    if name in _PATH_CONSTRUCTORS and len(node.args) > 1:
        return list(node.args)
    return None


def _unwrap_same_path(node: ast.AST) -> ast.AST | None:
    """The path ``node`` merely wraps (``Path(x)``, ``x.resolve()``); else ``None``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if name in _SAME_PATH_FUNCTIONS and len(node.args) == 1:
        return node.args[0]
    if name in _SAME_PATH_METHODS and isinstance(func, ast.Attribute) and not node.args:
        return func.value
    return None


def _is_runtime_root(node: ast.AST, aliases: set[str]) -> bool:
    """Whether ``node`` evaluates to the runtime root itself (not a child or parent)."""
    if isinstance(node, ast.IfExp):
        # Only the selected value can alias the root. A reference in the
        # condition or inside a child path does not make that value the root.
        return _is_runtime_root(node.body, aliases) or _is_runtime_root(node.orelse, aliases)
    wrapped = _unwrap_same_path(node)
    if wrapped is not None:
        return _is_runtime_root(wrapped, aliases)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return False
    # A join is a path below the root, like a division: it merely mentions
    # app_docs_dir inside.
    if _joined_call_args(node) is not None:
        return False
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return False
    if isinstance(node, ast.Name) and node.id in aliases:
        return True
    return _mentions_runtime_root(node)


def _string_value(node: ast.AST, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    return None


def _first_segment(value: str) -> str:
    return value.replace("\\", "/").strip("/").split("/")[0]


def _scan_module(tree: ast.Module, *, companion_root: bool = False) -> set[str]:
    constants = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found: set[str] = set()
    scopes = [tree] + [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for scope in scopes:
        aliases = {
            target.id
            for node in ast.walk(scope)
            if isinstance(node, ast.Assign) and _is_runtime_root(node.value, set())
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(scope):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                if _is_runtime_root(node.left, aliases):
                    value = _string_value(node.right, constants)
                    if value:
                        found.add(_first_segment(value))
            elif isinstance(node, ast.Call):
                args = _joined_call_args(node)
                if args is None:
                    continue
                for index, arg in enumerate(args[:-1]):
                    if _is_runtime_root(arg, aliases):
                        value = _string_value(args[index + 1], constants)
                        if value:
                            found.add(_first_segment(value))
                        break
        if "companion" in found or companion_root:
            found.update(_companion_entries(scope, aliases, constants, companion_root))
    found.discard("")
    return found


def _division_chain(node: ast.AST) -> list[ast.AST]:
    """``a / b / c`` as ``[a, b, c]``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return [*_division_chain(node.left), node.right]
    return [node]


def _parts_after_runtime_root(node: ast.AST, aliases: set[str]) -> list[ast.AST] | None:
    """The path parts after the runtime root in ``node``; ``None`` if not rooted.

    Divisions, ``os.path.join`` and ``joinpath`` may be mixed and chained
    (``root.joinpath("state").joinpath(name)``); each step adds its parts.
    """
    # Taken apart first: a whole join call merely mentions app_docs_dir
    # somewhere inside, which would otherwise pass for the root itself.
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _parts_after_runtime_root(node.left, aliases)
        return None if left is None else [*left, node.right]
    if isinstance(node, ast.Call):
        joined = _joined_call_args(node)
        if joined is not None:
            base = _parts_after_runtime_root(joined[0], aliases)
            return None if base is None else [*base, *joined[1:]]
        wrapped = _unwrap_same_path(node)
        if wrapped is not None:
            return _parts_after_runtime_root(wrapped, aliases)
    if _is_runtime_root(node, aliases):
        return []
    return None


def _companion_entries(scope, aliases, constants, companion_root):
    """See both direct child paths and paths through a local companion alias."""
    def segments(node, roots):
        parts = _parts_after_runtime_root(node, roots)
        if parts is None:
            return None
        names = []
        for part in parts:
            value = _string_value(part, constants)
            if value is None:
                break
            names.extend(name for name in value.replace("\\", "/").split("/") if name)
        return names

    bases = {"root"} if companion_root else set()
    for node in ast.walk(scope):
        if isinstance(node, ast.Assign) and segments(node.value, aliases) == ["companion"]:
            bases.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for node in ast.walk(scope):
        if not isinstance(node, (ast.BinOp, ast.Call)):
            continue
        names = segments(node, aliases)
        if names is None and bases:
            names = ["companion", *(segments(node, bases) or [])]
        if names and len(names) >= 2 and names[0] == "companion":
            yield f"companion/{names[1]}"


def _scan_state_children(tree: ast.Module) -> set[str]:
    """Directories the code builds as ``<runtime root> / "state" / <name>``."""
    constants = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found: set[str] = set()
    scopes = [tree] + [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for scope in scopes:
        aliases = {
            target.id
            for node in ast.walk(scope)
            if isinstance(node, ast.Assign) and _is_runtime_root(node.value, set())
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(scope):
            # The parts after the runtime root, however the path is built:
            # root / "state" / name, os.path.join(root, "state", name),
            # root.joinpath("state", name), or "state/name" in one string.
            parts = _parts_after_runtime_root(node, aliases) or []
            segments: list[str] = []
            for part in parts:
                value = _string_value(part, constants)
                if value is None:
                    break
                segments.extend(segment for segment in value.replace("\\", "/").split("/") if segment)
            if len(segments) >= 2 and segments[0] == "state":
                found.add(segments[1])
    return found


# install_life hands these modules the companion directory as "root".
_COMPANION_ROOT_MODULES = {"main_logic/hobby_ledger.py", "main_logic/hobby_preview.py"}


def _sources_naming_the_runtime_root():
    """``(path relative to the repository, tree)`` of every file the scans can find something in.

    Both scans start from ``app_docs_dir`` (``_mentions_runtime_root``), so a file
    without that word has nothing to find. Walking the trees of all the others
    took over two minutes on a CI runner.
    """
    for path in REPO_ROOT.rglob("*.py"):
        relative = path.relative_to(REPO_ROOT)
        if _SKIPPED_PARTS.intersection(relative.parts):
            continue
        try:
            source = path.read_text(encoding="utf-8")
            if not may_name(source, "app_docs_dir") and relative.as_posix() not in _COMPANION_ROOT_MODULES:
                continue
            tree = ast.parse(source)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        yield relative, tree


def _state_children_in_source() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for relative, tree in _sources_naming_the_runtime_root():
        for name in _scan_state_children(tree):
            found.setdefault(name, []).append(relative.as_posix())
    return found


def _top_level_dirs_in_source() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for relative, tree in _sources_naming_the_runtime_root():
        companion_root = relative.as_posix() in _COMPANION_ROOT_MODULES
        for name in _scan_module(tree, companion_root=companion_root):
            found.setdefault(name, []).append(relative.as_posix())
    return found


@pytest.mark.unit
def test_every_runtime_top_level_dir_is_migrated_or_regenerable():
    found = _top_level_dirs_in_source()
    # Recovery alone must not opt a build into publishing the ledger. Only a
    # build that actually creates this nested entry may start migrating it.
    assert ("companion/hobbies" in MIGRATED_RUNTIME_ENTRY_NAMES) == ("companion/hobbies" in found)
    # The scan must see directories built every way the code builds them, or
    # it proves nothing: a literal (config), a module constant through
    # os.path.join (embedding_models), and a variable holding the root (state).
    assert {"config", "pngtuber", "logs", "embedding_models", "state", "theater"} <= set(found)
    assert "companion" not in MIGRATED_RUNTIME_ENTRY_NAMES
    assert "companion/hobbies" in MIGRATED_RUNTIME_ENTRY_NAMES
    assert {"main_logic/hobby_ledger.py", "main_logic/hobby_preview.py"} <= set(found["companion/hobbies"])

    known = (
        set(MIGRATED_RUNTIME_ENTRY_NAMES)
        | set(REGENERABLE_RUNTIME_ENTRY_NAMES)
        | DELIBERATELY_UNMIGRATED
    )
    unlisted = {name: sorted(set(files)) for name, files in found.items() if name not in known}

    assert unlisted == {}, (
        "These directories live under app_docs_dir but are neither migrated nor "
        "regenerable. Add each to MIGRATED_RUNTIME_ENTRY_NAMES (user data) or "
        "REGENERABLE_RUNTIME_ENTRY_NAMES (recreated by the app) in "
        "utils/storage/migration.py."
    )


@pytest.mark.unit
def test_companion_scan_includes_unlisted_siblings():
    tree = ast.parse(
        "base = cm.app_docs_dir\n"
        "desk = base / 'companion'\n"
        "a = desk / 'hobbies' / 'file.sqlite3'\n"
        "b = desk.joinpath('other')\n"
        "c = os.path.join(base, 'companion', 'another')\n"
        "d = base / 'companion/nested'\n"
    )
    assert _scan_module(tree) == {
        "companion", "companion/hobbies", "companion/other", "companion/another", "companion/nested",
    }


@pytest.mark.unit
def test_migrated_and_regenerable_lists_do_not_overlap():
    assert not set(MIGRATED_RUNTIME_ENTRY_NAMES) & set(REGENERABLE_RUNTIME_ENTRY_NAMES)
    assert not DELIBERATELY_UNMIGRATED & (
        set(MIGRATED_RUNTIME_ENTRY_NAMES) | set(REGENERABLE_RUNTIME_ENTRY_NAMES)
    )


@pytest.mark.unit
def test_every_runtime_dir_under_state_is_migrated():
    """state stays where it is, but data the code keeps below it under the
    runtime root (mini-game scores) must move with a migration."""
    found = _state_children_in_source()
    assert "game_scores" in found, "the scan must see state/game_scores, or it proves nothing"

    migrated_under_state = {
        name.split("/", 1)[1] for name in MIGRATED_RUNTIME_ENTRY_NAMES if name.startswith("state/")
    }
    unlisted = {
        name: sorted(set(files))
        for name, files in found.items()
        if name not in migrated_under_state | ANCHOR_STATE_FILES
    }

    assert unlisted == {}, (
        "These directories live under app_docs_dir/state but are not migrated. "
        "Add each as \"state/<name>\" to MIGRATED_RUNTIME_ENTRY_NAMES in "
        "utils/storage/migration.py."
    )


@pytest.mark.unit
def test_state_child_scan_sees_every_way_a_path_is_built():
    lines = [
        "import os",
        "def f(cm):",
        "    base = cm.app_docs_dir",
        "    a = base / 'state' / 'by_division'",
        "    b = os.path.join(base, 'state', 'by_join')",
        "    c = base.joinpath('state', 'by_joinpath')",
        "    d = base / 'state/in_one_string'",
        "    e = base.joinpath('state').joinpath('by_chained_joinpath')",
        "    f = base.joinpath('state') / 'by_mixed'",
        "    g = cm.app_docs_dir.joinpath('state', 'on_the_attribute')",
        "    h = os.path.join(cm.app_docs_dir, 'state', 'joined_on_the_attribute')",
    ]
    tree = ast.parse(chr(10).join(lines))

    assert _scan_state_children(tree) == {
        "by_division",
        "by_join",
        "by_joinpath",
        "in_one_string",
        "by_chained_joinpath",
        "by_mixed",
        "on_the_attribute",
        "joined_on_the_attribute",
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression",
    [
        "cm.app_docs_dir / 'state' / 'new_child'",
        "cm.app_docs_dir.joinpath('state', 'new_child')",
        "os.path.join(cm.app_docs_dir, 'state', 'new_child')",
        "cm.app_docs_dir.joinpath('state').joinpath('new_child')",
        "Path(cm.app_docs_dir / 'state') / 'new_child'",
        "Path(os.path.join(cm.app_docs_dir, 'state')) / 'new_child'",
        "Path(cm.app_docs_dir) / 'state' / 'new_child'",
        "Path(cm.app_docs_dir).resolve() / 'state' / 'new_child'",
        "(cm.app_docs_dir / 'state').resolve() / 'new_child'",
        "Path(cm.app_docs_dir / 'state').resolve() / 'new_child'",
        "Path(cm.app_docs_dir, 'state', 'new_child')",
        "Path(cm.app_docs_dir, 'state') / 'new_child'",
        "PurePosixPath(os.fspath(cm.app_docs_dir), 'state') / 'new_child'",
    ],
)
def test_a_path_joined_straight_from_app_docs_dir_is_scanned_below_the_root(expression):
    """No alias in between: the join itself must not pass for the root, or the
    child is lost here and turns up as a top-level directory instead."""
    tree = ast.parse(chr(10).join(["import os", "def f(cm):", f"    target = {expression}"]))

    assert _scan_state_children(tree) == {"new_child"}
    assert _scan_module(tree) == {"state"}


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression",
    [
        # Same-named calls on something that is not the runtime root.
        "other.resolve() / 'state' / 'new_child'",
        "Path(other, 'state', 'new_child')",
        "str(other) + 'state'",
    ],
)
def test_a_wrapped_path_that_is_not_the_runtime_root_is_not_scanned(expression):
    tree = ast.parse(chr(10).join(["import os", "def f(cm, other):", f"    target = {expression}"]))

    assert _scan_state_children(tree) == set()
    assert _scan_module(tree) == set()


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression,expected",
    [
        ("other if ready else Path(cm.app_docs_dir) / 'chat_sync'", {"chat_sync"}),
        ("Path(cm.app_docs_dir) / 'chat_sync' if ready else other", {"chat_sync"}),
        ("other if cm.app_docs_dir.exists() else fallback", set()),
    ],
)
def test_conditional_subdirectory_is_not_a_runtime_root_alias(expression, expected):
    tree = ast.parse(chr(10).join([
        "def f(cm):",
        f"    directory = {expression}",
        "    target = directory / 'state.sqlite3'",
    ]))

    assert _scan_module(tree) == expected
    assert _scan_state_children(tree) == set()


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression",
    ["cm.app_docs_dir if ready else other", "other if ready else cm.app_docs_dir"],
)
def test_conditional_runtime_root_alias_is_still_scanned(expression):
    tree = ast.parse(chr(10).join([
        "def f(cm):",
        f"    directory = {expression}",
        "    target = directory / 'new_top_level'",
        "    child = directory / 'state' / 'new_child'",
    ]))

    assert _scan_module(tree) == {"new_top_level", "state"}
    assert _scan_state_children(tree) == {"new_child"}


@pytest.mark.unit
def test_companion_root_is_only_assumed_in_the_hobby_modules(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "REPO_ROOT", tmp_path)
    modules = tmp_path / "main_logic"
    modules.mkdir()
    source = "def ledger(root):\n    return Path(root) / 'hobbies' / 'a.sqlite3'\n"
    for name in ("hobby_ledger.py", "hobby_preview.py", "other.py"):
        (modules / name).write_text(source, encoding="utf-8")

    found = _top_level_dirs_in_source()
    assert set(found["companion/hobbies"]) == {"main_logic/hobby_ledger.py", "main_logic/hobby_preview.py"}


@pytest.mark.unit
def test_recovery_reads_only_the_hobby_checkpoint_without_granting_cleanup(tmp_path):
    from utils.storage import migration

    hobby = "companion/hobbies"
    sibling = "companion/other"
    proof = {name: {} for name in ("config", hobby, sibling, "companion")}
    assert set(migration.copy_evidence_entries(proof, recovery=True)) == {"config", hobby}

    # A reader can restore the entry before a later writer starts moving it.
    migrated = set(migration.migrated_runtime_entry_names(tmp_path))
    assert not {"companion", sibling} & migrated
    assert set(migration.copy_evidence_entries(proof)) == migrated & set(proof)
    if hobby not in migrated:
        assert hobby not in migration._V1_CATCH_UP_ENTRIES
        private = migration.private_cleanup_name(hobby, "a" * 12)
        assert migration.private_cleanup_entry_name(private) is None

    (tmp_path / sibling).mkdir(parents=True)
    (tmp_path / sibling / "keep").write_bytes(b"other")
    (tmp_path / hobby).mkdir()
    assert not migration._has_recovery_only_content(tmp_path)
    (tmp_path / hobby / "work.sqlite3").write_bytes(b"draft")
    assert migration._has_recovery_only_content(tmp_path) == (hobby not in migrated)


@pytest.mark.unit
def test_the_plain_files_of_nekopower_move_one_by_one():
    """nekopower does not move as a directory (the links below it would stop a
    whole migration), so every file the host and the browser tools keep
    directly in it has to be named among the migrated entries."""
    from nekopower.builtin.browser.settings import BrowserSettingsStore
    from nekopower.host.paths import HostPaths

    root = Path("data-root") / "nekopower"
    paths = HostPaths(root)
    kept = {
        getattr(paths, name)().name
        for name in dir(paths)
        if name.endswith(("_db", "_json")) and callable(getattr(paths, name))
    }
    kept.add(BrowserSettingsStore(root).path().name)
    # The scan must see the files there are, or it proves nothing.
    assert {"ledger.db", "permissions.json", "model_capabilities.json", "browser.json"} <= kept

    migrated = {name.removeprefix("nekopower/") for name in MIGRATED_RUNTIME_ENTRY_NAMES if name.startswith("nekopower/")}
    assert kept <= migrated, (
        "A file kept directly in <data root>/nekopower is not migrated. Add it to "
        "MIGRATED_RUNTIME_ENTRY_NAMES in utils/storage/migration.py as nekopower/<name>."
    )
    # What was committed to the ledger and not yet written into its file is in the write-ahead log.
    assert "ledger.db-wal" in migrated
    # What is kept to look for words in is made anew: it does not move, and does not keep an old root alive.
    assert f"nekopower/{paths.journal_search().name}" in REGENERABLE_RUNTIME_ENTRY_NAMES
    # Neither the directory as a whole nor the two directories with links in them.
    assert "nekopower" not in MIGRATED_RUNTIME_ENTRY_NAMES
    assert not {"task_agents", "browser_profile"} & migrated
    # What task agents keep for later commissions is plain text in a directory
    # of its own, apart from their session directories, and moves as a whole.
    space = paths.space().root
    assert space.parent == root and space.name in migrated
    assert root / "task_agents" not in (space, *space.parents)
    assert space not in paths.session_dir("c1", "a project").parents
