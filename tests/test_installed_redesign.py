# -*- coding: utf-8 -*-
"""Взаимодействие с карточками установленных модов через настоящий Qt."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class InstalledRedesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["installed-redesign"])

    def setUp(self) -> None:
        from dlmm.config import Settings
        from dlmm.core.mods import ModManager
        from dlmm.ui.installed_page import InstalledPage

        tmp = tempfile.TemporaryDirectory(prefix="dlmm-ui-test-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"APPDATA": str(folder / "appdata"),
                                          "XDG_CONFIG_HOME": str(folder / "config")})
        env.start()
        self.addCleanup(env.stop)
        self.settings = Settings(game_path=str(folder / "Deadlock"))
        self.addons = Path(self.settings.game_path) / "game" / "citadel" / "addons"
        self.addons.mkdir(parents=True)
        (self.addons / "pak01_dir.vpk").write_bytes(b"mod-a")
        (self.addons / "pak02_dir.vpk.off").write_bytes(b"mod-b")
        (self.addons / "pak03_dir.vpk").write_bytes(b"mod-c")
        self.manager = ModManager(self.settings)
        self.manager._save_db({
            "pak01_dir.vpk": {"mod_name": "Test HUD", "author": "Ada", "category": "HUD"},
            "pak02_dir.vpk": {"mod_name": "Test Skin", "author": "Ben", "category": "Skins"},
            "pak03_dir.vpk": {"mod_name": "Sound pack", "author": "Ada", "category": "Sounds"},
        })
        guard = mock.patch("dlmm.core.mods.steam.is_game_running", return_value=False)
        guard.start()
        self.addCleanup(guard.stop)
        self.page = InstalledPage(self.settings, self.manager)
        self.page.resize(620, 600)
        self.page.show()
        QTest.qWait(120)

    def tearDown(self) -> None:
        self.page.close()
        self.page.shutdown()
        self.page.deleteLater()
        QTest.qWait(10)

    def test_keyboard_switch_updates_disk_and_state(self) -> None:
        card = self.page._cards[0]
        self.assertTrue(card.toggle.isChecked())
        self.assertIn("Test HUD", card.toggle.accessibleName())
        card.toggle.setFocus()
        QTest.keyClick(card.toggle, Qt.Key.Key_Space)
        QTest.qWait(30)
        self.assertFalse((self.addons / "pak01_dir.vpk").exists())
        self.assertEqual((self.addons / "pak01_dir.vpk.off").read_bytes(), b"mod-a")
        new_card = self.page._cards[0]
        self.assertFalse(new_card.toggle.isChecked())
        QTest.mouseClick(new_card.toggle, Qt.MouseButton.LeftButton)
        QTest.qWait(30)
        self.assertEqual((self.addons / "pak01_dir.vpk").read_bytes(), b"mod-a")
        self.assertFalse((self.addons / "pak01_dir.vpk.off").exists())
        self.assertTrue(self.page._cards[0].toggle.isChecked())

    def test_compact_row_layout_and_empty_filter_reset(self) -> None:
        self.page.resize(650, 700)
        QTest.qWait(120)
        self.assertEqual(self.page._layout_cols, 1)
        card = self.page._cards[0]
        self.assertGreaterEqual(card.preview.width(), 160)
        self.assertAlmostEqual(card.preview.width() / card.preview.height(), 16 / 9, delta=0.1)
        self.assertLess(card.height(), 165)
        self.assertGreater(card.toggle.pos().x(), 0)
        self.assertTrue(card.delete_btn.isVisible())
        # Не отрисовываем пустой скролл под сообщением; есть явный сброс.
        self.page._search.setText("нет такого мода")
        QTest.qWait(30)
        self.assertTrue(self.page._empty_label.isVisible())
        self.assertFalse(self.page._scroll.isVisible())
        self.assertTrue(self.page._reset_filters.isVisible())
        QTest.mouseClick(self.page._reset_filters, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        self.assertTrue(self.page._scroll.isVisible())
        self.assertEqual(self.page._shown_label.text(), "3 / 3")
        self.assertEqual(self.page._grid.count(), 3)
        self.assertEqual((self.addons / "pak01_dir.vpk").read_bytes(), b"mod-a")
        self.assertEqual((self.addons / "pak02_dir.vpk.off").read_bytes(), b"mod-b")

    def test_responsive_grid_search_state_and_repair_signal(self) -> None:
        narrow = self.page._layout_cols
        self.assertLessEqual(narrow, 2)
        self.page.resize(1200, 770)
        QTest.qWait(120)
        self.assertGreater(self.page._layout_cols, narrow)
        viewport = self.page._scroll.viewport().width()
        self.assertLessEqual(max(c.geometry().right() for c in self.page._cards), viewport)
        self.page._search.setText("Ada")
        QTest.qWait(30)
        self.assertEqual({c.mod.author for c in self.page._cards if c.isVisible()}, {"Ada"})
        self.assertEqual(self.page._grid.count(), 2)
        self.page._status_filter.setCurrentIndex(2)
        QTest.qWait(30)
        self.assertEqual(self.page._grid.count(), 0)
        self.assertTrue(self.page._empty_label.isVisible())
        self.page._search.clear()
        QTest.qWait(30)
        self.assertEqual(self.page._grid.count(), 1)
        self.assertTrue(next(c for c in self.page._cards if c.isVisible()).mod.file_name.endswith("02_dir.vpk"))
        repairs = []
        self.page.repair_requested.connect(lambda: repairs.append(True))
        QTest.mouseClick(self.page._repair_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(repairs, [True])


if __name__ == "__main__":
    unittest.main()
