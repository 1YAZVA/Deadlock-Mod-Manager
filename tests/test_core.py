# -*- coding: utf-8 -*-
"""Тесты ядра: разбор ссылок, установка .vpk/.zip, Vanilla, настройки."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from dlmm.api.gamebanana import (
    first_image_url,
    parse_mmdl_model,
    parse_mmdl_url,
    safe_filename,
)
from dlmm.config import Settings
from dlmm.core.collection import (
    CollectionItem,
    encode_collection,
    encode_collection_link,
    items_from_installed,
    parse_collection,
    parse_collection_link,
)
from dlmm.core.mods import InstalledMod, ModError, ModManager


class AppDataMixin(unittest.TestCase):
    """Подменяет %APPDATA% на временный каталог, чтобы не трогать реальные данные."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dlmm_test_")
        self.root = Path(self._tmp.name)
        self._old_env = {key: os.environ.get(key) for key in ("APPDATA", "XDG_CONFIG_HOME")}
        for key in self._old_env:
            os.environ[key] = str(self.root / "appdata")

    def tearDown(self) -> None:
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def make_game(self) -> Settings:
        settings = Settings()
        settings.game_path = str(self.root / "Citadel")
        (Path(settings.game_path) / "game" / "citadel").mkdir(parents=True)
        return settings


class UrlParsingTests(unittest.TestCase):
    def test_variants(self) -> None:
        self.assertEqual(
            parse_mmdl_url(
                "deadlock-mod-manager:https://gamebanana.com/mmdl/1914510,Mod,711092"
            ),
            (1914510, 711092),
        )
        self.assertEqual(
            parse_mmdl_url("https://gamebanana.com/mmdl/1914510,Mod,711092"),
            (1914510, 711092),
        )
        self.assertEqual(
            parse_mmdl_url("gamebanana.com/mmdl/1914510"), (1914510, None)
        )
        self.assertEqual(
            parse_mmdl_url("deadlock-mod-manager://https://gamebanana.com/mmdl/5,Mod,9"),
            (5, 9),
        )

    def test_rejects_other_urls(self) -> None:
        self.assertIsNone(parse_mmdl_url("https://example.com/mmdl/1"))
        self.assertIsNone(parse_mmdl_url(""))
        self.assertIsNone(parse_mmdl_url(None))

    def test_mmdl_model_selects_sound_profile(self) -> None:
        self.assertEqual(
            parse_mmdl_model("https://gamebanana.com/mmdl/1,Sound,96637"),
            "Sound",
        )
        self.assertEqual(
            parse_mmdl_model("deadlock-mod-manager://https://gamebanana.com/mmdl/5,Mod,9"),
            "Mod",
        )
        self.assertEqual(parse_mmdl_model("gamebanana.com/mmdl/1"), "Mod")

    def test_safe_filename(self) -> None:
        self.assertEqual(safe_filename("../a/b:c?.zip"), "b_c_.zip")
        self.assertEqual(safe_filename("", "fallback.vpk"), "fallback.vpk")
        self.assertEqual(safe_filename("..", "fallback.vpk"), "fallback.vpk")

    def test_first_image_url(self) -> None:
        media = {
            "_aImages": [
                {
                    "_sBaseUrl": "https://images.gamebanana.com/img/ss/mods/",
                    "_sFile530": "530-90_x.jpg",
                }
            ]
        }
        self.assertEqual(
            first_image_url(media),
            "https://images.gamebanana.com/img/ss/mods/530-90_x.jpg",
        )
        self.assertEqual(first_image_url(None), "")


