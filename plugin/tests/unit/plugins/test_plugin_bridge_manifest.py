"""清单与文案的一致性：manifest、i18n、示例流程表。"""

from __future__ import annotations

import json
import re
import tomllib
import unittest
from pathlib import Path

from plugin.plugins.plugin_bridge.bridge.flows import load_flows_file

ROOT = Path(__file__).resolve().parents[3] / "plugins" / "plugin_bridge"
LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


def _manifest() -> dict:
    return tomllib.loads((ROOT / "plugin.toml").read_text(encoding="utf-8"))


class ManifestTest(unittest.TestCase):
    def test_entry_points_at_this_package(self) -> None:
        manifest = _manifest()
        self.assertEqual(manifest["plugin"]["id"], "plugin_bridge")
        self.assertEqual(
            manifest["plugin"]["entry"],
            "plugin.plugins.plugin_bridge:PluginBridgePlugin",
        )

    def test_class_is_defined_in_package_entry(self) -> None:
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("class PluginBridgePlugin(", source)

    def test_i18n_configured(self) -> None:
        manifest = _manifest()
        i18n = manifest["plugin"]["i18n"]
        self.assertEqual(i18n["default_locale"], "zh-CN")
        locales_dir = ROOT / i18n["locales_dir"]
        for locale in LOCALES:
            self.assertTrue((locales_dir / f"{locale}.json").is_file(), locale)

    def test_permission_reasons_are_translated(self) -> None:
        reasons = _manifest()["permissions"]["require"]["system.fs:read"]["reason"]
        self.assertEqual(sorted(reasons), sorted(LOCALES))


class I18nTest(unittest.TestCase):
    def setUp(self) -> None:
        source = (ROOT / "__init__.py").read_text(encoding="utf-8")
        self.keys = sorted(set(re.findall(r'tr\(\s*"([^"]+)"', source)))
        self.catalogs = {
            locale: json.loads((ROOT / "i18n" / f"{locale}.json").read_text(encoding="utf-8"))
            for locale in LOCALES
        }

    def test_every_tr_key_exists_in_every_locale(self) -> None:
        self.assertTrue(self.keys)
        for locale, catalog in self.catalogs.items():
            for key in self.keys:
                self.assertIn(key, catalog, f"{locale} 缺 {key}")

    def test_locales_have_the_same_keys(self) -> None:
        expected = sorted(self.catalogs["zh-CN"])
        for locale, catalog in self.catalogs.items():
            self.assertEqual(sorted(catalog), expected, locale)

    def test_entries_have_name_and_description(self) -> None:
        for locale, catalog in self.catalogs.items():
            for key in self.keys:
                self.assertTrue(catalog[key].strip(), f"{locale} 的 {key} 为空")


class ExampleFlowsTest(unittest.TestCase):
    def test_example_file_is_valid(self) -> None:
        book = load_flows_file(ROOT / "flows.example.toml")
        self.assertIn("daily_digest", book.flows)
        self.assertIn("tags_to_each", book.flows)
        self.assertEqual(book.warnings, ())