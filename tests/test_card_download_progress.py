"""Catalogue cards show truthful download state in their existing footer."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class CardDownloadTests(unittest.TestCase):
    def setUp(self):
        from dlmm.api.gamebanana import ModRecord
        from dlmm.ui.widgets import ModCard

        self.app = QApplication.instance() or QApplication(["test-card"])
        self.record = ModRecord(mod_id=17, name="Test mod")
        self.card = ModCard(self.record)
        self.card.show()
        self.app.processEvents()
        self.card.setFixedWidth(self.card.MIN_CARD_W)
        self.app.processEvents()

    def tearDown(self):
        self.card.close()
        self.card.deleteLater()
        self.app.processEvents()

    def test_idle_queued_and_download_progress(self):
        clicks = []
        self.card.install_requested.connect(clicks.append)
        self.card.install_btn.click()
        self.assertEqual(clicks, [self.record])
        footer_height = self.card._action_stack.height()
        self.card.set_download_state("queued", position=3)
        self.assertEqual(self.card.install_btn.text(), "В очереди · №3")
        self.assertFalse(self.card.install_btn.isEnabled())
        self.card.install_btn.click()
        self.assertEqual(len(clicks), 1)
        self.card.set_download_state("preparing")
        self.assertTrue(self.card.download_label.isVisible())
        self.assertEqual(self.card.download_label.text(), "Подготовка…")
        self.card.set_download_state("downloading", 3 * 1024**3, 5 * 1024**3, 10.25 * 1024**2)
        self.app.processEvents()
        self.assertFalse(self.card.install_btn.isVisible())
        self.assertTrue(self.card.download_progress.isVisible())
        self.assertEqual(self.card.download_progress.maximum(), 100)
        self.assertEqual(self.card.download_progress.value(), 60)
        self.assertEqual(self.card.download_label.text(), "60% · 10,25 МБ/с")
        self.assertEqual(self.card._action_stack.height(), footer_height)

    def test_unknown_total_has_bytes_speed_and_no_percent(self):
        self.card.set_download_state("downloading", 1024**2, 0, 1024)
        self.assertEqual(self.card.download_progress.minimum(), 0)
        self.assertEqual(self.card.download_progress.maximum(), 0)
        self.assertNotIn("%", self.card.download_label.text())
        self.assertIn("1 МБ", self.card.download_label.text())
        self.assertIn("<0,01 МБ/с", self.card.download_label.text())
        self.card.set_download_state("downloading", 20, 200, 0)
        self.assertEqual(self.card.download_progress.value(), 10)
        self.assertEqual(self.card.download_label.text(), "10% · 0,00 МБ/с")

    def test_installed_sync_does_not_interrupt_downloading(self):
        self.card.set_download_state("downloading", 10, 20, 1024**2)
        self.card.set_installed(True)
        self.assertTrue(self.card.download_progress.isVisible())
        self.assertTrue(self.card.is_installed)
        self.card.set_download_state("installing")
        self.assertEqual(self.card.download_label.text(), "Установка…")
        self.card.set_download_state("idle")
        self.assertFalse(self.card.download_progress.isVisible())
        self.assertEqual(self.card.install_btn.text(), "Установлен")

    def test_failure_and_cancellation_can_be_retried(self):
        requested = []
        self.card.install_requested.connect(requested.append)
        self.card.set_download_state("failed", message="Ошибка сервера")
        self.assertIn("Повторить", self.card.install_btn.text())
        self.assertEqual(self.card.install_btn.toolTip(), "Ошибка сервера")
        self.assertTrue(self.card.install_btn.isEnabled())
        self.card.install_btn.click()
        self.assertEqual(requested, [self.record])
        self.card.set_download_state("cancelled")
        self.assertIn("Отменено", self.card.install_btn.text())
        self.card.install_btn.click()
        self.assertEqual(requested, [self.record, self.record])
        self.card.set_download_state("idle")
        self.assertEqual(self.card.install_btn.text(), "Установить")
        self.assertEqual(self.card.install_btn.toolTip(), "")

    def test_favorite_and_installed_signal_still_works(self):
        favorites = []
        self.card.favorite_toggled.connect(lambda record, val: favorites.append((record, val)))
        self.card.set_download_state("queued", position=1)
        self.card.favorite_btn.click()
        self.assertEqual(favorites, [(self.record, True)])
        self.card.set_download_state("installed")
        self.assertTrue(self.card.is_installed)
        self.assertTrue(self.card.install_btn.isVisible())
        self.assertEqual(self.card.install_btn.text(), "Установлен")


if __name__ == "__main__":
    unittest.main()
