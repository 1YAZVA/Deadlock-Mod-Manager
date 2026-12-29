"""Conservative file update detection and explicit UI selection."""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from dlmm.api.gamebanana import ModFile
from dlmm.core.mods import InstalledMod
from dlmm.core.mod_updates import check_update, group_installed


def mod(model="Mod", **extra):
    m = InstalledMod("pak01_dir.vpk", Path("pak01_dir.vpk"), 123, False,
                     mod_id=1, mod_name=model, model=model, file_id=10)
    for key, value in extra.items():
        setattr(m, key, value)
    return m


def file(id=10, name="skin.zip", date=100, md5="a"):
    return ModFile(id, name, 32, f"https://gamebanana.com/dl/{id}", date_added=date, md5=md5)


class UpdateComparisonTests(unittest.TestCase):
    def test_namespace_and_unmanaged(self):
        unknown = mod(); unknown.mod_id = None
        groups, unmanaged = group_installed([mod(), mod("Sound"), unknown])
        self.assertEqual(set(groups), {("mod", 1), ("sound", 1)})
        self.assertEqual(unmanaged, [unknown])

    def test_current_ignores_profile_version_and_older_files(self):
        m = mod(source_md5="a", source_version="1")
        result = check_update(m, {"version": "2", "files": [file(), file(9, "alt.zip", 90)]})
        self.assertEqual(result.status, "current")
        self.assertFalse(result.actionable)

    def test_same_id_changed_archive(self):
        result = check_update(mod(source_md5="a"), {"files": [file(md5="b")]})
        self.assertEqual(result.status, "update")
        self.assertEqual(result.candidates[0].file_id, 10)

    def test_new_same_name(self):
        result = check_update(mod(), {"files": [file(), file(11, date=110, md5="b")]})
        self.assertEqual(result.status, "update")
        self.assertEqual(result.candidates[0].file_id, 11)

    def test_new_alternative_and_removed_file(self):
        result = check_update(mod(), {"files": [file(), file(11, "green.zip", 110)]})
        self.assertEqual(result.status, "alternatives")
        self.assertEqual(result.candidates[0].file_id, 11)
        self.assertEqual(check_update(mod(), {"files": [file(11)]}).status, "alternatives")

    def test_duplicate_hash_and_unknown_metadata(self):
        m = mod(source_md5="a")
        self.assertEqual(check_update(m, {"files": [file(), file(11, date=120)]}).status, "current")
        self.assertEqual(check_update(m, {"files": [file(md5="")]}).status, "unknown")
        self.assertEqual(check_update(m, {"files": []}).status, "unavailable")
        with self.assertRaises(ValueError):
            check_update(m, {})


class UpdatePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(["mod-updates-test"])

    def test_choice_async_and_last_valid(self):
        from PyQt6.QtWidgets import QComboBox, QPushButton
        from PyQt6.QtTest import QTest
        from dlmm.config import Settings
        from dlmm.ui.mod_updates_page import ModUpdatesPage
        client = Mock()
        client.get_mod_profile.return_value = {"name": "Skin", "files": [file(), file(11, "green.zip", 111)]}
        client.get_sound_profile.return_value = {"name": "Sound", "files": [file()]}
        local = Mock()
        local.list_installed.return_value = [mod(), mod("Sound")]
        page = ModUpdatesPage(Settings(), client, local)
        self.addCleanup(page.shutdown)
        selections = []
        page.update_requested.connect(lambda r, f: selections.append((r.model, f)))
        page.refresh()
        deadline = time.monotonic() + 3
        while page._worker is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        self.assertIsNone(page._worker)
        self.assertEqual(client.get_sound_profile.call_count, 1)
        combo = page.findChild(QComboBox)
        self.assertIsNotNone(combo)
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "Установить вариант")
        self.assertFalse(button.isEnabled())
        combo.setCurrentIndex(1)
        self.assertTrue(button.isEnabled())
        button.click()
        self.assertEqual(selections, [("Mod", 11)])
        # A failed refresh retains the result, but cannot queue its stale file.
        client.get_mod_profile.side_effect = RuntimeError("network unavailable")
        page.refresh()
        deadline = time.monotonic() + 3
        while page._worker is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        QTest.qWait(20)
        self.assertEqual(page._results[("mod", 1)].status, "alternatives")
        self.assertIn(("mod", 1), page._errors)
        self.assertFalse(next(b for b in page.findChildren(QPushButton) if b.text() == "Установить вариант").isEnabled())


if __name__ == "__main__":
    unittest.main()
