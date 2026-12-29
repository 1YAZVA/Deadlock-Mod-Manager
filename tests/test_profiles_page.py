"""Offscreen entry-point test of profile buttons, confirmations and guard."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox
except ImportError:
    QApplication = None

from test_profiles import ProfileFixture


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class ProfilesPageTests(ProfileFixture):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["profile-test"])

    def setUp(self):
        super().setUp()
        from dlmm.ui.profiles_page import ProfilesPage

        self.guard = mock.Mock(return_value=True)
        self.page = ProfilesPage(self.settings, self.manager, can_change=self.guard)
        self.page._store = self.store
        self.page.resize(900, 650)
        self.page.show()
        self.page.refresh()
        self.app.processEvents()
        self.addCleanup(self.page.close)
        warning = mock.patch.object(QMessageBox, "warning")
        self.warning = warning.start()
        self.addCleanup(warning.stop)
        self.put("pak01_dir.vpk", b"active")
        self.put("pak02_dir.vpk.off", b"inactive")

    def test_create_apply_rename_save_and_confirm_delete(self):
        with mock.patch.object(QInputDialog, "getText", return_value=("Игра", True)):
            self.page._create_btn.click()
        self.assertEqual(self.page._profile_list.count(), 1)
        self.assertEqual(self.page._entries_list.count(), 2)
        self.assertIn("Включено: 1", self.page._details.text())
        self.manager.set_enabled("pak01_dir.vpk", False)
        self.manager.set_enabled("pak02_dir.vpk", True)
        changed = []
        self.page.changed.connect(lambda: changed.append(True))
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.page._apply_btn.click()
        self.assertFalse(changed)
        self.assertTrue((self.addons / "pak01_dir.vpk.off").exists())
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page._apply_btn.click()
        self.assertTrue(changed)
        self.assertTrue((self.addons / "pak01_dir.vpk").exists())
        self.assertTrue((self.addons / "pak02_dir.vpk.off").exists())
        with mock.patch.object(QInputDialog, "getText", return_value=("Сборка", True)):
            self.page._rename_btn.click()
        self.assertEqual(self.page._name.text(), "Сборка")
        self.manager.set_enabled("pak01_dir.vpk", False)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page._save_btn.click()
        self.assertIn("Включено: 0", self.page._details.text())
        before = self.files()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.page._delete_btn.click()
        self.assertEqual(self.page._profile_list.count(), 1)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.page._delete_btn.click()
        self.assertEqual(self.page._profile_list.count(), 0)
        self.assertEqual(self.files(), before)
        self.warning.assert_not_called()

    def test_guard_blocks_snapshot_and_apply(self):
        self.guard.return_value = False
        with mock.patch.object(QInputDialog, "getText") as dialog:
            self.page._create_btn.click()
            dialog.assert_not_called()
        p = self.store.create("Набор")
        self.page.refresh(p.profile_id)
        self.manager.set_enabled("pak01_dir.vpk", False)
        before = self.files()
        with mock.patch.object(QMessageBox, "question") as confirm:
            self.page._apply_btn.click()
            confirm.assert_not_called()
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
