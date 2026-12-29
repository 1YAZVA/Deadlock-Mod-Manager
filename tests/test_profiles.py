# -*- coding: utf-8 -*-
"""Profile persistence, identities and non-destructive transactional switches."""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from dlmm.config import Settings
from dlmm.core import steam
from dlmm.core.mods import ModManager
from dlmm.core.profiles import ProfileError, ProfileStore


class ProfileFixture(unittest.TestCase):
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
        self.addons = self.game / "game" / "citadel" / "addons"
        self.addons.mkdir(parents=True)
        self.settings = Settings(game_path=str(self.game))
        self.manager = ModManager(self.settings)
        self.path = self.root / "profiles.json"
        self.store = ProfileStore(self.manager, self.path)

    def put(self, name, data=b"vpk-file"):
        path = self.addons / name
        path.write_bytes(data)
        return path

    def files(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.addons.iterdir()}


class ProfileTests(ProfileFixture):
    def test_create_and_apply_saved_states_without_deleting_files(self):
        self.put("pak01_dir.vpk", b"first")
        self.put("pak02_dir.vpk.off", b"second")
        first = self.store.create("Игра")
        self.assertEqual(first.enabled_count, 1)
        original = self.files()
        self.manager.set_enabled("pak01_dir.vpk", False)
        self.manager.set_enabled("pak02_dir.vpk", True)
        second = self.store.create("Другие моды")
        self.assertNotEqual(first.profile_id, second.profile_id)
        # Reopening the store uses persisted IDs and state.
        reopened = ProfileStore(self.manager, self.path)
        self.assertEqual(reopened.list_profiles(), [first, second])
        result = reopened.apply(first.profile_id)
        self.assertEqual((result.enabled, result.disabled), (1, 1))
        self.assertEqual(self.files(), original)
        reopened.apply(second.profile_id)
        self.assertTrue((self.addons / "pak01_dir.vpk.off").exists())
        self.assertTrue((self.addons / "pak02_dir.vpk").exists())

    def test_unknown_new_mod_disabled_and_missing_reported_no_reinstall(self):
        old = self.put("pak01_dir.vpk", b"old")
        self.put("pak02_dir.vpk.off", b"off")
        profile = self.store.create("Набор")
        old.unlink()  # simulate external uninstallation by user
        self.put("pak03_dir.vpk", b"new")
        plan = self.store.plan_apply(profile.profile_id)
        self.assertEqual(len(plan.missing), 1)
        self.assertTrue(plan.missing[0].enabled)
        self.assertEqual(plan.outside_profile, ("pak03_dir.vpk",))
        result = self.store.apply(profile.profile_id, expected=plan)
        self.assertEqual(result.disabled, 2)
        self.assertFalse(old.exists())
        self.assertEqual((self.addons / "pak03_dir.vpk.off").read_bytes(), b"new")

    def test_local_identity_ignores_slot_and_extension(self):
        path = self.put("pak01_dir.vpk", b"same-mod")
        self.put("pak01_000.vpk", b"chunk-data")
        profile = self.store.create("Локальная сборка")
        path.rename(self.addons / "pak17_dir.vpk.off")
        (self.addons / "pak01_000.vpk").rename(self.addons / "pak17_000.vpk.off")
        result = self.store.apply(profile.profile_id)
        self.assertEqual(result.missing, ())
        self.assertEqual((self.addons / "pak17_dir.vpk").read_bytes(), b"same-mod")
        self.assertEqual((self.addons / "pak17_000.vpk").read_bytes(), b"chunk-data")

    def test_catalog_id_survives_slot_and_content_change(self):
        self.put("pak01_dir.vpk", b"version1")
        self.manager._save_db({"pak01_dir.vpk": {"mod_id": 125, "model": "Mod", "mod_name": "A"}})
        profile = self.store.create("Игровой")
        (self.addons / "pak01_dir.vpk").rename(self.addons / "pak09_dir.vpk.off")
        (self.addons / "pak09_dir.vpk.off").write_bytes(b"version2")
        self.manager._save_db({"pak09_dir.vpk": {"mod_id": 125, "model": "Mod", "mod_name": "A"}})
        result = self.store.apply(profile.profile_id)
        self.assertEqual(result.missing, ())
        self.assertEqual((self.addons / "pak09_dir.vpk").read_bytes(), b"version2")

    def test_catalog_profile_matches_manually_renamed_identical_files(self):
        self.put("pak01_dir.vpk", b"vpk")
        self.put("pak01_000.vpk", b"chunk")
        self.manager._save_db({"pak01_dir.vpk": {"mod_id": 125, "model": "Mod", "mod_name": "A"}})
        profile = self.store.create("Игра")
        # No metadata update: user moved both VPK parts directly.
        (self.addons / "pak01_dir.vpk").rename(self.addons / "pak77_dir.vpk.off")
        (self.addons / "pak01_000.vpk").rename(self.addons / "pak77_000.vpk.off")
        result = self.store.apply(profile.profile_id)
        self.assertEqual(result.missing, ())
        self.assertEqual(result.outside_profile, ())
        self.assertTrue((self.addons / "pak77_dir.vpk").exists())
        self.assertTrue((self.addons / "pak77_000.vpk").exists())

    def test_profiles_scoped_by_normalized_game_root(self):
        self.put("pak01_dir.vpk")
        a = self.store.create("Одинаковое имя")
        self.settings.game_path = str(self.addons)  # normalized same root
        self.assertEqual(self.store.list_profiles(), [a])
        other = self.root / "OtherDeadlock"
        (other / "game" / "citadel" / "addons").mkdir(parents=True)
        self.settings.game_path = str(other)
        self.assertEqual(self.store.list_profiles(), [])
        b = self.store.create("Одинаковое имя")
        self.assertNotEqual(a.profile_id, b.profile_id)
        with self.assertRaises(ProfileError):
            self.store.apply(a.profile_id)
        self.settings.game_path = str(self.game)
        self.assertEqual(self.store.list_profiles(), [a])

    def test_rename_save_and_delete_do_not_change_files(self):
        self.put("pak01_dir.vpk")
        p = self.store.create("Один")
        with self.assertRaises(ProfileError):
            self.store.create("один")
        self.manager.set_enabled("pak01_dir.vpk", False)
        before = self.files()
        updated = self.store.save_current(p.profile_id)
        self.assertEqual(updated.enabled_count, 0)
        renamed = self.store.rename(p.profile_id, "Два")
        self.assertEqual(renamed.name, "Два")
        self.assertEqual(renamed.entries, updated.entries)
        self.store.delete(p.profile_id)
        self.assertEqual(self.store.list_profiles(), [])
        self.assertEqual(self.files(), before)

    def test_apply_blocked_while_game_or_vanilla_active(self):
        self.put("pak01_dir.vpk")
        p = self.store.create("Игра")
        self.running.return_value = True
        with self.assertRaises(ProfileError):
            self.store.apply(p.profile_id)
        self.running.return_value = False
        self.manager.disable_for_vanilla()
        with self.assertRaises(ProfileError):
            self.store.apply(p.profile_id)
        self.assertFalse(self.addons.exists())

    def test_failed_rename_rolls_all_files_back(self):
        self.put("pak01_dir.vpk", b"a")
        self.put("pak02_dir.vpk", b"b")
        profile = self.store.create("Оба")
        self.manager.set_enabled("pak01_dir.vpk", False)
        self.manager.set_enabled("pak02_dir.vpk", False)
        before = self.files()
        original_rename = Path.rename

        def fail_second(src, dest):
            if src.name == "pak02_dir.vpk.off" and Path(dest).name == "pak02_dir.vpk":
                raise OSError("file locked")
            return original_rename(src, dest)

        with mock.patch.object(Path, "rename", fail_second):
            with self.assertRaisesRegex(ProfileError, "состояние восстановлено"):
                self.store.apply(profile.profile_id)
        self.assertEqual(self.files(), before)

    def test_collision_preflight_does_not_overwrite_existing_copy(self):
        self.put("pak01_dir.vpk", b"a")
        profile = self.store.create("Один")
        self.put("pak01_dir.vpk.off", b"b")
        before = self.files()
        with self.assertRaises(ProfileError):
            self.store.apply(profile.profile_id)
        self.assertEqual(self.files(), before)

    def test_corrupt_storage_is_not_overwritten(self):
        self.path.write_text("invalid json")
        with self.assertRaises(ProfileError):
            self.store.create("profile")
        self.assertEqual(self.path.read_text(), "invalid json")

    def test_partial_vpk_snapshot_not_silently_discarded(self):
        self.put("pak01_dir.vpk", b"a")
        self.put("pak01_000.vpk.off", b"b")
        before = self.files()
        with self.assertRaisesRegex(ProfileError, "не все части"):
            self.store.create("Неполный")
        self.assertEqual(self.files(), before)
        self.assertFalse(self.path.exists())

    def test_changed_plan_must_be_confirmed_again(self):
        self.put("pak01_dir.vpk")
        p = self.store.create("Игра")
        plan = self.store.plan_apply(p.profile_id)
        self.put("pak02_dir.vpk", b"other")
        before = self.files()
        with self.assertRaisesRegex(ProfileError, "изменился"):
            self.store.apply(p.profile_id, expected=plan)
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
