# -*- coding: utf-8 -*-
"""Фактические Qt-состояния очереди загрузок и компактного информера."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class DownloadsPanelQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["download-panel-test"])

    def setUp(self) -> None:
        from dlmm.ui.downloads_panel import DownloadsPanel

        self.panel = DownloadsPanel()
        self.panel.resize(620, 340)
        self.panel.show()

    def tearDown(self) -> None:
        self.panel.close()
        self.panel.deleteLater()
        QTest.qWait(10)

    def _order(self) -> list[int]:
        return [self.panel._list.itemAt(i).widget().token
                for i in range(self.panel._list.count() - 1)]

    def test_ten_waiting_rows_then_reuse_active_and_keep_history(self) -> None:
        p = self.panel
        for i in range(10):
            p.enqueue(i, f"Mod {i}", size=1024*(i+1))
        self.assertEqual(p.queued_count(), 10)
        self.assertEqual(self._order(), list(range(10)))
        self.assertEqual(p._rows[9].state_label.text(), "№ 10")
        original = p._rows[0]
        p.start(0, "Mod 0")
        self.assertIs(p._rows[0], original)
        self.assertEqual(len(p._rows), 10)
        self.assertEqual(p.queued_count(), 9)
        self.assertEqual(p._rows[1].state_label.text(), "№ 1")
        p.start(0, "Mod 0")  # повторный старт не дублирует запись
        self.assertIs(p._rows[0], original)
        p.finish(0)
        p.start(1, "Mod 1")
        self.assertEqual(self._order()[0], 1)
        self.assertEqual(self._order()[-1], 0)
        self.assertEqual(p._rows[0]._state, "done")
        p.fail(1, "Файл удалён", retry=None)
        self.assertEqual(p._rows[1]._state, "failed")
        self.assertEqual(p._rows[1].action_btn.text(), "Убрать")
        p._clear_btn.click()
        self.assertNotIn(0, p._rows)
        self.assertIn(1, p._rows)
        self.assertIn("Ошибки: 1", p._count.text())

    def test_progress_unknown_size_and_collapsed_stage(self) -> None:
        p = self.panel
        p.enqueue(1, "An extremely long mod " * 20)
        p.start(1, "An extremely long mod " * 20)
        p.set_details(1, size=1_000_000, filename="a.zip")
        p.stage(1, "Получение профиля")
        row = p._rows[1]
        self.assertIn("Получение", row.status_label.text())
        p._collapse_btn.click()
        self.assertFalse(p._expanded)
        p.progress(1, 150, 0)
        self.assertIn("размер неизвестен", row.status_label.text())
        self.assertEqual(row.progress.maximum(), 0)
        row._last_time -= 1
        p.progress(1, 600, 1000)
        self.assertEqual(row.progress.value(), 60)
        self.assertIn("/с", row.status_label.text())
        self.assertIn("из", p._summary_detail.text())
        self.assertEqual(p._summary_progress.value(), 60)
        row._last_progress_time -= 3
        p._tick()
        self.assertIn("0 Б/с", p._summary_detail.text())
        p.stage(1, "Установка")
        self.assertIn("Установка", p._summary_detail.text())
        p.enqueue(2, "Second")
        p.finish(1)
        p.start(2, "Second")
        self.assertFalse(p._expanded)
        self.assertEqual(p._summary.text(), "Second")
        QTest.qWait(40)
        self.assertFalse(p._scroll.isVisible())
        self.assertTrue(p._summary_progress.isVisible())

    def test_retryable_error_can_be_dismissed_without_retry_or_removing_active(self) -> None:
        p = self.panel
        retry = mock.Mock()
        p.start(1, "Active")
        p.enqueue(2, "Broken", identity=("mod", 22))
        p.fail(2, "Нет связи", retry=retry)
        row = p._rows[2]
        self.assertEqual(row.action_btn.text(), "Повторить")
        self.assertFalse(row.dismiss_btn.isHidden())
        row.dismiss_btn.click()
        self.assertNotIn(2, p._rows)
        self.assertNotIn(2, p._retry_actions)
        self.assertEqual(p._rows[1]._state, "active")
        retry.assert_not_called()

    def test_new_attempt_replaces_matching_error_only(self) -> None:
        p = self.panel
        retry = mock.Mock()
        for token, key in [(1, ("mod", 57)), (2, ("sound", 57)), (3, ("mod", 58))]:
            p.enqueue(token, "Same name", identity=key)
            p.fail(token, "Нет связи", retry=retry)
        p.enqueue(4, "Renamed mod", identity=("mod", 57))
        self.assertEqual(set(p._rows), {2, 3, 4})
        self.assertNotIn(1, p._retry_actions)
        p.start(4, "Renamed mod")
        p.finish(4)
        self.assertEqual(p._rows[4]._state, "done")
        self.assertEqual(p._rows[2]._state, "failed")
        self.assertEqual(p._rows[3]._state, "failed")
        retry.assert_not_called()
        self.assertTrue(p._rows[4].dismiss_btn.isHidden())

    def test_cancel_queue_and_active_and_retry(self) -> None:
        p = self.panel
        p.enqueue(1, "Waiting")
        p.start(2, "Active")
        cancel = []
        p.cancel_requested.connect(cancel.append)
        p._rows[1].action_btn.click()
        p._rows[2].action_btn.click()
        self.assertEqual(cancel, [1, 2])
        p.cancelled(1)
        self.assertEqual(p._rows[1]._state, "cancelled")
        self.assertEqual(p._rows[1].action_btn.text(), "Убрать")
        retry = mock.Mock()
        p.fail(2, "Нет связи", retry=retry)
        p._rows[2].action_btn.click()
        retry.assert_called_once()
        self.assertNotIn(2, p._rows)
        self.assertIn(1, p._rows)


if __name__ == "__main__":
    unittest.main()
