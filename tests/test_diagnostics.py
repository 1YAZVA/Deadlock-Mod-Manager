"""Diagnostics regressions with real VPK fixture files, without touching an installed game."""
from __future__ import annotations

import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton

from dlmm.config import Settings
from dlmm.core import steam
from dlmm.core.diagnostics import disable_diagnosed_mod, scan_diagnostics
from dlmm.core.mods import ModError, ModManager
from dlmm.ui.diagnostics_page import DiagnosticsPage

GAMEINFO = '"GameInfo"\n{\n "FileSystem"\n {\n "SearchPaths"\n {\n "Game" "citadel"\n "Game" "citadel/addons"\n }\n }\n}\n'


def vpk(resource=b"hero", external=False, version=2):
    entry = struct.pack("<IHHIIH", 0, 0, 0 if external else 0x7FFF, 0, 4, 0xFFFF)
    tree = b"vmdl_c\x00models\x00" + resource + b"\x00" + entry + b"\x00\x00\x00"
    data = b"" if external else b"data"
    return struct.pack("<7I", 0x55AA1234, version, len(tree), len(data), 0, 0, 0) + tree + data


class DiagnosticsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"APPDATA": str(root / "app"),
                                          "XDG_CONFIG_HOME": str(root / "app")})
        env.start()
        self.addCleanup(env.stop)
        process = mock.patch.object(steam, "is_game_running", return_value=False)
        self.running = process.start()
        self.addCleanup(process.stop)
        self.game = root / "Deadlock"
        self.addons = self.game / "game" / "citadel" / "addons"
        self.addons.mkdir(parents=True)
        self.gi = self.addons.parent / "gameinfo.gi"
        self.gi.write_text(GAMEINFO, encoding="utf-8")
        self.settings = Settings(game_path=str(self.game))
        self.manager = ModManager(self.settings)

    def put(self, name, data):
        (self.addons / name).write_bytes(data)

    def make_conflict(self):
        self.put("a.vpk", vpk())
        self.put("b.vpk", vpk())
        self.put("disabled.vpk.off", vpk())
        self.manager._save_db({"a.vpk": {"mod_id": 1, "mod_name": "Альфа"},
                               "b.vpk": {"mod_id": 2, "mod_name": "Бета"}})

    def test_conflicts_exclude_disabled_and_scan_is_read_only(self):
        self.make_conflict()
        before = {p.name: p.read_bytes() for p in self.addons.iterdir()}
        report = scan_diagnostics(self.manager)
        conflicts = [i for i in report.issues if i.kind == "conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertFalse(any(i.kind == "setup" for i in report.issues))
        self.assertEqual({m.name for m in conflicts[0].mods}, {"Альфа", "Бета"})
        self.assertEqual(conflicts[0].resources, ("models/hero.vmdl_c",))
        self.assertEqual((report.active, report.disabled, report.checked_sets), (2, 1, 3))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.addons.iterdir()})
        self.assertEqual(self.gi.read_text(), GAMEINFO)

    def test_incomplete_corrupt_unknown_and_disabled(self):
        self.put("pak01_dir.vpk", vpk(external=True))
        self.put("bad.vpk.off", b"bad")
        self.put("unknown.vpk", vpk(version=9))
        report = scan_diagnostics(self.manager)
        invalid = [i for i in report.issues if i.kind == "invalid"]
        self.assertEqual(len(invalid), 2)
        self.assertTrue(any("не хватает части" in issue.detail for issue in invalid))
        self.assertTrue(any(not issue.mods[0].active for issue in invalid))
        self.assertEqual(sum(i.kind == "unverified" for i in report.issues), 1)

    def test_disable_group_preserves_files_and_rejects_stale_snapshot(self):
        self.make_conflict()
        self.put("extra.vpk", vpk(b"other"))
        self.manager._save_db({"a.vpk": {"mod_id": 1, "mod_name": "Альфа"},
                               "extra.vpk": {"mod_id": 1, "mod_name": "Альфа"},
                               "b.vpk": {"mod_id": 2, "mod_name": "Бета"}})
        report = scan_diagnostics(self.manager)
        ref = next(m for i in report.issues if i.kind == "conflict"
                   for m in i.mods if m.name == "Альфа")
        self.running.return_value = True
        with self.assertRaises(ModError):
            disable_diagnosed_mod(self.manager, report, ref)
        self.running.return_value = False
        disable_diagnosed_mod(self.manager, report, ref)
        self.assertEqual((self.addons / "a.vpk.off").read_bytes(), vpk())
        self.assertEqual((self.addons / "extra.vpk.off").read_bytes(), vpk(b"other"))
        self.assertFalse(any(i.kind == "conflict" for i in scan_diagnostics(self.manager).issues))
        with self.assertRaises(ModError):
            disable_diagnosed_mod(self.manager, report, ref)

    def test_multipart_and_mixed_state_preserve_all_parts(self):
        self.put("pak01_dir.vpk", vpk(external=True))
        self.put("pak01_000.vpk", b"data")
        self.put("extra.vpk.off", vpk(b"other"))
        self.manager._save_db({"pak01_dir.vpk": {"mod_id": 1, "mod_name": "Сборка"},
                               "extra.vpk": {"mod_id": 1, "mod_name": "Сборка"}})
        report = scan_diagnostics(self.manager)
        ref = next(i.mods[0] for i in report.issues if i.title == "Мод включён не полностью")
        self.assertEqual(ref.state, "mixed")
        self.assertEqual(report.checked_sets, 2)
        disable_diagnosed_mod(self.manager, report, ref)
        self.assertEqual((self.addons / "pak01_000.vpk.off").read_bytes(), b"data")
        self.assertEqual((self.addons / "pak01_dir.vpk.off").read_bytes(), vpk(external=True))
        self.assertEqual(scan_diagnostics(self.manager).disabled, 1)

    def test_missing_folder_and_searchpaths_not_repaired_by_scan(self):
        self.addons.rmdir()
        self.gi.write_text(GAMEINFO.replace(' "Game" "citadel/addons"\n', ""))
        report = scan_diagnostics(self.manager)
        self.assertEqual(sum(i.kind == "setup" for i in report.issues), 2)
        self.assertFalse(self.addons.exists())

    def test_ui_async_scan_and_explicit_disable(self):
        self.make_conflict()
        app = QApplication.instance() or QApplication([])
        allowed = mock.Mock(return_value=True)
        page = DiagnosticsPage(self.settings, self.manager, can_change=allowed)
        changed = mock.Mock()
        page.changed.connect(changed)
        try:
            page.resize(1050, 650)
            page.show()
            page.refresh()
            self.wait(page, app)
            buttons = [b for b in page.findChildren(QPushButton)
                       if b.text() == "Отключить мод" and b.isVisible()]
            self.assertEqual(len(buttons), 2)
            allowed.return_value = False
            buttons[0].click()
            self.assertTrue((self.addons / "a.vpk").exists())
            allowed.return_value = True
            with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                buttons[0].click()
            self.wait(page, app)
            changed.assert_called_once()
            self.assertTrue((self.addons / "a.vpk.off").exists())
            self.assertFalse(any(i.kind == "conflict" for i in page._report.issues))
        finally:
            page.shutdown()
            page.close()

    def wait(self, page, app):
        end = time.monotonic() + 8
        while page._worker is not None and time.monotonic() < end:
            app.processEvents()
            time.sleep(.01)
        self.assertIsNone(page._worker)
        self.assertIsNotNone(page._report)
        app.processEvents()
