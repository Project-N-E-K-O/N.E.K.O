"""Every pre-composed HUD familiar sprite listed in its manifest must ship in the packaged app."""
import importlib.util
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPRITES = ROOT / "static/assets/familiars/hud"


def _checker():
    spec = importlib.util.spec_from_file_location("hud_sprites_dist_checker", ROOT / "scripts/check_nuitka_dist.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    return checker


def _copy_sprites(dist_root: Path) -> Path:
    target = dist_root / "static/assets/familiars/hud"
    shutil.copytree(SPRITES, target)
    return target


def test_every_sprite_in_the_manifest_is_in_the_repository():
    names = json.loads((SPRITES / "manifest.json").read_text(encoding="utf-8"))["sprites"]
    assert names
    assert _checker()._check_hud_familiar_sprites(ROOT) == []


def test_a_dist_missing_one_sprite_fails_even_though_others_are_there(tmp_path):
    checker = _checker()
    target = _copy_sprites(tmp_path)
    assert checker._check_hud_familiar_sprites(tmp_path) == []
    (target / "scout-waiting.webp").unlink()
    issues = checker._check_hud_familiar_sprites(tmp_path)
    assert len(issues) == 1 and "scout-waiting" in issues[0]


def test_the_manifest_itself_is_a_required_asset(tmp_path):
    checker = _checker()
    assert ("static/assets/familiars/hud", "manifest.json") in checker._REQUIRED_ASSETS
    assert checker._check_asset(tmp_path, "static/assets/familiars/hud", "manifest.json") is not None
