"""Регрессии: панель героев не пустует даже при недоступном API."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dlmm.api.gamebanana import CatalogCategory, GameBananaClient, GameBananaError
from dlmm.api.hero_categories import bundled_heroes, read_hero_cache, save_hero_cache

try:
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QTest
except ImportError:
    QApplication = None


class HeroSourceTests(unittest.TestCase):
    def test_bundled_snapshot_has_real_gamebanana_category_ids(self):
        heroes = bundled_heroes()
        self.assertEqual(len(heroes), 44)
        self.assertEqual(len({h.cat_id for h in heroes}), 44)
        self.assertIn(CatalogCategory(39980, "Victor"), heroes)
        self.assertIn(CatalogCategory(49634, "Solomon"), heroes)
        self.assertTrue(all(h.count == 0 for h in heroes))

    def test_cache_is_available_after_restart_without_fake_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hero_categories.json"
            save_hero_cache(path, [CatalogCategory(33306, "Abrams", 150)])
            heroes, source = read_hero_cache(path)
            self.assertEqual(heroes, [CatalogCategory(33306, "Abrams")])
            self.assertIn("сохранённый", source)
            path.write_text(json.dumps({"invalid": True}))
            heroes, source = read_hero_cache(path)
            self.assertEqual(len(heroes), 44)
            self.assertIn("резервный", source)

    def test_api_accepts_missing_counts_and_direct_category_ids(self):
        client = GameBananaClient()
        with mock.patch.object(client, "_get_data", return_value=[
            {"_idRow": 33306, "_sName": "Abrams", "_nItemCount": "invalid"},
            {"_sUrl": "https://gamebanana.com/mods/cats/39980?x=1",
             "_sName": "Victor", "_nItemCount": 13},
            {"_idRow": -42, "_sName": "invalid"},
        ]):
            self.assertEqual(client.get_subcategories(33295), [
                CatalogCategory(33306, "Abrams"),
                CatalogCategory(39980, "Victor", 13),
            ])
        with mock.patch.object(client, "_get_data", return_value=[]):
            with self.assertRaises(GameBananaError):
                client.get_subcategories(33295)


class _StubMods:
    def list_installed(self):
        return []


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class HeroPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["hero-test"])

    def setUp(self):
        from dlmm.config import Settings
        from dlmm.ui.mods_page import ModsPage

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for method in ("refresh", "_load_categories", "_autoload_if_needed"):
            patch = mock.patch.object(ModsPage, method, return_value=None)
            patch.start()
            self.addCleanup(patch.stop)
        path_patch = mock.patch("dlmm.ui.mods_page.app_data_dir", return_value=Path(self.tmp.name))
        path_patch.start()
        self.addCleanup(path_patch.stop)
        self.client = mock.Mock()
        self.page = ModsPage(Settings(), self.client, _StubMods())
        self.page._hero_cache_path = Path(self.tmp.name) / "heroes.json"
        self.page.resize(900, 700)
        self.page.show()
        self.app.processEvents()

    def tearDown(self):
        self.page.shutdown()
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()

    def wait_worker(self):
        deadline = time.monotonic() + 4
        while self.page._heroes_worker is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        self.assertIsNone(self.page._heroes_worker)

    def test_real_fallback_visible_immediately_and_all_heroes_scroll(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.client.get_subcategories.side_effect = lambda _: (
            release.wait(2), [CatalogCategory(33306, "Abrams", 120)]
        )[1]
        self.page._hero_toggle.click()
        self.app.processEvents()
        self.assertTrue(self.page._hero_panel.isVisible())
        self.assertEqual(len(self.page._hero_buttons), 45)
        self.assertIn("Обновляем", self.page._hero_status.text())
        names = [b.text() for i, b in self.page._hero_buttons.items() if i]
        self.assertEqual(names, sorted(names, key=str.casefold))
        self.page._hero_scroll.setFixedWidth(360)
        self.app.processEvents()
        QTest.qWait(20)
        last = self.page._hero_buttons[33328]  # Yamato, last alphabetically
        self.page._hero_scroll.ensureWidgetVisible(last)
        self.app.processEvents()
        self.assertTrue(last.isVisible())
        self.assertLess(last.geometry().bottom(), self.page._hero_holder.height())
        self.assertGreater(self.page._hero_scroll.verticalScrollBar().maximum(), 0)
        release.set()
        self.wait_worker()
        self.assertIn("Abrams  120", [b.text() for b in self.page._hero_buttons.values()])

    def test_error_keeps_fallback_and_retry_restores_live_categories(self):
        self.client.get_subcategories.side_effect = [
            GameBananaError("HTTP 503"),
            [CatalogCategory(39980, "Victor", 103), CatalogCategory(49634, "Solomon", 71)],
        ]
        self.page._hero_toggle.click()
        self.wait_worker()
        self.assertEqual(len(self.page._hero_buttons), 45)
        self.assertIn("недоступна", self.page._hero_status.text())
        self.assertEqual(self.page._hero_retry.text(), "Повторить")
        self.assertTrue(self.page._hero_retry.isEnabled())
        self.page._hero_retry.click()
        self.wait_worker()
        self.assertEqual(list(self.page._hero_buttons), [0, 49634, 39980])
        self.assertIn("обновлён", self.page._hero_status.text())
        self.assertTrue(self.page._hero_cache_path.is_file())
        self.page._hero_buttons[39980].click()
        self.assertEqual(self.page._hero_id, 39980)
        self.assertEqual(self.page._category_id, 33295)
        self.assertTrue(self.page._hero_buttons[39980].isChecked())

    def test_empty_response_preserves_cached_list_and_retries_on_reopen(self):
        save_hero_cache(self.page._hero_cache_path, [CatalogCategory(49634, "Solomon", 71)])
        self.client.get_subcategories.side_effect = [
            [], [CatalogCategory(49634, "Solomon", 71)]
        ]
        self.page._hero_toggle.click()
        self.wait_worker()
        self.assertEqual(self.page._hero_buttons[49634].text(), "Solomon")
        self.assertIn("сохранённый", self.page._hero_status.text())
        self.page._hero_toggle.click()
        self.assertFalse(self.page._hero_panel.isVisible())
        self.page._hero_toggle.click()
        self.wait_worker()
        self.assertEqual(self.page._hero_buttons[49634].text(), "Solomon  71")
        self.assertEqual(self.client.get_subcategories.call_count, 2)


if __name__ == "__main__":
    unittest.main()
