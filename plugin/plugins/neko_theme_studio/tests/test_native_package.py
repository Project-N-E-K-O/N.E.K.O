"""Backend/native-package integration; host modules are allowed in tests only."""

from __future__ import annotations

import ast
import asyncio
import base64
import hashlib
import importlib
import importlib.util
import io
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path

import pytest
from PIL import Image

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = (
    Path(os.environ.get("NEKO_PLUGIN_TEST_REPO_ROOT", ""))
    if os.environ.get("NEKO_PLUGIN_TEST_REPO_ROOT")
    else next(
        (
            candidate
            for candidate in (Path.cwd(), *PLUGIN_ROOT.parents)
            if (candidate / "services" / "theme_packages.py").exists()
        ),
        PLUGIN_ROOT.parents[2],
    )
)

if not (REPO_ROOT / "services" / "theme_packages.py").exists():
    pytest.skip(
        "host parser integration requires NEKO_PLUGIN_TEST_REPO_ROOT",
        allow_module_level=True,
    )


def _install_sdk_stub() -> None:
    package = types.ModuleType("plugin")
    package.__path__ = [str(REPO_ROOT / "plugin")]
    sdk = types.ModuleType("plugin.sdk")
    sdk.__path__ = [str(REPO_ROOT / "plugin" / "sdk")]
    module = types.ModuleType("plugin.sdk.plugin")
    module.__dict__.update(importlib.import_module("sdk_stub").__dict__)
    sys.modules.update({"plugin": package, "plugin.sdk": sdk, "plugin.sdk.plugin": module})


_install_sdk_stub()
spec = importlib.util.spec_from_file_location(
    "neko_theme_studio",
    PLUGIN_ROOT / "__init__.py",
    submodule_search_locations=[str(PLUGIN_ROOT)],
)
assert spec is not None and spec.loader is not None
backend = importlib.util.module_from_spec(spec)
sys.modules["neko_theme_studio"] = backend
spec.loader.exec_module(backend)
native = importlib.import_module("neko_theme_studio.native_package")
sys.path.insert(0, str(REPO_ROOT))
host_parser = importlib.import_module("services.theme_packages")