class CollectionTests(unittest.TestCase):
    """Сборка модов: текст/ссылка туда-обратно и терпимый разбор."""

    def _items(self) -> list[CollectionItem]:
        return [
            CollectionItem(
                mod_id=599927,
                model="Mod",
                file_id=1854983,
                name="Yamato redesign | NEW",
                author="Kirill Senzu",
                category="Skins",
            ),
            CollectionItem(
                mod_id=85733,
                model="Sound",
                name="Maroon 5\nAnimals",
                category="Аудио",
            ),
        ]

    def test_text_roundtrip(self) -> None:
        text = encode_collection(self._items())
        parsed = parse_collection(text)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].mod_id, 599927)
        self.assertEqual(parsed[0].file_id, 1854983)
        self.assertEqual(parsed[0].name, "Yamato redesign / NEW")
        self.assertEqual(parsed[1].model, "Sound")
        self.assertEqual(parsed[1].name, "Maroon 5 Animals")
        self.assertIsNone(parsed[1].file_id)

    def test_link_roundtrip(self) -> None:
        link = encode_collection_link(self._items())
        self.assertTrue(link.startswith("deadlock-mod-manager://collection/"))
        parsed = parse_collection_link(link)
        self.assertEqual([item.key for item in parsed], [
            ("mod", 599927),
            ("sound", 85733),
        ])
        self.assertEqual(parsed[0].file_id, 1854983)

    def test_parse_links_and_noise(self) -> None:
        text = (
            "Смотри мою сборку:\n"
            "https://gamebanana.com/mods/111\n"
            "https://gamebanana.com/sounds/222\n"
            "# комментарий\n"
            "111\n"
        )
        parsed = parse_collection(text)
        self.assertEqual([(item.model, item.mod_id) for item in parsed], [
            ("Mod", 111),
            ("Sound", 222),
        ])

    def test_broken_link_is_ignored(self) -> None:
        self.assertEqual(
            parse_collection("deadlock-mod-manager://collection/not-base64"),
            [],
        )
        self.assertEqual(parse_collection_link("https://example.com"), [])

    def test_items_from_installed_deduplicates(self) -> None:
        mods = [
            InstalledMod(
                file_name="pak01_dir.vpk",
                path=Path("pak01_dir.vpk"),
                size=1,
                enabled=True,
                mod_id=1,
                mod_name="A",
                model="mod",
                category="Skins",
                file_id=10,
            ),
            InstalledMod(
                file_name="pak02_dir.vpk",
                path=Path("pak02_dir.vpk"),
                size=1,
                enabled=True,
                mod_id=1,
                mod_name="A",
                model="Mod",
                file_id=10,
            ),
            InstalledMod(
                file_name="pak03_dir.vpk",
                path=Path("pak03_dir.vpk"),
                size=1,
                enabled=True,
                mod_name="Без id",
            ),
        ]
        items = items_from_installed(mods)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].model, "Mod")
        self.assertEqual(items[0].file_id, 10)


