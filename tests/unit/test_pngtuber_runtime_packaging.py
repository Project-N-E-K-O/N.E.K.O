"""Runtime package imports must work without source-only build scripts."""
import subprocess
import sys
from pathlib import Path


def test_source_entry_points_share_the_shipped_implementation():
    from scripts import pngtuber_publish, unpack_builtin_pngtuber
    from services import pngtuber_packages, pngtuber_publish as runtime_publish
    assert pngtuber_publish is runtime_publish
    assert unpack_builtin_pngtuber is pngtuber_packages


def test_download_service_import_does_not_require_author_scripts(tmp_path):
    root = Path(__file__).resolve().parents[2]
    code = """
import importlib.abc
import sys
sys.path.insert(0, sys.argv[1])
class RejectScripts(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'scripts' or fullname.startswith('scripts.'):
            raise ModuleNotFoundError('source-only scripts must not be imported')
sys.meta_path.insert(0, RejectScripts())
from services.pngtuber_downloads import PNGTuberDownloads
assert PNGTuberDownloads.__module__ == 'services.pngtuber_downloads'
"""
    subprocess.run([sys.executable, "-I", "-c", code, str(root)], cwd=tmp_path, check=True, capture_output=True, text=True)
