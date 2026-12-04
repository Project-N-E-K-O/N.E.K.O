"""Runtime installation locks cannot become distributed static assets."""
import importlib.util
from pathlib import Path
import pytest


@pytest.mark.parametrize("relative", ["static/pngtuber", "static"])
def test_dist_verifier_rejects_leftover_install_locks(tmp_path, monkeypatch, capsys, relative):
    path = Path(__file__).resolve().parents[2] / "scripts/check_nuitka_dist.py"
    spec = importlib.util.spec_from_file_location("pngtuber_dist_checker", path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    monkeypatch.setattr(checker, "_REQUIRED_ASSETS", [])
    monkeypatch.setattr(checker, "_check_plugin_tomls", lambda root: [])
    monkeypatch.setattr(checker, "_check_plugin_tool_python", lambda: [])
    assert checker.main([str(tmp_path)]) == 0
    lock_root = tmp_path / relative / ".neko-pngtuber-locks"
    lock_root.mkdir(parents=True)
    (lock_root / "old.lock").touch()
    assert checker.main([str(tmp_path)]) == 1
    assert "lock files must not be bundled" in capsys.readouterr().err


def test_builtin_install_lock_is_outside_the_entire_static_tree(tmp_path):
    from services.pngtuber.publish import publication_lock
    with publication_lock(tmp_path / "static/pngtuber/model", "install"):
        assert list((tmp_path / ".neko-pngtuber-locks").glob("*.lock"))
        assert not list((tmp_path / "static").rglob("*.lock"))


@pytest.mark.parametrize("name,blocked", [
    ("yui-chibi-" + "a" * 16, True),
    (".yui-chibi-" + "a" * 16 + ".backup", True),
    (".yui-chibi-" + "a" * 16 + "." + "b" * 32 + ".tmp", True),
    ("YUI-CHIBI-" + "A" * 16, True),
    ("yui-chibi-notes", False),
    ("yui-chibi-" + "a" * 15, False),
])
def test_review_dist_rejects_versioned_optional_artifacts(tmp_path, monkeypatch, capsys, name, blocked):
    path = Path(__file__).resolve().parents[2] / "scripts/check_nuitka_dist.py"
    spec = importlib.util.spec_from_file_location("versioned_pngtuber_dist_checker", path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    monkeypatch.setattr(checker, "_REQUIRED_ASSETS", [])
    monkeypatch.setattr(checker, "_check_plugin_tomls", lambda root: [])
    monkeypatch.setattr(checker, "_check_plugin_tool_python", lambda: [])
    target = tmp_path / "static/pngtuber" / name
    target.mkdir(parents=True)
    assert checker.main([str(tmp_path)]) == int(blocked)
    if blocked:
        assert "optional YUI Chibi assets must not be bundled" in capsys.readouterr().err
    assert target.is_dir()
