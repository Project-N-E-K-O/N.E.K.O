"""Static guards for cold storage (memory/cold_store.py).

Cold rows (dedup losers, retracted facts, archived group subjects, archived
reflections and persona entries) are kept on this disk only: nothing recalls,
searches or organizes them, nothing syncs their text, and the Steam cloud save
leaves them out. These checks keep new code from reaching them by accident:

1. only the files listed below name the cold directories or call the
   full-row readers (``read_full`` / ``restore``);
2. the cloud-save manifest never lists a cold directory.

The marker filters in the recall, retrieval and forge readers stay as a
second line of defence; tests/unit/test_cold_store_canary.py checks their
output.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from scripts.source_words import may_name

ROOT = Path(__file__).resolve().parents[2]

# Names of the cold directories and of the helpers that resolve them.
_DIRECTORY_NAMES = re.compile(
    r"(?<![A-Za-z0-9_])(?:fact_cold|reflection_archive|persona_archive|FACT_COLD_DIRNAME|COLD_DIRNAMES"
    r"|REFLECTION_ARCHIVE_DIRNAME|PERSONA_ARCHIVE_DIRNAME|_reflections_archive_dir|_persona_archive_dir)"
    r"(?![A-Za-z0-9_])"
)
# The calls that hand out full cold rows, text included.
_FULL_READ_NAMES = frozenset(("read_full", "aread_full", "restore", "arestore"))
_COLD_MODULE = "memory.cold_store"


def _reads_full_cold_rows(text: str) -> bool:
    """Whether the source reaches a full-row reader, however cold_store was imported.

    Catches ``cold_store.read_full(...)``, a module alias
    (``from memory import cold_store as cs``; ``import memory.cold_store as cs``),
    the dotted path, and importing the functions themselves
    (``from memory.cold_store import read_full``).
    """
    if not may_name(text, "cold_store"):
        return False  # every way above spells the module's name; skip the parse
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    aliases = {"cold_store"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == _COLD_MODULE and any(item.name in _FULL_READ_NAMES or item.name == "*" for item in node.names):
                return True
            if module == "memory":
                aliases |= {item.asname or item.name for item in node.names if item.name == "cold_store"}
        elif isinstance(node, ast.Import):
            aliases |= {item.asname for item in node.names if item.name == _COLD_MODULE and item.asname}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _FULL_READ_NAMES:
            base = node.value
            if isinstance(base, ast.Name) and base.id in aliases:
                return True
            if ast.unparse(base) == _COLD_MODULE:
                return True
    return False

# Who may name a cold directory, and why.
DIRECTORY_ALLOWED = {
    "memory/cold_store.py": "the only reader of cold text",
    "memory/archive_shards.py": "the shard layout every cold kind shares",
    "memory/facts/forget_archive.py": "fact demotion writers and the cold restore entry (through cold_store)",
    "memory/reflection/persistence.py": "writes reflection archive shards; erasure reads their ids",
    "memory/reflection/evidence_flow.py": "event-sourced reflection archiving and the flat-file migration",
    "memory/persona/persistence.py": "resolves the persona archive directory",
    "memory/persona/facts.py": "event-sourced persona archiving",
    "memory/evidence_handlers.py": "event replay of archive writes and journal compaction",
    "memory/subject_archive.py": "group subject restore",
    "utils/cloudsave_runtime/staging.py": "check legacy reflection retirement on export and retire obsolete receipts on import",
}
# Who may read full cold rows.
FULL_READ_ALLOWED = {
    "memory/cold_store.py": "defines them",
    "memory/facts/forget_archive.py": "privacy erasure and the restore entry",
}


def _python_sources():
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        top = relative.split("/", 1)[0]
        if top in {"tests", ".venv", "venv", "node_modules", "build", "dist"} or top.startswith("."):
            continue
        yield relative, path.read_text(encoding="utf-8", errors="replace")


def test_only_listed_files_name_cold_directories():
    found = {relative for relative, text in _python_sources() if _DIRECTORY_NAMES.search(text)}
    assert found - set(DIRECTORY_ALLOWED) == set(), (
        "a new file names a cold directory; cold rows are read through memory/cold_store.py "
        "(stubs via cold_store.status). If it really must, add it to DIRECTORY_ALLOWED with the reason."
    )


def test_cloudsave_staging_names_only_the_legacy_receipt_in_cold_storage():
    text = (ROOT / "utils/cloudsave_runtime/staging.py").read_text(encoding="utf-8")
    # This is the sole permitted reference, even if a different cold path is
    # accessed without going through the full-row helpers.
    paths = [node for node in ast.walk(ast.parse(text)) if isinstance(node, ast.BinOp)
             and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Name)
             and node.right.id == "MIGRATION_SENTINEL_FILENAME"
             and isinstance(node.left, ast.BinOp) and isinstance(node.left.right, ast.Constant)
             and node.left.right.value == "reflection_archive"]
    assert len(paths) == 1
    assert len(list(_DIRECTORY_NAMES.finditer(text))) == 1


def test_only_listed_files_read_full_cold_rows():
    found = {relative for relative, text in _python_sources() if _reads_full_cold_rows(text)}
    assert found - set(FULL_READ_ALLOWED) == set(), (
        "full cold rows are for restore, export to a file and privacy erasure only"
    )


def test_the_guards_see_what_they_guard():
    """The patterns still match the real code, so the two checks above cannot pass vacuously."""
    sources = dict(_python_sources())
    assert _DIRECTORY_NAMES.search(sources["memory/cold_store.py"])
    assert _reads_full_cold_rows(sources["memory/facts/forget_archive.py"])
    assert not _DIRECTORY_NAMES.search("make_reflection_archive_handler(engine)")
    assert _DIRECTORY_NAMES.search("os.path.join(base, 'fact_cold')")


def test_the_full_read_guard_sees_every_way_of_importing_it():
    for source in (
        "from memory import cold_store\nrows = cold_store.read_full(path)",
        "rows = await cold_store.aread_full(path)",
        "from memory.cold_store import read_full\nrows = read_full(path)",
        "from memory.cold_store import arestore as bring_back",
        "from memory.cold_store import *",
        "from memory import cold_store as cs\nrows = cs.read_full(path)",
        "import memory.cold_store as cs\ncs.restore(path, select, activate=add)",
        "import memory.cold_store\nmemory.cold_store.read_full(path)",
    ):
        assert _reads_full_cold_rows(source), source
    for source in (
        "from memory import cold_store\nrows = cold_store.status(path)",
        "from memory.cold_store import status, append",
        "engine.restore(name)",
    ):
        assert not _reads_full_cold_rows(source), source


def test_cloud_save_manifest_leaves_cold_storage_out():
    from memory import cold_store
    from utils.cloudsave_runtime import MANAGED_MEMORY_FILENAMES

    for name in MANAGED_MEMORY_FILENAMES:
        top = str(name).replace("\\", "/").split("/", 1)[0]
        assert top not in cold_store.COLD_DIRNAMES.values(), name
        assert not top.startswith(cold_store.FACT_COLD_DIRNAME), name


@pytest.mark.parametrize("export", ["full", "single_character"])
def test_a_real_cloud_save_export_leaves_cold_storage_behind(tmp_path, export):
    """The manifest check above, end to end: export a character holding cold shards."""
    import json as _json

    from memory import cold_store
    from memory.archive_shards import append_to_shard_sync
    from tests.unit.test_cloudsave_runtime import _make_config_manager, _write_runtime_state
    from utils.cloudsave_runtime import export_cloudsave_character_unit, export_local_cloudsave_snapshot

    cm = _make_config_manager(tmp_path)
    _write_runtime_state(cm)
    character_dir = Path(cm.memory_dir) / "小满"
    cold_store.append(str(character_dir), [{"id": "c1", "text": "ZQXCOLDFACTTEXT", "entity": "master",
                                            "arbitration_archived_at": "2026-07-01T00:00:00"}])
    append_to_shard_sync(cold_store.cold_dir(str(character_dir), "reflection"),
                         [{"id": "r1", "text": "ZQXCOLDREFLTEXT", "entity": "master", "status": "denied"}])
    append_to_shard_sync(cold_store.cold_dir(str(character_dir), "persona"),
                         [{"id": "p1", "text": "ZQXCOLDPERSONATEXT", "entity_key": "master"}])

    if export == "full":
        export_local_cloudsave_snapshot(cm)
    else:
        export_cloudsave_character_unit(cm, "小满")

    exported = [path for path in Path(cm.cloudsave_dir).rglob("*") if path.is_file()]
    # Ordinary memory goes out...
    assert any(path.name == "facts.json" and "小满" in path.parts for path in exported)
    # ...cold storage stays on this disk, by name and by content.
    for path in exported:
        assert not set(path.parts) & set(cold_store.COLD_DIRNAMES.values()), path
        if path.suffix == ".json":
            text = path.read_text(encoding="utf-8", errors="replace")
            for token in ("ZQXCOLDFACTTEXT", "ZQXCOLDREFLTEXT", "ZQXCOLDPERSONATEXT"):
                assert token not in text, path
    manifest = _json.loads(Path(cm.cloudsave_manifest_path).read_text(encoding="utf-8"))
    assert not any(name in _json.dumps(manifest, ensure_ascii=False) for name in cold_store.COLD_DIRNAMES.values())
