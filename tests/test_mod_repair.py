"""Repair/path safety regressions; use disposable game and app-data directories."""
from __future__ import annotations

import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from dlmm.config import Settings
from dlmm.core import gameinfo, steam
from dlmm.core.mods import ModError, ModManager, VANILLA_BACKUP_NAME


GAMEINFO = (
    '"GameInfo"\n{\n\t"FileSystem"\n\t{\n\t\t"SearchPaths"\n\t\t{\n'
    '\t\t\t"Game" "citadel"\n\t\t\t"Game" "core"\n\t\t}\n\t}\n}\n'
)


def make_vpk(resource=b"hero", *, external=False):
    """Minimal real VPK v2 directory index, one four-byte resource."""
    entry = struct.pack("<IHHIIH", 0, 0, 0 if external else 0x7FFF, 0, 4, 0xFFFF)
    tree = b"vmdl_c\x00models\x00" + resource + b"\x00" + entry + b"\x00\x00\x00"
    data = b"" if external else b"data"
    return struct.pack("<7I", 0x55AA1234, 2, len(tree), len(data), 0, 0, 0) + tree + data


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = mock.patch.dict(os.environ, {"APPDATA": str(self.root / "app"),
                                          "XDG_CONFIG_HOME": str(self.root / "app")})
        env.start()
        self.addCleanup(env.stop)
        process = mock.patch.object(steam, "is_game_running", return_value=False)
        self.running = process.start()
        self.addCleanup(process.stop)
        self.game = self.root / "Deadlock"
        self.inner = self.game / "game" / "citadel"
        self.inner.mkdir(parents=True)
        self.info = self.inner / "gameinfo.gi"
        self.info.write_text(GAMEINFO, encoding="utf-8")
        self.addons = self.inner / "addons"
        self.settings = Settings(game_path=str(self.game))
        self.manager = ModManager(self.settings)

    def test_prepare_missing_folder_and_normalizes_selected_path(self):
        self.settings.game_path = str(self.addons)
        self.assertEqual(self.manager.prepare_game_folder(), self.game)
        self.assertTrue(self.addons.is_dir())
        self.assertEqual(Settings.load().game_path, str(self.game))
        self.assertEqual(self.info.read_text(), GAMEINFO)

    def test_repair_autodetects_missing_game_and_reconnects(self):
        self.settings.game_path = str(self.root / "not-installed")
        with mock.patch.object(steam, "find_game_dir", return_value=self.game):
            result = self.manager.repair_mod_setup()
        self.assertTrue(result.addons_created)
        self.assertTrue(result.search_path_repaired)
        self.assertTrue(gameinfo.addons_path_present(self.game))
        self.assertEqual(self.info.with_name("gameinfo.gi.dlmm.bak").read_text(), GAMEINFO)
        self.assertFalse((self.root / "not-installed").exists())
        self.assertFalse(self.manager.repair_mod_setup().search_path_repaired)

    def test_wrong_game_never_creates_directory(self):
        self.settings.game_path = str(self.root)
        with mock.patch.object(steam, "find_game_dir", return_value=None):
            with self.assertRaises(ModError):
                self.manager.prepare_game_folder()
        self.assertFalse((self.root / "game").exists())

    def test_manifest_in_other_library_beats_stale_known_folder(self):
        steam_root = self.root / "steam"
        old = steam_root / "steamapps" / "common" / "Deadlock"
        (old / "game" / "citadel").mkdir(parents=True)
        new_library = self.root / "library"
        new = new_library / "steamapps" / "common" / "Deadlock"
        (new / "game" / "citadel").mkdir(parents=True)
        # Portable forward-slash VDF format works on all platforms.
        (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n "1"\t"' + new_library.as_posix() + '"\n}\n'
        )
        (new_library / "steamapps" / "appmanifest_1422450.acf").write_text(
            '"AppState"\n{\n"installdir" "Deadlock"\n}\n'
        )
        with mock.patch.object(steam, "find_steam_path", return_value=steam_root):
            self.assertEqual(steam.find_game_dir(), new)

    def test_repair_preserves_different_steam_gameinfo_versions(self):
        self.manager.repair_mod_setup()
        new = "// Steam update\n" + GAMEINFO
        self.info.write_text(new)
        self.manager.repair_mod_setup()
        self.assertIn("// Steam update", self.info.read_text())
        backup_contents = {p.read_text() for p in self.inner.glob("gameinfo.gi.dlmm.bak*")}
        self.assertEqual(backup_contents, {GAMEINFO, new})

    def test_invalid_gameinfo_not_synthesized(self):
        original = "SearchPaths\n{\nGame unknown\n}\n"
        self.info.write_text(original)
        with self.assertRaises(ModError):
            self.manager.repair_mod_setup()
        self.assertEqual(self.info.read_text(), original)

    def test_repair_does_not_change_open_game_or_restore_backup(self):
        self.manager.prepare_game_folder()
        (self.addons / "pak01_dir.vpk").write_bytes(make_vpk())
        self.manager.disable_for_vanilla()
        backup = self.inner / VANILLA_BACKUP_NAME
        self.running.return_value = True
        for action in (self.manager.repair_mod_setup, self.manager.restore_after_vanilla,
                       self.manager.ensure_mods_search_path):
            with self.assertRaises(ModError):
                action()
        self.assertFalse(self.addons.exists())
        self.assertTrue((backup / "pak01_dir.vpk").exists())

    def test_repair_diagnoses_conflicts_incomplete_and_names(self):
        self.manager.prepare_game_folder()
        contents = {
            "pak01_dir.vpk": make_vpk(),
            "pak02_dir.vpk": make_vpk(),
            "pak03_dir.vpk": make_vpk(b"other", external=True),
            "pak05_000.vpk": b"data",
            "model.vpk": make_vpk(b"valid"),
            "pak09_dir.vpk.off": make_vpk(b"off"),
        }
        for name, data in contents.items():
            (self.addons / name).write_bytes(data)
        result = self.manager.repair_mod_setup()
        self.assertCountEqual(result.disabled, ["pak03_dir.vpk", "pak05_000.vpk"])
        self.assertEqual(result.renamed, [("model.vpk", "pak04_dir.vpk")])
        self.assertTrue(any("конфликт ресурсов" in warning for warning in result.warnings))
        self.assertEqual((self.addons / "pak03_dir.vpk.off").read_bytes(), contents["pak03_dir.vpk"])
        self.assertEqual((self.addons / "pak05_000.vpk.off").read_bytes(), contents["pak05_000.vpk"])
        self.assertEqual((self.addons / "pak04_dir.vpk").read_bytes(), contents["model.vpk"])
        self.assertTrue((self.addons / "pak09_dir.vpk.off").exists())
        self.assertEqual(self.manager.repair_mod_setup().disabled, [])

    def test_vanilla_restore_keeps_chunks_and_metadata_together(self):
        source = self.root / "pak01_dir.vpk"
        source.write_bytes(make_vpk(external=True))
        (self.root / "pak01_000.vpk").write_bytes(b"data")
        self.manager.install_vpk(source, {"mod_id": 88, "mod_name": "original"})
        self.manager.disable_for_vanilla()
        self.addons.mkdir()
        (self.addons / "pak01_dir.vpk").write_bytes(make_vpk(b"new"))
        self.assertTrue(self.manager.restore_after_vanilla())
        self.assertEqual((self.addons / "pak02_dir.vpk").read_bytes(), source.read_bytes())
        self.assertEqual((self.addons / "pak02_000.vpk").read_bytes(), b"data")
        self.assertFalse((self.addons / "pak01_000.vpk").exists())
        self.assertEqual(next(m.file_name for m in self.manager.list_installed() if m.mod_id == 88),
                         "pak02_dir.vpk")

    def test_install_failure_preserves_working_old_mod(self):
        source = self.root / "pak01_dir.vpk"
        data = make_vpk()
        source.write_bytes(data)
        self.manager.install_vpk(source, {"mod_id": 10})
        source.write_bytes(make_vpk(b"new"))
        with mock.patch("dlmm.core.mods.shutil.copy2", side_effect=OSError("disk full")):
            with self.assertRaises(ModError):
                self.manager.install_vpk(source, {"mod_id": 10})
        self.assertEqual((self.addons / "pak01_dir.vpk").read_bytes(), data)

    def test_update_disabled_mod_stays_disabled(self):
        source = self.root / "pak01_dir.vpk"
        source.write_bytes(make_vpk())
        self.manager.install_vpk(source, {"mod_id": 10})
        self.manager.set_enabled(source.name, False)
        data = make_vpk(b"new")
        source.write_bytes(data)
        item = self.manager.install_vpk(source, {"mod_id": 10})
        self.assertFalse(item.enabled)
        self.assertEqual(item.path.read_bytes(), data)
        self.assertFalse((self.addons / source.name).exists())

    def test_archive_duplicate_slot_in_separate_folders_preserves_sets(self):
        archive = self.root / "mods.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for folder, data in (("a", b"aaaa"), ("b", b"bbbb")):
                z.writestr(folder + "/pak01_dir.vpk", make_vpk(external=True))
                z.writestr(folder + "/pak01_000.vpk", data)
        mods = self.manager.install_download(archive, {"mod_id": 10})
        self.assertEqual([m.file_name for m in mods], ["pak01_dir.vpk", "pak02_dir.vpk"])
        self.assertEqual((self.addons / "pak01_000.vpk").read_bytes(), b"aaaa")
        self.assertEqual((self.addons / "pak02_000.vpk").read_bytes(), b"bbbb")
        self.assertEqual(len(self.manager.list_installed()), 1)
        self.assertEqual(self.manager.list_installed()[0].file_names, ["pak01_dir.vpk", "pak02_dir.vpk"])


if __name__ == "__main__":
    unittest.main()