def _sample_value(token: str) -> str:
    if token == "--nts-chat-bg-image":
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), (20, 80, 160)).save(buffer, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    if token in host_parser._CHOICES:
        return sorted(host_parser._CHOICES[token])[0]
    if token in host_parser._LIMITS:
        unit, _ = host_parser._LIMITS[token]
        return f"1{unit}" if unit else "0.5"
    if token in host_parser._GRADIENTS:
        return "linear-gradient(90deg,#000000 0%,#ffffff 100%)"
    if token in host_parser._GLASS_FILTERS:
        return "blur(10px) saturate(120%)"
    if token in {host_parser._BLUR_KEY, host_parser._PANEL_BLUR}:
        return "blur(10px)"
    if token == host_parser._PULSE_SPEED:
        return "4s"
    if token == "--nts-font-family":
        return "Inter, sans-serif"
    if token == "--nts-font-size":
        return "16px"
    if token == "--nts-line-height":
        return "1.4"
    if token == host_parser._SHADOW_KEY:
        return "0 2px 8px rgba(0,0,0,0.4)"
    return "#abcdef"


class NativePackageContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.ctx = types.SimpleNamespace(
            plugin_dir=str(PLUGIN_ROOT),
            data_path=str(root / "data"),
            cache_path=str(root / "cache"),
            service=types.SimpleNamespace(url="http://127.0.0.1:3155"),
        )
        self.plugin = backend.NekoThemeStudioPlugin(self.ctx)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _call(self, awaitable):
        return asyncio.run(awaitable)

    def _image(self, image_format: str) -> tuple[str, str]:
        buffer = io.BytesIO()
        Image.new("RGB", (2, 2), (20, 80, 160)).save(buffer, format=image_format)
        payload = buffer.getvalue()
        mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}[image_format]
        return f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}", payload

    def test_built_package_parses_with_authoritative_host_parser(self) -> None:
        image_url, _ = self._image("JPEG")
        palette = backend.default_palette()
        palette["vars"]["--nts-chat-bg-image"] = image_url
        palette["vars"].update(
            {
                "--nts-chat-bg": "#ffffff",
                "--nts-ai-bubble-text": "#202020",
                "--nts-glass-filter": "blur(12px) saturate(120%)",
                "--nts-panel-glass-blur": "blur(10px)",
            }
        )
        palette["dark_vars"] = dict(palette["vars"])
        palette["light"] = palette["vars"]
        applied = self._call(
            self.plugin.apply_theme(vars=palette["vars"], dark_vars=palette["dark_vars"], name="Contract")
        )
        self.assertTrue(applied.is_ok(), getattr(applied, "error", applied))
        built = self._call(
            self.plugin.build_theme_package(
                id="contract-theme",
                name="Contract",
                author="Tests",
                version="1.0.0",
                description="Backend/parser contract",
            )
        )
        self.assertTrue(built.is_ok(), getattr(built, "error", built))
        result = built.value
        self.assertEqual(result["filename"], "contract-theme.neko-theme")
        self.assertTrue(result["requires_native_import"])
        payload = base64.b64decode(result["package_b64"], validate=True)
        self.assertEqual(len(payload), result["size"])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), result["sha256"])
        parsed = host_parser.parse_package(payload)
        self.assertEqual(parsed.info["format_version"], 2)
        self.assertEqual(len(parsed.images), 1)
        self.assertIn("--nts-chat-bg-image", parsed.light)
        self.assertIn("--nts-chat-bg-image", parsed.dark)
        self.assertIn("--nts-glass-filter", parsed.light)
        self.assertIn("--nts-panel-glass-blur", parsed.light)
        self.assertEqual(next(iter(parsed.images.values()))[1], "image/jpeg")
        self.assertTrue(parsed.stylesheet(effects_enabled=False))
        self.assertTrue(parsed.stylesheet(effects_enabled=True))

    def test_native_package_import_round_trip(self) -> None:
        image_url, _ = self._image("PNG")
        applied = self._call(
            self.plugin.apply_theme(
                vars={
                    "--nts-chat-bg": "#ffffff",
                    "--nts-ai-bubble-text": "#202020",
                    "--nts-chat-bg-image": image_url,
                },
                dark_vars={"--nts-chat-bg": "#181818", "--nts-ai-bubble-text": "#f0f0f0"},
            )
        )
        self.assertTrue(applied.is_ok(), getattr(applied, "error", applied))
        built = self._call(
            self.plugin.build_theme_package(
                id="round-trip",
                name="Round Trip",
                author="Tests",
                version="1.0.0",
            )
        )
        self.assertTrue(built.is_ok(), getattr(built, "error", built))
        imported = self._call(self.plugin.import_theme(payload=built.value["package_b64"]))
        self.assertTrue(imported.is_ok(), getattr(imported, "error", imported))
        self.assertTrue(self.plugin.theme_path.exists())
        self.assertFalse((PLUGIN_ROOT / "static" / "theme.json").exists())
        self.assertTrue((self.plugin.data_dir / "backgrounds").is_dir())
        self.assertEqual(self.plugin._backgrounds_dir().parent, self.plugin.data_dir)
        self.assertEqual(self.plugin._library_dir().parent, self.plugin.data_dir)
        self.assertTrue(any(self.plugin._backgrounds_dir().glob("*.png")))

    def test_apply_saved_theme_public_entry_applies_builtin(self) -> None:
        result = self._call(self.plugin.apply_saved_theme(theme_id="amber-dusk-material"))
        self.assertTrue(result.is_ok(), getattr(result, "error", result))
        self.assertTrue(result.value["applied"])
        self.assertGreater(result.value["light"], 0)
        state = self._call(self.plugin.get_theme())
        self.assertTrue(state.is_ok(), getattr(state, "error", state))
        self.assertGreater(len(state.value["vars"]), 0)

    def test_apply_theme_installs_and_activates_through_sdk(self) -> None:
        calls = []

        class _ThemePackages:
            async def install_and_activate(self, package_bytes, effects_enabled, *, sha256):
                calls.append((package_bytes, effects_enabled, sha256))
                return {"ok": True}

        self.ctx.theme_packages = _ThemePackages()
        result = self._call(self.plugin.apply_theme(vars={"--nts-chat-bg": "#ffffff"}))

        self.assertTrue(result.is_ok(), getattr(result, "error", result))
        self.assertTrue(result.value["activated"])
        self.assertEqual(result.value["theme_package"]["sha256"], calls[0][2])
        self.assertEqual(hashlib.sha256(calls[0][0]).hexdigest(), calls[0][2])
        self.assertIs(calls[0][1], True)
        status = self._call(self.plugin.get_native_status())
        self.assertTrue(status.value["capabilities"]["can_install"])
        self.assertTrue(status.value["capabilities"]["can_activate"])

    def test_data_url_extensions_follow_image_content(self) -> None:
        expected = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
        for image_format, suffix in expected.items():
            with self.subTest(image_format=image_format):
                url, _ = self._image(image_format)
                payload = native.encode_package(
                    {
                        "schema": 1,
                        "vars": {"--nts-chat-bg-image": url},
                    },
                    image_loader=lambda _: None,
                )
                raw = base64.b64decode(payload["package_b64"])
                host_parser.parse_package(raw)
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    names = archive.namelist()
                self.assertTrue(any(name.startswith("images/") and name.endswith(suffix) for name in names))

    def test_production_code_does_not_import_host_internals(self) -> None:
        forbidden = ("utils.", "services.", "plugin.core", "plugin.sdk.shared")
        for path in PLUGIN_ROOT.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    self.assertFalse(
                        any(name == item or name.startswith(item) for item in forbidden),
                        f"{path}:{node.lineno} imports {name}",
                    )

    def test_status_contract_and_no_host_writes(self) -> None:
        status = self._call(self.plugin.get_native_status())
        self.assertTrue(status.is_ok(), status)
        self.assertEqual(status.value["mode"], "native-package-import")
        self.assertTrue(status.value["requires_native_import"])
        self.assertFalse(status.value["capabilities"]["can_install"])
        self.assertTrue(status.value["capabilities"]["can_export"])
        opened = self._call(self.plugin.open_native_settings())
        self.assertFalse(opened.is_ok(), opened)
        self.assertFalse(status.value["capabilities"]["can_open_settings"])
        self.assertNotEqual(self.plugin.theme_path.parent, PLUGIN_ROOT / "static")

    def test_data_url_background_survives_restart_gc_and_export(self) -> None:
        image_url, payload = self._image("PNG")
        legacy_url = f'url("{image_url}")'
        saved_filename = self.plugin._save_background_bytes(payload)
        applied = self._call(
            self.plugin.apply_theme(
                vars={
                    "--nts-chat-bg-image": legacy_url,
                    "--nts-chat-bg": "#ffffff",
                },
                dark_vars={"--nts-chat-bg-image": legacy_url},
            )
        )
        self.assertTrue(applied.is_ok(), getattr(applied, "error", applied))
        self.assertEqual(
            backend._canonicalize_value("--nts-chat-bg-image", legacy_url),
            image_url,
        )
        self.assertTrue(backend._is_safe_value("--nts-chat-bg-image", image_url))
        self.assertTrue(backend._is_safe_value("--nts-chat-bg-image", legacy_url))
        saved = self._call(self.plugin.save_theme(name="Data URL background"))
        self.assertTrue(saved.is_ok(), getattr(saved, "error", saved))

        restarted = backend.NekoThemeStudioPlugin(self.ctx)
        restarted._ensure_dirs()
        restarted._gc_backgrounds()
        self.assertTrue((restarted._backgrounds_dir() / saved_filename).is_file())
        self.assertFalse((restarted._backgrounds_dir() / ".trash" / saved_filename).exists())
        state = self._call(restarted.get_theme())
        self.assertTrue(state.is_ok(), getattr(state, "error", state))
        self.assertEqual(state.value["vars"]["--nts-chat-bg-image"], image_url)
        reapplied = self._call(
            restarted.apply_saved_theme(
                theme_id=saved.value["theme"]["id"],
            )
        )
        self.assertTrue(reapplied.is_ok(), getattr(reapplied, "error", reapplied))
        self.assertTrue(reapplied.value["applied"])

        exported = self._call(restarted.export_theme())
        self.assertTrue(exported.is_ok(), getattr(exported, "error", exported))
        parsed = host_parser.parse_package(base64.b64decode(exported.value["package_b64"]))
        self.assertIn("--nts-chat-bg-image", parsed.light)
        self.assertEqual(len(parsed.images), 1)

    def test_schedule_migrates_from_static_without_overwriting(self) -> None:
        legacy_dir = Path(self.temp.name) / "legacy-static"
        legacy_dir.mkdir()
        legacy = legacy_dir / "schedule.json"
        legacy.write_text('{"enabled": true, "rules": []}', encoding="utf-8")
        self.plugin.static_dir = legacy_dir
        self.assertEqual(self.plugin._schedule_path(), self.plugin.data_dir / "schedule.json")
        self.plugin._ensure_dirs()
        self.assertEqual(
            self.plugin._schedule_path().read_text(encoding="utf-8"),
            legacy.read_text(encoding="utf-8"),
        )
        self.assertTrue(legacy.exists())
        updated = '{"enabled": false, "rules": []}'
        self.plugin._schedule_path().write_text(updated, encoding="utf-8")
        self.plugin._ensure_dirs()
        self.assertEqual(self.plugin._schedule_path().read_text(encoding="utf-8"), updated)

    def test_large_native_archive_imports_and_round_trips(self) -> None:
        buffer = io.BytesIO()
        Image.frombytes(
            "RGB",
            (512, 512),
            os.urandom(512 * 512 * 3),
        ).save(buffer, format="PNG")
        image_url = "data:image/png;base64," + base64.b64encode(
            buffer.getvalue(),
        ).decode("ascii")
        applied = self._call(
            self.plugin.apply_theme(
                vars={
                    "--nts-chat-bg-image": image_url,
                    "--nts-chat-bg": "#ffffff",
                    "--nts-ai-bubble-text": "#202020",
                },
                dark_vars={"--nts-chat-bg-image": image_url},
            )
        )
        self.assertTrue(applied.is_ok(), getattr(applied, "error", applied))
        saved = self._call(self.plugin.save_theme(name="Large native archive"))
        self.assertTrue(saved.is_ok(), getattr(saved, "error", saved))
        exported = self._call(
            self.plugin.export_theme_archive(
                theme_id=saved.value["theme"]["id"],
            )
        )
        self.assertTrue(exported.is_ok(), getattr(exported, "error", exported))
        self.assertGreater(len(exported.value["data"]), 262144)
        imported = self._call(
            self.plugin.import_theme_archive(
                filename="large.neko-theme",
                data=exported.value["data"],
            )
        )
        self.assertTrue(imported.is_ok(), getattr(imported, "error", imported))
        self.assertEqual(imported.value["source_format"], "native-v2")
        self.assertTrue(imported.value["theme"]["has_image"])
        saved = self._call(
            self.plugin.apply_saved_theme(
                theme_id=imported.value["theme"]["id"],
            )
        )
        self.assertTrue(saved.is_ok(), getattr(saved, "error", saved))
        state = self._call(self.plugin.get_theme())
        self.assertEqual(state.value["vars"]["--nts-chat-bg-image"], image_url)

    def test_legacy_archive_with_manifest_still_imports(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("manifest.json", '{"format_version": 1}')
            archive.writestr("theme.json", '{"name":"Legacy","vars":{"--nts-chat-bg":"#ffffff"}}')
        imported = self._call(
            self.plugin.import_theme_archive(
                data=base64.b64encode(buffer.getvalue()).decode("ascii"),
            )
        )
        self.assertTrue(imported.is_ok(), getattr(imported, "error", imported))
        self.assertEqual(imported.value["source_format"], "zip")

    def test_activation_uses_saved_snapshot_and_checks_sdk_result(self) -> None:
        calls = []

        class _RejectedThemePackages:
            async def install_and_activate(self, package_bytes, effects_enabled, *, sha256):
                calls.append((package_bytes, effects_enabled))
                return {"ok": False, "message": "host refused"}

        self.ctx.theme_packages = _RejectedThemePackages()
        palette = backend.default_palette()
        palette["vars"] = {"--nts-chat-bg": "#123456"}
        palette["dark_vars"] = dict(palette["vars"])
        self.plugin._read_unlocked = lambda **_: (_ for _ in ()).throw(
            AssertionError("activation must not reread the saved palette"),
        )
        result = self._call(self.plugin._activate_current_theme(palette))
        self.assertFalse(result["activated"])
        self.assertIn("host refused", result["activation_error"])
        self.assertIs(calls[0][1], True)
        parsed = host_parser.parse_package(calls[0][0])
        self.assertEqual(parsed.light["--nts-chat-bg"], "#123456")

    def test_disabled_activation_sends_empty_package_and_preserves_draft(self) -> None:
        calls = []

        class _ThemePackages:
            async def install_and_activate(self, package_bytes, effects_enabled, *, sha256):
                calls.append((package_bytes, effects_enabled))
                return {"ok": True}

        self.ctx.theme_packages = _ThemePackages()
        result = self._call(
            self.plugin.apply_theme(
                vars={"--nts-chat-bg": "#abcdef"},
                enabled=False,
            )
        )
        self.assertTrue(result.is_ok(), getattr(result, "error", result))
        self.assertTrue(result.value["activated"])
        self.assertFalse(result.value["enabled"])
        self.assertIs(calls[0][1], True)
        installed = host_parser.parse_package(calls[0][0])
        self.assertNotIn("--nts-chat-bg", installed.light)
        state = self._call(self.plugin.get_theme())
        self.assertEqual(state.value["vars"]["--nts-chat-bg"], "#abcdef")

    def test_export_only_builds_file_without_installing(self) -> None:
        calls = []

        class _ThemePackages:
            async def install_and_activate(self, package_bytes, effects_enabled, *, sha256):
                calls.append(package_bytes)
                return {"ok": True}

        self.ctx.theme_packages = _ThemePackages()
        exported = self._call(self.plugin.export_theme())
        self.assertTrue(exported.is_ok(), getattr(exported, "error", exported))
        self.assertEqual(calls, [])

    def test_hosted_entries_have_public_ui_action_decorators(self) -> None:
        names = (
            "apply_theme",
            "reset_theme",
            "export_theme",
            "import_theme",
            "save_theme",
            "apply_saved_theme",
            "delete_theme",
            "export_to_file",
            "import_theme_archive",
            "export_theme_archive",
            "import_background",
            "open_native_settings",
        )
        for name in names:
            action = getattr(getattr(self.plugin, name), "__neko_ui_action__", None)
            self.assertIsNotNone(action, name)
            self.assertEqual(action["id"], name)

    def test_native_settings_uses_only_explicit_host_url(self) -> None:
        self.ctx.native_settings_url = "/settings/theme-packages"
        self.assertFalse(self._call(self.plugin.open_native_settings()).is_ok())
        self.ctx.native_settings_url = "https://host.example/settings/theme-packages"
        opened = self._call(self.plugin.open_native_settings())
        self.assertTrue(opened.is_ok(), opened)
        self.assertEqual(opened.value["url"], self.ctx.native_settings_url)
        self.assertTrue(self._call(self.plugin.get_native_status()).value["capabilities"]["can_open_settings"])

    def test_shipped_presets_normalize_and_parse(self) -> None:
        for theme_id in ("amber-dusk", "graphite"):
            with self.subTest(theme_id=theme_id):
                applied = self._call(self.plugin.apply_saved_theme(theme_id=theme_id))
                self.assertTrue(applied.is_ok(), getattr(applied, "error", applied))
                exported = self._call(self.plugin.export_theme())
                self.assertTrue(exported.is_ok(), getattr(exported, "error", exported))
                host_parser.parse_package(base64.b64decode(exported.value["package_b64"]))

    def test_native_value_conversion_for_legacy_ui_values(self) -> None:
        palette = backend.default_palette()
        palette["vars"].update(
            {
                "--nts-bubble-veil": "0.35",
                "--nts-bubble-radius": "1rem",
                "--nts-chat-bg": "#ffffff",
            }
        )
        palette["dark_vars"] = dict(palette["vars"])
        package = native.encode_package(palette, image_loader=lambda _: None)
        parsed = host_parser.parse_package(base64.b64decode(package["package_b64"]))
        self.assertEqual(parsed.light["--nts-bubble-veil"], "0")
        self.assertEqual(parsed.light["--nts-bubble-radius"], "16px")
        with pytest.raises(ValueError, match="not a portable native value"):
            native.encode_package(
                {
                    "vars": {"--nts-chat-opacity": "inherit"},
                },
                image_loader=lambda _: None,
            )

    def test_native_action_responses_share_package_contract(self) -> None:
        actions = (
            self.plugin.apply_theme(vars={"--nts-chat-bg": "#ffffff"}),
            self.plugin.export_theme(),
            self.plugin.reset_theme(),
        )
        for awaitable in actions:
            result = self._call(awaitable)
            self.assertTrue(result.is_ok(), getattr(result, "error", result))
            payload = result.value
            for key in ("filename", "package_b64", "sha256", "size", "format", "requires_native_import", "state"):
                self.assertIn(key, payload)
            self.assertEqual(payload["format"], "neko-theme-package-v2")
            self.assertTrue(payload["requires_native_import"])
            self.assertIsInstance(payload["state"], dict)
            raw = base64.b64decode(payload["package_b64"], validate=True)
            self.assertEqual(len(raw), payload["size"])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), payload["sha256"])
            host_parser.parse_package(raw)

    def test_legacy_static_user_assets_are_copied_to_data(self) -> None:
        legacy_root = Path(self.temp.name) / "legacy-static"
        legacy_library = legacy_root / backend.LIBRARY_DIR_NAME
        legacy_backgrounds = legacy_root / backend.BACKGROUND_DIR_NAME
        legacy_library.mkdir(parents=True)
        legacy_backgrounds.mkdir(parents=True)
        (legacy_library / "saved.json").write_text('{"name":"Saved"}', encoding="utf-8")
        (legacy_backgrounds / "background.png").write_bytes(b"legacy")
        self.plugin.static_dir = legacy_root
        self.plugin._ensure_dirs()
        self.assertEqual((self.plugin._library_dir() / "saved.json").read_text(encoding="utf-8"), '{"name":"Saved"}')
        self.assertEqual((self.plugin._backgrounds_dir() / "background.png").read_bytes(), b"legacy")
        self.assertTrue((legacy_library / "saved.json").exists())
        self.assertTrue((legacy_backgrounds / "background.png").exists())


@pytest.mark.parametrize(
    "resource,field,token",
    [(resource, field, token) for resource, fields in native.UI_FIELDS.items() for field, token in fields.items()],
)
def test_each_native_token_round_trips(resource: str, field: str, token: str) -> None:
    value = _sample_value(token)
    package = native.encode_package(
        {
            "vars": {token: value},
            "dark_vars": {token: value},
        },
        image_loader=lambda _: None,
    )
    parsed = host_parser.parse_package(base64.b64decode(package["package_b64"]))
    assert token in parsed.light, f"{resource}.{field}"
    assert token in parsed.dark, f"{resource}.{field}"
    assert parsed.stylesheet(effects_enabled=False)
    assert parsed.stylesheet(effects_enabled=True)


if __name__ == "__main__":
    unittest.main()
