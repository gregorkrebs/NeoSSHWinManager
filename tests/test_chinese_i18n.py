"""Chinese locale normalization, coverage and formatting regressions."""

import json
from pathlib import Path
from string import Formatter
import unittest

from src import i18n


class ChineseI18nTests(unittest.TestCase):
    def tearDown(self):
        i18n.set_language("en")

    def test_locale_aliases_and_script_precedence(self):
        cases = {
            "zh": "zh-cn", "zh_CN": "zh-cn", "zh-SG": "zh-cn",
            "zh-Hans": "zh-cn", "zh-Hans-TW": "zh-cn",
            "zh_TW": "zh-tw", "zh-HK": "zh-tw", "zh-MO": "zh-tw",
            "zh-Hant": "zh-tw", "zh-Hant-CN": "zh-tw",
            " zh_hant_hk ": "zh-tw", "简体中文": "zh-cn",
            "繁體中文": "zh-tw", "traditional chinese": "zh-tw",
            "de-DE": "de", "unknown": "en", None: "en",
        }
        for value, expected in cases.items():
            with self.subTest(locale=value):
                self.assertEqual(i18n._normalize_lang(value), expected)

    def test_languages_are_named_and_left_to_right(self):
        for code, name in (("zh-cn", "简体中文"), ("zh-tw", "繁體中文")):
            self.assertIn(code, i18n.available_languages())
            self.assertEqual(i18n.LANGUAGE_NAMES[code], name)
            self.assertFalse(i18n.is_rtl(code))

    def test_catalogs_are_complete_and_preserve_placeholders(self):
        root = Path(i18n._translations_root())
        english = json.loads((root / "en.json").read_text(encoding="utf-8"))
        formatter = Formatter()
        def fields(text):
            return sorted((field, spec, conversion)
                          for _, field, spec, conversion in formatter.parse(text)
                          if field is not None)
        for code in ("zh-cn", "zh-tw"):
            catalog = json.loads((root / (code + ".json")).read_text(encoding="utf-8"))
            self.assertEqual(set(catalog), set(english))
            for key, source in english.items():
                with self.subTest(language=code, key=key):
                    self.assertIsInstance(catalog[key], str)
                    self.assertTrue(catalog[key].strip())
                    self.assertEqual(fields(catalog[key]), fields(source))

    def test_runtime_translation_and_fallback(self):
        for code in ("zh-cn", "zh-tw"):
            i18n.set_language(code)
            self.assertEqual(i18n.current_language(), code)
            self.assertNotEqual(i18n.tr("dialog.save"), "Save")
            rendered = i18n.tr("app.mounted_count", mounted=2, total=5)
            self.assertIn("2", rendered)
            self.assertIn("5", rendered)
            self.assertNotIn("{mounted}", rendered)
            self.assertEqual(i18n.tr("missing.translation.key"), "missing.translation.key")


if __name__ == "__main__":
    unittest.main()