class ModManagerTests(AppDataMixin):
    def test_addons_path_is_normalized(self) -> None:
        settings = self.make_game()
        addons = Path(settings.game_path) / "game" / "citadel" / "addons"
        addons.mkdir(parents=True)
        settings.game_path = str(addons)
        manager = ModManager(settings)
        source = self.root / "pak02_dir.vpk"
        source.write_bytes(b"vpk-data")

        installed = manager.install_vpk(source, {"mod_id": 2})
        self.assertEqual(installed.path, addons / "pak02_dir.vpk")
        self.assertTrue(installed.path.exists())

    def test_install_disable_enable_delete(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        source = self.root / "pak01_dir.vpk"
        source.write_bytes(b"vpk-data")

        installed = manager.install_vpk(source, {"mod_id": 42, "author": "tester"})
        self.assertEqual(installed.file_name, "pak01_dir.vpk")
        self.assertTrue(manager.is_installed(42))

        mods = manager.list_installed()
        self.assertEqual(len(mods), 1)
        self.assertTrue(mods[0].enabled)
        self.assertEqual(mods[0].mod_id, 42)

        manager.set_enabled("pak01_dir.vpk", False)
        mods = manager.list_installed()
        self.assertFalse(mods[0].enabled)
        self.assertTrue(mods[0].path.name.endswith(".off"))

        manager.set_enabled("pak01_dir.vpk", True)
        self.assertTrue(manager.list_installed()[0].enabled)

        manager.delete("pak01_dir.vpk")
        self.assertEqual(manager.list_installed(), [])

    def test_preview_url_is_stored_and_updated(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        source = self.root / "pak02_dir.vpk"
        source.write_bytes(b"vpk-data")

        manager.install_vpk(
            source, {"mod_id": 7, "preview_url": "https://x/preview.jpg"}
        )
        mod = manager.list_installed()[0]
        self.assertEqual(mod.preview_url, "https://x/preview.jpg")

        manager.set_preview_url("pak02_dir.vpk", "https://y/preview.jpg")
        self.assertEqual(
            manager.list_installed()[0].preview_url, "https://y/preview.jpg"
        )

    def test_zip_with_multipart_vpk_is_one_mod(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "mod.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("folder/pak07_dir.vpk", b"dir")
            zf.writestr("folder/pak07_000.vpk", b"chunk")

        installed = manager.install_download(archive, {"mod_id": 7})
        self.assertEqual(len(installed), 1)
        self.assertEqual(installed[0].file_name, "pak07_dir.vpk")
        mods = manager.list_installed()
        self.assertEqual([m.file_name for m in mods], ["pak07_dir.vpk"])
        # Части набора лежат рядом с dir-файлом.
        addons = manager.addons_dir
        self.assertTrue((addons / "pak07_000.vpk").exists())

        manager.delete("pak07_dir.vpk")
        self.assertEqual(manager.list_installed(), [])

    def test_noncanonical_name_becomes_paknn(self) -> None:
        """Игра игнорирует имена вроде yamato.vpk — ставим их как pakNN_dir.vpk."""
        settings = self.make_game()
        manager = ModManager(settings)
        source = self.root / "yamato.vpk"
        source.write_bytes(b"vpk-data")

        installed = manager.install_vpk(source, {"mod_id": 1})
        self.assertEqual(installed.file_name, "pak01_dir.vpk")
        self.assertTrue((manager.addons_dir / "pak01_dir.vpk").exists())
        self.assertFalse((manager.addons_dir / "yamato.vpk").exists())
        self.assertEqual(manager.list_installed()[0].file_name, "pak01_dir.vpk")

    def test_repair_names_renames_existing_files(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        addons = manager.addons_dir
        addons.mkdir(parents=True)
        (addons / "cool_skin.vpk").write_bytes(b"a")
        (addons / "yamato.vpk").write_bytes(b"b")
        (addons / "pak1_dir.vpk").write_bytes(b"c")  # одна цифра — тоже неверно

        self.assertTrue(manager.has_noncanonical_slots())
        renamed = manager.normalize_slots()
        self.assertEqual(len(renamed), 3)
        self.assertFalse(manager.has_noncanonical_slots())
        names = sorted(m.file_name for m in manager.list_installed())
        self.assertEqual(names, ["pak01_dir.vpk", "pak02_dir.vpk", "pak03_dir.vpk"])

    def test_multi_set_archive_is_one_installed_mod(self) -> None:
        """Один мод из pak03_dir + pak06_dir — одна строка, а не два мода."""
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "glorpy.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("pak03_dir.vpk", b"viscous")
            zf.writestr("pak03_000.vpk", b"chunk")
            zf.writestr("pak06_dir.vpk", b"soul")
        installed = manager.install_download(
            archive, {"mod_id": 55, "file_id": 9, "mod_name": "Glorpy"}
        )
        self.assertEqual(len(installed), 2)

        mods = manager.list_installed()
        self.assertEqual(len(mods), 1)
        self.assertEqual(mods[0].mod_name, "Glorpy")
        self.assertEqual(mods[0].file_names, ["pak03_dir.vpk", "pak06_dir.vpk"])
        self.assertTrue(mods[0].enabled)

        for name in mods[0].file_names:
            manager.delete(name)
        self.assertEqual(manager.list_installed(), [])

    def test_zip_without_vpk_raises(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "bad.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("readme.txt", "no mods here")
        with self.assertRaises(ModError):
            manager.install_download(archive, {})

    def test_zip_detected_by_magic_not_extension(self) -> None:
        """Ссылка «на файл» с GameBanana отдаёт zip без правильного расширения."""
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "gamebanana_1.vpk"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("pak01_dir.vpk", b"vpk-inside-zip")
        installed = manager.install_download(archive, {"mod_id": 5})
        self.assertEqual([item.file_name for item in installed], ["pak01_dir.vpk"])

    def test_broken_archive_reports_error(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "mod.rar"
        archive.write_bytes(b"not really rar")
        with self.assertRaises(ModError) as ctx:
            manager.install_download(archive, {})
        self.assertIn("распаковать", str(ctx.exception).lower())

    def test_tar_archive_is_installed(self) -> None:
        from dlmm.core.mods import _archive_tools

        if not _archive_tools(self.root / "x.tar"):
            self.skipTest("нет доступного архиватора")
        import tarfile

        settings = self.make_game()
        manager = ModManager(settings)
        vpk = self.root / "pak99_dir.vpk"
        vpk.write_bytes(b"vpk-in-tar")
        archive = self.root / "mod.tar"
        with tarfile.open(archive, "w") as tf:
            tf.add(vpk, arcname="sub/pak99_dir.vpk")
        installed = manager.install_download(archive, {"mod_id": 99})
        self.assertEqual([item.file_name for item in installed], ["pak99_dir.vpk"])

    def test_multipart_toggle_and_stale_chunks(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        first = self.root / "first.zip"
        with zipfile.ZipFile(first, "w") as zf:
            zf.writestr("pak07_dir.vpk", b"dir")
            zf.writestr("pak07_000.vpk", b"chunk0")
            zf.writestr("pak07_001.vpk", b"chunk1")
        manager.install_download(first, {"mod_id": 7})

        # Отключение переименовывает и части, иначе они станут «отдельными модами».
        manager.set_enabled("pak07_dir.vpk", False)
        mods = manager.list_installed()
        self.assertEqual(len(mods), 1)
        self.assertFalse(mods[0].enabled)
        addons = manager.addons_dir
        self.assertTrue((addons / "pak07_001.vpk.off").exists())

        manager.set_enabled("pak07_dir.vpk", True)
        self.assertTrue((addons / "pak07_001.vpk").exists())

        # Новая версия с меньшим числом частей не должна оставлять хвост.
        second = self.root / "second.zip"
        with zipfile.ZipFile(second, "w") as zf:
            zf.writestr("pak07_dir.vpk", b"dir2")
            zf.writestr("pak07_000.vpk", b"chunk0-new")
        manager.install_download(second, {"mod_id": 7})
        self.assertFalse((addons / "pak07_001.vpk").exists())
        self.assertEqual(len(manager.list_installed()), 1)

    def test_same_filename_gets_free_slot_instead_of_conflict(self) -> None:
        """Два мода с именем pak09 не конфликтуют: второй получает свой слот."""
        settings = self.make_game()
        manager = ModManager(settings)
        source = self.root / "pak09_dir.vpk"
        source.write_bytes(b"mod-a")
        manager.install_vpk(source, {"mod_id": 1, "mod_name": "A"})

        source.write_bytes(b"mod-b")
        installed_b = manager.install_vpk(source, {"mod_id": 2, "mod_name": "B"})
        self.assertEqual(installed_b.file_name, "pak01_dir.vpk")
        names = sorted(m.file_name for m in manager.list_installed())
        self.assertEqual(names, ["pak01_dir.vpk", "pak09_dir.vpk"])

        # Обновление того же мода сохраняет его слот, а не создаёт третий.
        manager.install_vpk(source, {"mod_id": 1, "mod_name": "A"})
        names = sorted(m.file_name for m in manager.list_installed())
        self.assertEqual(names, ["pak01_dir.vpk", "pak09_dir.vpk"])

    def test_update_same_mod_keeps_slot_with_different_source_name(self) -> None:
        """Новая версия мода в другом pakNN не создаёт вторую копию."""
        settings = self.make_game()
        manager = ModManager(settings)
        first = self.root / "pak09_dir.vpk"
        first.write_bytes(b"v1")
        manager.install_vpk(first, {"mod_id": 1, "mod_name": "A"})

        update = self.root / "pak05_dir.vpk"
        update.write_bytes(b"v2")
        installed = manager.install_vpk(update, {"mod_id": 1, "mod_name": "A"})
        self.assertEqual(installed.file_name, "pak09_dir.vpk")
        self.assertEqual(
            [m.file_name for m in manager.list_installed()], ["pak09_dir.vpk"]
        )

    def test_update_multiset_mod_removes_stale_sets(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        old = self.root / "old.zip"
        with zipfile.ZipFile(old, "w") as zf:
            zf.writestr("pak03_dir.vpk", b"a")
            zf.writestr("pak06_dir.vpk", b"b")
        manager.install_download(old, {"mod_id": 55, "mod_name": "Glorpy"})
        self.assertEqual(len(manager.list_installed()[0].file_names), 2)

        new = self.root / "new.zip"
        with zipfile.ZipFile(new, "w") as zf:
            zf.writestr("pak07_dir.vpk", b"c")
        manager.install_download(new, {"mod_id": 55, "mod_name": "Glorpy"})
        mods = manager.list_installed()
        self.assertEqual(len(mods), 1)
        self.assertEqual(mods[0].file_names, ["pak03_dir.vpk"])

    def test_single_vpk_with_chunks_is_one_set(self) -> None:
        """cool.vpk + cool_000.vpk — один набор, а не два мода."""
        settings = self.make_game()
        manager = ModManager(settings)
        archive = self.root / "cool.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("cool.vpk", b"dir")
            zf.writestr("cool_000.vpk", b"chunk")

        installed = manager.install_download(archive, {"mod_id": 3})
        self.assertEqual(len(installed), 1)
        addons = manager.addons_dir
        self.assertTrue((addons / "pak01_dir.vpk").exists())
        self.assertTrue((addons / "pak01_000.vpk").exists())

    def test_ninety_nine_mod_limit(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        addons = manager.addons_dir
        addons.mkdir(parents=True)
        for slot in range(1, 100):
            (addons / f"pak{slot:02d}_dir.vpk").write_bytes(b"x")

        source = self.root / "new_mod.vpk"
        source.write_bytes(b"new")
        with self.assertRaises(ModError) as ctx:
            manager.install_vpk(source, {"mod_id": 100})
        self.assertIn("99", str(ctx.exception))

    def test_vanilla_roundtrip(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        for name in ("pak01_dir.vpk", "pak02_dir.vpk"):
            (self.root / name).write_bytes(b"x")
            manager.install_vpk(self.root / name)
        manager.set_enabled("pak02_dir.vpk", False)

        moved = manager.disable_for_vanilla()
        self.assertEqual(moved, 2)
        self.assertTrue(manager.is_vanilla_active())
        self.assertFalse(manager.addons_dir.exists())

        self.assertTrue(manager.restore_after_vanilla())
        self.assertFalse(manager.is_vanilla_active())
        self.assertEqual(len(manager.list_installed()), 2)

    def test_restore_merges_recreated_addons(self) -> None:
        settings = self.make_game()
        manager = ModManager(settings)
        (self.root / "pak01_dir.vpk").write_bytes(b"x")
        manager.install_vpk(self.root / "pak01_dir.vpk")
        manager.disable_for_vanilla()

        # Игра пересоздала addons и положила туда файл с тем же именем.
        manager.addons_dir.mkdir(parents=True)
        (manager.addons_dir / "pak01_dir.vpk").write_bytes(b"other")

        self.assertTrue(manager.restore_after_vanilla())
        self.assertFalse(manager.is_vanilla_active())
        names = {p.name for p in manager.addons_dir.iterdir()}
        self.assertIn("pak01_dir.vpk", names)
        self.assertIn("pak02_dir.vpk", names)
        self.assertEqual((manager.addons_dir / "pak01_dir.vpk").read_bytes(), b"other")
        self.assertEqual((manager.addons_dir / "pak02_dir.vpk").read_bytes(), b"x")


class SettingsTests(AppDataMixin):
    def test_bad_config_is_sanitized(self) -> None:
        from dlmm.config import config_path

        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "per_page": 999,
                    "vanilla_watch_timeout": -5,
                    "window_size": "broken",
                    "minimize_to_tray": "yes",
                    "check_updates": "yes",
                    "game_path": 123,
                    "favorites": [
                        {"mod_id": 7, "name": "ok"},
                        {"mod_id": "7", "name": "duplicate"},
                        {"mod_id": "bad"},
                        "not-a-dict",
                    ],
                }
            ),
            encoding="utf-8",
        )
        settings = Settings.load()
        self.assertEqual(settings.per_page, 48)
        self.assertEqual(settings.vanilla_watch_timeout, 30)
        self.assertEqual(settings.window_size, [1180, 760])
        self.assertTrue(settings.minimize_to_tray)
        self.assertTrue(settings.check_updates)
        self.assertEqual(settings.game_path, "")
        self.assertEqual(len(settings.favorites), 1)
        self.assertEqual(settings.favorites[0]["mod_id"], 7)

    def test_roundtrip(self) -> None:
        settings = Settings()
        settings.game_path = "C:/Games/Citadel"
        settings.per_page = 7
        settings.window_size = [1200, 800]
        settings.check_updates = False
        settings.favorites = [
            {"mod_id": 5, "name": "Favorite", "preview_url": "https://x/p.jpg"}
        ]
        settings.save()
        loaded = Settings.load()
        self.assertEqual(loaded.game_path, "C:/Games/Citadel")
        self.assertEqual(loaded.per_page, 7)
        self.assertEqual(loaded.window_size, [1200, 800])
        self.assertFalse(loaded.check_updates)
        self.assertEqual(loaded.favorites[0]["mod_id"], 5)


class ModRecordSnapshotTests(unittest.TestCase):
    def test_record_roundtrip_for_favorites(self) -> None:
        from dlmm.api.gamebanana import ModRecord, record_from_dict, record_to_dict
        from dlmm.api.gamebanana import ModRecord as _Record

        record = _Record(
            mod_id=42,
            name="G-Man",
            author="tester",
            category="Skins",
            subcategory="Doorman",
            version="2.2",
            likes=10,
            views=20,
            preview_url="https://x/p.jpg",
            tags=("a", "b"),
        )
        data = record_to_dict(record)
        restored = record_from_dict(data)
        self.assertIsInstance(restored, ModRecord)
        self.assertEqual(restored, record)

        self.assertIsNone(record_from_dict({"mod_id": "bad"}))
        self.assertIsNone(record_from_dict("not a dict"))


class SteamPathTests(AppDataMixin):
    def test_is_game_dir(self) -> None:
        from dlmm.core.steam import is_game_dir, normalize_game_dir

        settings = self.make_game()
        root = Path(settings.game_path)
        self.assertTrue(is_game_dir(root))
        self.assertFalse(is_game_dir(self.root / "nope"))

        addons = root / "game" / "citadel" / "addons"
        addons.mkdir(parents=True)
        self.assertTrue(is_game_dir(addons))
        self.assertEqual(normalize_game_dir(addons), root)

        inner = root / "game" / "citadel"
        self.assertTrue(is_game_dir(inner))
        self.assertEqual(normalize_game_dir(inner), root)

    def _library(self, folder: str) -> tuple[Path, Path]:
        lib = self.root / "steam"
        steamapps = lib / "steamapps"
        game = steamapps / "common" / folder
        (game / "game" / "citadel").mkdir(parents=True)
        return lib, game

    def test_find_game_dir_uses_manifest_installdir(self) -> None:
        from dlmm.core import steam as steam_mod

        lib, game = self._library("Deadlock")
        (lib / "steamapps" / "appmanifest_1422450.acf").write_text(
            '"AppState"\n{\n\t"installdir"\t\t"Deadlock"\n}\n',
            encoding="utf-8",
        )
        with mock.patch.object(steam_mod, "find_steam_path", return_value=lib):
            self.assertEqual(steam_mod.find_game_dir(), game)

    def test_find_game_dir_manifest_custom_folder(self) -> None:
        from dlmm.core import steam as steam_mod

        lib, game = self._library("DeadlockCN")
        (lib / "steamapps" / "appmanifest_1422450.acf").write_text(
            '"AppState"\n{\n\t"installdir"\t\t"DeadlockCN"\n}\n',
            encoding="utf-8",
        )
        with mock.patch.object(steam_mod, "find_steam_path", return_value=lib):
            self.assertEqual(steam_mod.find_game_dir(), game)

    def test_find_game_dir_falls_back_to_legacy_citadel(self) -> None:
        from dlmm.core import steam as steam_mod

        lib, game = self._library("Citadel")
        with mock.patch.object(steam_mod, "find_steam_path", return_value=lib):
            self.assertEqual(steam_mod.find_game_dir(), game)

    def test_find_game_dir_scans_renamed_folder(self) -> None:
        from dlmm.core import steam as steam_mod

        lib, game = self._library("MyDeadlockCopy")
        with mock.patch.object(steam_mod, "find_steam_path", return_value=lib):
            self.assertEqual(steam_mod.find_game_dir(), game)


class GameInfoTests(AppDataMixin):
    """gameinfo.gi: включение папки addons после обновлений игры."""

    VANILLA = (
        "FileSystem\n"
        "{\n"
        "\t\tSearchPaths\n"
        "\t\t{\n"
        "\t\t\t// language comment\n"
        "\t\t\tGame_UILanguage\t\tcitadel_*LANGUAGE*\n"
        "\t\t\tGame_LowViolence\tcitadel_lv\n"
        "\t\t\tGame\t\t\t\tcitadel\n"
        "\t\t\tGame\t\t\t\tcore\n"
        "\t\t}\n"
        "}\n"
    )

    def make_gameinfo(self, text: str, newline: str = "\n") -> Path:
        settings = self.make_game()
        path = Path(settings.game_path) / "game" / "citadel" / "gameinfo.gi"
        path.write_text(text.replace("\n", newline), encoding="utf-8", newline="")
        return path

    def test_adds_addons_and_mod_write_lines(self) -> None:
        from dlmm.core import gameinfo

        path = self.make_gameinfo(self.VANILLA)
        game = path.parent.parent.parent
        self.assertIs(gameinfo.addons_path_present(game), False)

        self.assertTrue(gameinfo.ensure_addons_path(game))
        text = path.read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        addons = lines.index("Game\t\t\t\tcitadel/addons")
        citadel = lines.index("Game\t\t\t\tcitadel")
        core = lines.index("Game\t\t\t\tcore")
        self.assertLess(addons, citadel)
        self.assertLess(citadel, core)
        self.assertIn("Mod\t\t\t\tcitadel", lines)
        self.assertIn("Write\t\t\t\tcitadel", lines)
        self.assertIn("Mod\t\t\t\tcore", lines)
        self.assertIn("Write\t\t\t\tcore", lines)
        # Комментарий и исходные строки не потерялись.
        self.assertIn("// language comment", text)
        self.assertIs(gameinfo.addons_path_present(game), True)
        # Идемпотентность: повторный вызов ничего не пишет.
        self.assertFalse(gameinfo.ensure_addons_path(game))

    def test_preserves_crlf_and_makes_backup(self) -> None:
        from dlmm.core import gameinfo

        path = self.make_gameinfo(self.VANILLA, newline="\r\n")
        game = path.parent.parent.parent
        gameinfo.ensure_addons_path(game)
        data = path.read_bytes()
        self.assertIn(b"citadel/addons", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertTrue(path.with_name(path.name + ".dlmm.bak").exists())

    def test_missing_search_paths_raises(self) -> None:
        from dlmm.core import gameinfo

        path = self.make_gameinfo("FileSystem\n{\n}\n")
        game = path.parent.parent.parent
        with self.assertRaises(gameinfo.GameInfoError):
            gameinfo.ensure_addons_path(game)

    def test_missing_gameinfo_returns_none(self) -> None:
        from dlmm.core import gameinfo

        settings = self.make_game()
        self.assertIsNone(gameinfo.addons_path_present(settings.game_path))

    def test_mod_manager_wrapper(self) -> None:
        settings = self.make_game()
        path = Path(settings.game_path) / "game" / "citadel" / "gameinfo.gi"
        path.write_text(self.VANILLA, encoding="utf-8")
        manager = ModManager(settings)
        self.assertFalse(manager.mods_search_path_enabled())
        self.assertTrue(manager.ensure_mods_search_path())
        self.assertTrue(manager.mods_search_path_enabled())


class CatalogApiTests(unittest.TestCase):
    """Серверные фильтры каталога (Mod/Index) и категории/герои."""

    @staticmethod
    def _record() -> dict:
        return {
            "_idRow": 42,
            "_sName": "Seven test skin",
            "_sModelName": "Mod",
            "_sVersion": "1.2",
            "_aSubmitter": {"_sName": "Tester"},
            "_aRootCategory": {"_sName": "Skins"},
            "_aSubCategory": {"_sName": "Seven"},
            "_nLikeCount": 7,
            "_nViewCount": 70,
            "_nPostCount": 3,
            "_tsDateAdded": 100,
            "_tsDateModified": 200,
            "_sProfileUrl": "https://gamebanana.com/mods/42",
            "_aPreviewMedia": {"_aImages": []},
        }

    def test_list_mods_passes_sort_and_category(self) -> None:
        from dlmm.api.gamebanana import GameBananaClient

        client = GameBananaClient()
        calls: list[tuple[str, dict]] = []

        def fake_get(path: str, params: dict | None = None):
            calls.append((path, params or {}))
            return {
                "_aMetadata": {"_nRecordCount": 90},
                "_aRecords": [self._record()],
            }

        client._get_data = fake_get  # type: ignore[method-assign]
        records, total = client.list_mods(
            3, 24, sort="Generic_Newest", category_id=33322
        )

        self.assertEqual(total, 90)
        self.assertEqual(calls[0][0], "/Mod/Index")
        params = calls[0][1]
        self.assertEqual(params["_nPage"], 3)
        self.assertEqual(params["_nPerpage"], 24)
        self.assertEqual(params["_sSort"], "Generic_Newest")
        self.assertEqual(params["_aFilters[Generic_Game]"], 20948)
        self.assertEqual(params["_aFilters[Generic_Category]"], 33322)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.mod_id, 42)
        self.assertEqual(record.subcategory, "Seven")
        self.assertEqual(record.comments, 3)
        self.assertEqual(record.date_modified, 200)

    def test_list_mods_without_category_has_no_filter(self) -> None:
        from dlmm.api.gamebanana import GameBananaClient

        client = GameBananaClient()
        captured: dict = {}

        def fake_get(path: str, params: dict | None = None):
            captured.update(params or {})
            return {"_aMetadata": {"_nRecordCount": 0}, "_aRecords": []}

        client._get_data = fake_get  # type: ignore[method-assign]
        client.list_mods(1, 999)
        self.assertNotIn("_aFilters[Generic_Category]", captured)
        self.assertEqual(captured["_nPerpage"], 48)  # защитный верхний предел

    def test_list_sounds_uses_sound_section_and_audio_category(self) -> None:
        from dlmm.api.gamebanana import GameBananaClient

        client = GameBananaClient()
        calls: list[tuple[str, dict]] = []

        def fake_get(path: str, params: dict | None = None):
            calls.append((path, params or {}))
            return {
                "_aMetadata": {"_nRecordCount": 5734},
                "_aRecords": [
                    {
                        "_idRow": 82861,
                        "_sName": "NEW DOORMAN GUN SOUND",
                        "_sModelName": "Sound",
                        "_aSubmitter": {"_sName": "Tester"},
                        "_aRootCategory": {"_sName": "Other/Misc"},
                        "_nLikeCount": 4,
                        "_tsDateAdded": 100,
                        "_sProfileUrl": "https://gamebanana.com/sounds/82861",
                    }
                ],
            }

        client._get_data = fake_get  # type: ignore[method-assign]
        records, total = client.list_sounds(2, 24)

        self.assertEqual(total, 5734)
        self.assertEqual(calls[0][0], "/Sound/Index")
        self.assertEqual(calls[0][1]["_aFilters[Generic_Game]"], 20948)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.model, "Sound")
        self.assertEqual(record.category, "Аудио")
        self.assertEqual(record.subcategory, "Other/Misc")

    def test_sound_profile_parses_files(self) -> None:
        from dlmm.api.gamebanana import GameBananaClient

        client = GameBananaClient()
        captured: dict = {}

        def fake_get(path: str, params: dict | None = None):
            captured["path"] = path
            return {
                "_sModelName": "Sound",
                "_sName": "NEW DOORMAN GUN SOUND",
                "_aSubmitter": {"_sName": "Tester"},
                "_aFiles": [
                    {
                        "_idRow": 1538917,
                        "_sFile": "pak01_dir_d3835.zip",
                        "_nFilesize": 266510,
                        "_nDownloadCount": 1353,
                        "_sDownloadUrl": "https://gamebanana.com/dl/1538917",
                        "_sMd5Checksum": "abc",
                    }
                ],
            }

        client._get_data = fake_get  # type: ignore[method-assign]
        profile = client.get_sound_profile(82861)

        self.assertEqual(captured["path"], "/Sound/82861/ProfilePage")
        self.assertEqual(profile["model"], "Sound")
        self.assertEqual(profile["name"], "NEW DOORMAN GUN SOUND")
        self.assertEqual(len(profile["files"]), 1)
        self.assertEqual(profile["files"][0].name, "pak01_dir_d3835.zip")
        self.assertEqual(profile["files"][0].md5, "abc")

    def test_subcategories_parse_ids_and_counts(self) -> None:
        from dlmm.api.gamebanana import CatalogCategory, GameBananaClient

        client = GameBananaClient()
        captured: dict = {}

        def fake_get(path: str, params: dict | None = None):
            captured["path"] = path
            captured["params"] = params or {}
            return [
                {
                    "_sName": "Seven",
                    "_sUrl": "https://gamebanana.com/mods/cats/33322",
                    "_nItemCount": 90,
                },
                {"_sName": "Broken", "_sUrl": "", "_nItemCount": 1},
            ]

        client._get_data = fake_get  # type: ignore[method-assign]
        heroes = client.get_subcategories(33295)
        self.assertEqual(captured["path"], "/ModCategory/33295/SubCategories")
        self.assertEqual(captured["params"]["_idGameRow"], 20948)
        self.assertEqual(
            heroes,
            [CatalogCategory(cat_id=33322, name="Seven", count=90)],
        )

    def test_categories_parse_root_rows(self) -> None:
        from dlmm.api.gamebanana import GameBananaClient

        client = GameBananaClient()

        def fake_get(path: str, params: dict | None = None):
            return {
                "_aModRootCategories": [
                    {"_idRow": 33295, "_sName": "Skins", "_nItemCount": 4871},
                    {"_idRow": None, "_sName": "Broken"},
                ]
            }

        client._get_data = fake_get  # type: ignore[method-assign]
        categories = client.get_categories()
        self.assertEqual(len(categories), 1)
        self.assertEqual(categories[0].cat_id, 33295)
        self.assertEqual(categories[0].count, 4871)

    def test_dark_title_colorref_is_bbggrr(self) -> None:
        from dlmm.ui.win_theme import _colorref

        self.assertEqual(_colorref("#121614"), 0x141612)
        self.assertEqual(_colorref("#c8a96a"), 0x6AA9C8)


if __name__ == "__main__":
    unittest.main()
