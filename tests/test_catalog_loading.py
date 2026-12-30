"""Catalogue UI: genuine network wait, error recovery and empty state."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import qInstallMessageHandler
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from dlmm.api.gamebanana import ModRecord, GameBananaError
from dlmm.config import Settings
from dlmm.ui.mods_page import ModsPage, _SKINS_ID


class _Mods:
    def list_installed(self):
        return []


class CatalogueLoadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["catalogue-loading-test"])
        # Emit native Qt warnings/fatal messages to the CI log, also on Windows.
        def log_qt(kind, context, message):
            if kind.name in ("QtWarningMsg", "QtCriticalMsg", "QtFatalMsg"):
                print(f"[catalogue Qt {kind.name}] {message}", file=sys.stderr, flush=True)
        cls._qt_handler = log_qt
        old = qInstallMessageHandler(log_qt)
        cls.addClassCleanup(qInstallMessageHandler, old)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = mock.patch("dlmm.ui.mods_page.app_data_dir", return_value=Path(self.tmp.name))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.client = mock.Mock()
        self.client.get_categories.return_value = []
        self.release = threading.Event()
        self.release.set()
        print("[catalogue] construct", file=sys.stderr, flush=True)
        self.page = ModsPage(Settings(), self.client, _Mods())
        self.page._settings.save = lambda: None
        self.page.resize(1050, 750)
        self.page.show()
        print("[catalogue] shown", file=sys.stderr, flush=True)
        self.addCleanup(self._close)

    def _close(self):
        print("[catalogue] cleanup: shutdown", file=sys.stderr, flush=True)
        self.release.set()
        self.page.shutdown()
        self.page.close()
        self.page.deleteLater()
        QTest.qWait(20)
        print("[catalogue] cleanup complete", file=sys.stderr, flush=True)

    def wait(self, cond, seconds=4):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if cond():
                return
            QTest.qWait(20)
        self.assertTrue(cond())

    def test_shutdown_stops_delayed_category_worker(self):
        # The old 450 ms singleShot could start a new QThread after shutdown,
        # directly before deferred destruction of the page on Windows.
        self.page.shutdown()
        self.page._load_categories()
        QTest.qWait(550)
        self.assertEqual(self.client.get_categories.call_count, 0)
        self.assertIsNone(self.page._categories_worker)
        self.assertFalse(self.page._initial_catalog_timer.isActive())
        self.assertFalse(self.page._categories_timer.isActive())

    def test_slow_initial_load_never_blank_then_shows_cards(self):
        self.release.clear()
        def request(*args, **kwargs):
            self.release.wait(3)
            return [ModRecord(1, "A mod")], 1
        self.client.list_mods.side_effect = request
        self.assertTrue(self.page._catalog_state.isVisible())
        self.assertTrue(self.page._catalog_progress.isVisible())
        self.assertEqual((self.page._catalog_progress.minimum(), self.page._catalog_progress.maximum()), (0, 0))
        self.wait(lambda: self.client.list_mods.call_count == 1)
        QTest.qWait(180)
        self.assertTrue(self.page._catalog_progress.isVisible())
        self.assertEqual(len(self.page._cards), 0)
        self.release.set()
        self.wait(lambda: self.page._loader is None and len(self.page._cards) == 1)
        self.assertFalse(self.page._catalog_state.isVisible())
        self.assertFalse(self.page._catalog_progress.isVisible())
        self.assertEqual(self.client.list_mods.call_count, 1)

    def test_error_retry_same_hero_and_empty_result_no_repeat(self):
        self.client.list_mods.side_effect = [GameBananaError("Сеть недоступна: timeout"), ([], 0)]
        # Same action as a click on a hero chip.
        self.page._set_hero(39980)
        print("[catalogue] hero selected", file=sys.stderr, flush=True)
        self.wait(lambda: self.page._loader is None and bool(self.page._catalog_error))
        print("[catalogue] error visible", file=sys.stderr, flush=True)
        self.assertTrue(self.page._catalog_retry.isVisible())
        self.assertFalse(self.page._catalog_progress.isVisible())
        self.assertIn("Не удалось", self.page._catalog_state_title.text())
        QTest.qWait(200)
        self.page._autoload_if_needed()
        self.assertEqual(self.client.list_mods.call_count, 1)
        self.page._catalog_retry.click()
        print("[catalogue] retry requested", file=sys.stderr, flush=True)
        self.wait(lambda: self.page._loader is None and self.page._no_more)
        print("[catalogue] empty result received", file=sys.stderr, flush=True)
        self.assertTrue(self.page._catalog_state.isVisible())
        self.assertIn("Ничего не найдено", self.page._catalog_state_title.text())
        self.assertFalse(self.page._catalog_retry.isVisible())
        self.assertEqual(self.page._hero_id, 39980)
        self.assertEqual(self.page._category_id, _SKINS_ID)
        self.assertEqual(self.client.list_mods.call_args_list[0], self.client.list_mods.call_args_list[1])
        QTest.qWait(200)
        self.page._autoload_if_needed()
        self.assertEqual(self.client.list_mods.call_count, 2)

    def test_search_retry_preserves_query(self):
        self.client.list_mods.return_value = ([ModRecord(1, "A mod")], 1)
        self.wait(lambda: self.page._loader is None and len(self.page._cards) == 1)
        self.client.search_mods.side_effect = [GameBananaError("HTTP 503"), ([ModRecord(2, "Victor skins")], 1)]
        self.page._search.setText("Victor")
        self.page._search_btn.click()
        self.wait(lambda: self.page._search_worker is None and bool(self.page._catalog_error))
        self.page._catalog_retry.click()
        self.wait(lambda: self.page._search_worker is None and len(self.page._cards) == 1)
        self.assertEqual(self.page._search_query, "Victor")
        self.assertEqual(self.page._search.text(), "Victor")
        self.assertEqual(self.client.search_mods.call_args_list[0], self.client.search_mods.call_args_list[1])
        self.assertFalse(self.page._catalog_state.isVisible())

    def test_preview_keeps_whole_image_when_card_resizes(self):
        from PyQt6.QtGui import QPixmap, QColor
        from PyQt6.QtCore import Qt
        from dlmm.ui.widgets import ModCard
        card = ModCard(ModRecord(50, "Portrait"))
        self.addCleanup(card.deleteLater)
        for width, height in ((320, 640), (800, 200)):
            source = QPixmap(width, height)
            source.fill(QColor("#a08040"))
            card.set_preview(source)
            for card_width in (244, 390, 280):
                card.set_card_width(card_width)
                scaled = card.preview.pixmap()
                bound = card.preview.size()
                expected = source.scaled(bound, Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                self.assertEqual(scaled.size(), expected.size())
                self.assertLessEqual(scaled.width(), bound.width())
                self.assertLessEqual(scaled.height(), bound.height())
