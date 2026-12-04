"""Runtime package imports must work without source-only build scripts."""
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from tests.process_isolation import child_process_env


ROOT = Path(__file__).resolve().parents[2]


def test_source_entry_points_share_the_shipped_implementation():
    from scripts import pack_yui_chibi, unpack_builtin_pngtuber
    from services.pngtuber import packages, publish
    assert unpack_builtin_pngtuber is packages
    assert pack_yui_chibi.publication_lock is publish.publication_lock
    assert pack_yui_chibi.publish_files is publish.publish_files
    assert pack_yui_chibi._validate_package is packages._validate_package


def test_source_entry_point_patches_reach_runtime_implementation(monkeypatch):
    from scripts import unpack_builtin_pngtuber
    from services.pngtuber import packages

    seen = []
    monkeypatch.setattr(unpack_builtin_pngtuber, "_install_entry", lambda *args: seen.append(args))
    packages._install_entry("model", "packs", "output")
    assert seen == [("model", "packs", "output")]


def test_resource_roots_still_point_to_checkout():
    from services.pngtuber import packages

    assert packages.PROJECT_ROOT == ROOT
    assert packages.PACKS_ROOT == ROOT / "frontend/pngtuber-packs"
    assert packages.OUTPUT_ROOT == ROOT / "static/pngtuber"
    assert packages.MANIFEST_PATH == ROOT / "frontend/pngtuber-packs/manifest.json"


def test_package_import_does_not_eagerly_load_services(tmp_path):
    code = """
import importlib.abc
import sys
sys.path.insert(0, sys.argv[1])
class RejectChildren(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith('services.pngtuber.'):
            raise AssertionError('package import eagerly loads ' + fullname)
sys.meta_path.insert(0, RejectChildren())
import services.pngtuber
"""
    subprocess.run(
        [sys.executable, "-I", "-c", code, str(ROOT)], cwd=tmp_path,
        env=child_process_env(tmp_path / "runtime"),
        check=True, capture_output=True, text=True,
    )


def test_download_service_import_does_not_require_author_scripts(tmp_path):
    code = """
import importlib.abc
import sys
sys.path.insert(0, sys.argv[1])
class RejectScripts(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'scripts' or fullname.startswith('scripts.'):
            raise ModuleNotFoundError('source-only scripts must not be imported')
sys.meta_path.insert(0, RejectScripts())
from services.pngtuber.downloads import PNGTuberDownloads
assert PNGTuberDownloads.__module__ == 'services.pngtuber.downloads'
"""
    subprocess.run(
        [sys.executable, "-I", "-c", code, str(ROOT)], cwd=tmp_path,
        env=child_process_env(tmp_path / "runtime"),
        check=True, capture_output=True, text=True,
    )


@pytest.mark.parametrize("module_entry", [False, True], ids=["direct", "module"])
def test_unpack_entry_point_uses_relocated_resource_roots(tmp_path, module_entry):
    # A copied checkout keeps all writes away from the real source assets.
    project = tmp_path / "project"
    services = project / "services"
    services.mkdir(parents=True)
    shutil.copy2(ROOT / "services/__init__.py", services / "__init__.py")
    shutil.copytree(ROOT / "services/pngtuber", services / "pngtuber", ignore=shutil.ignore_patterns("__pycache__"))
    scripts = project / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/unpack_builtin_pngtuber.py", scripts)
    packs = project / "frontend/pngtuber-packs"
    packs.mkdir(parents=True)
    image_path = tmp_path / "idle.png"
    Image.new("RGBA", (2, 2), "green").save(image_path)
    config = {"model_type": "pngtuber", "pngtuber": {
        "idle_image": "idle.png", "talking_image": "idle.png", "layered_metadata": "metadata.json",
    }}
    members = {
        "idle.png": image_path.read_bytes(),
        "model.json": json.dumps(config).encode(),
        "metadata.json": json.dumps({"layers": [{"image": "idle.png"}]}).encode(),
    }
    archive = packs / "tiny.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    entry = {"folder": "tiny", "archive": archive.name,
             "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
             "file_count": len(members), "unpacked_size": sum(map(len, members.values()))}
    (packs / "manifest.json").write_text(json.dumps({"version": 1, "models": [entry]}), encoding="utf-8")
    command = (["-m", "scripts.unpack_builtin_pngtuber"] if module_entry
               else [str(scripts / "unpack_builtin_pngtuber.py")])
    subprocess.run(
        [sys.executable, *command], cwd=project,
        env=child_process_env(tmp_path / "runtime"),
        check=True, capture_output=True, text=True,
    )
    target = project / "static/pngtuber/tiny"
    assert json.loads((target / "model.json").read_text(encoding="utf-8")) == config
    assert (target / ".builtin-pack-sha256").read_text(encoding="utf-8") == entry["archive_sha256"]
    with Image.open(target / "idle.png") as image:
        image.load()
        assert image.size == (2, 2)
    assert not list((project / "static").rglob("*.lock"))


@pytest.mark.parametrize("module_entry", [False, True], ids=["direct", "module"])
def test_authoring_entry_point_imports_relocated_services(tmp_path, module_entry):
    # The authoring command must not depend on compatibility entry scripts.
    project = tmp_path / "project"
    services = project / "services"
    services.mkdir(parents=True)
    shutil.copy2(ROOT / "services/__init__.py", services / "__init__.py")
    shutil.copytree(ROOT / "services/pngtuber", services / "pngtuber", ignore=shutil.ignore_patterns("__pycache__"))
    scripts = project / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/pack_yui_chibi.py", scripts)
    (scripts / "__init__.py").write_text('"""Isolated authoring entry point."""\n', encoding="utf-8")
    command = (["-m", "scripts.pack_yui_chibi"] if module_entry
               else [str(scripts / "pack_yui_chibi.py")])
    result = subprocess.run(
        [sys.executable, *command, "--help"], cwd=project if module_entry else tmp_path,
        env=child_process_env(tmp_path / "runtime"),
        check=True, capture_output=True, text=True,
    )
    assert "--source-dir" in result.stdout
    assert "--packs-dir" in result.stdout
