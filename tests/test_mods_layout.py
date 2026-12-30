# -*- coding: utf-8 -*-
"""Раскладка каталога: пересчёт колонок и отсутствие «прыгающих» карточек."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import QEventLoop, QTimer, QCoreApplication, QEvent
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover — PyQt6 не установлен
    QApplication = None  # type: ignore[assignment]


class _StubMods:
    def list_installed(self) -> list:
        return []


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class ModsLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["test-layout"])

    def setUp(self) -> None:
        from dlmm.api.gamebanana import ModRecord
        from dlmm.config import Settings
        from dlmm.ui import mods_page as page_module

        self._page_module = page_module
        self._orig_refresh = page_module.ModsPage.refresh
        self._orig_categories = page_module.ModsPage._load_categories
        # Страница не должна ходить в сеть во время теста раскладки.
        page_module.ModsPage.refresh = lambda self: None
        page_module.ModsPage._load_categories = lambda self: None

        self.page = page_module.ModsPage(Settings(), object(), _StubMods())
        self.page._settings.save = lambda: None  # не трогаем реальный config.json
        self.page.resize(900, 700)
        self.page.show()
        self.records = [
            ModRecord(mod_id=i, name=f"Mod {i}", author="author", category="Skins")
            for i in range(1, 37)
        ]

    def tearDown(self) -> None:
        self.page.shutdown()
        self.page.close()
        self.page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._page_module.ModsPage.refresh = self._orig_refresh
        self._page_module.ModsPage._load_categories = self._orig_categories

    def _wait(self, ms: int) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def test_favorite_identity_distinguishes_sound_and_mod(self):
        from dlmm.api.gamebanana import ModRecord
        mod=ModRecord(42,"Visual",model="Mod")
        sound=ModRecord(42,"Audio",model="Sound")
        self.page._on_favorite_toggled(mod,True)
        self.page._on_favorite_toggled(sound,True)
        self.assertTrue(self.page.is_favorite(mod))
        self.assertTrue(self.page.is_favorite(sound))
        self.page._settings._sanitize()
        self.assertEqual(len(self.page._settings.favorites),2)
        self.page._on_favorite_toggled(mod,False)
        self.assertFalse(self.page.is_favorite(mod))
        self.assertTrue(self.page.is_favorite(sound))

    def test_new_cards_are_laid_out_after_first_page(self) -> None:
        self.page._append_records(self.records[:24])
        self.assertEqual(self.page._grid.count(), 24)

        # Вторая страница: раньше «снимок» раскладки ссылался на тот же
        # список карточек и новые карточки не попадали в сетку.
        self.page._append_records(self.records[24:])
        self.assertEqual(self.page._grid.count(), 36)
        self.assertEqual(sum(card.isVisible() for card in self.page._cards), 36)

    def test_columns_recalculate_when_window_grows(self) -> None:
        from dlmm.ui.widgets import ModCard

        self.page._append_records(self.records)
        self._wait(120)
        narrow = self.page._layout_cols
        narrow_card = self.page._layout_card_w

        self.page.resize(1700, 900)
        self._wait(200)
        wide = self.page._layout_cols

        self.assertGreater(wide, narrow)
        self.assertGreaterEqual(wide_card := self.page._layout_card_w, ModCard.MIN_CARD_W)
        self.assertGreater(wide_card * wide, narrow_card * narrow)
        self.assertEqual(self.page._grid.count(), len(self.records))
        # Ни одна карточка не должна стать отдельным окном при перестройке.
        self.assertEqual(
            [w for w in self.app.topLevelWidgets() if isinstance(w, ModCard)], []
        )

    def test_cards_fill_viewport_width(self) -> None:
        from dlmm.ui.widgets import ModCard

        self.page._append_records(self.records)
        self._wait(120)
        width = self.page._scroll.viewport().width()
        spacing = self.page._grid.horizontalSpacing()
        cols = self.page._layout_cols
        card_w = self.page._layout_card_w
        used = cols * card_w + (cols - 1) * spacing

        # Ряд не вылезает за вьюпорт и почти полностью заполняет его.
        self.assertLessEqual(used, width)
        self.assertLessEqual(width - used, max(spacing, cols))
        self.assertGreaterEqual(card_w, ModCard.MIN_CARD_W)
        # Новые карточки крупнее прежних (236 px), обложка — заметно больше.
        self.assertGreater(card_w, 236)
        self.assertGreater(self.page._cards[0].preview.width(), 212)
        # Все карточки одной ширины, сетка без «дыр» справа.
        self.assertEqual({card.width() for card in self.page._cards}, {card_w})

    def test_autoload_requests_next_page_at_bottom(self) -> None:
        from unittest import mock

        self.page._no_more = False
        self.page._total = 100
        self.page._cards = []
        self.page._fetch = mock.Mock()
        # Контент короче вьюпорта (scrollbar max = 0) — догрузка нужна.
        self.page._autoload_if_needed()
        self.page._fetch.assert_called_once()

        # Когда всё загружено, лишних запросов нет.
        self.page._no_more = True
        self.page._fetch.reset_mock()
        self.page._autoload_if_needed()
        self.page._fetch.assert_not_called()

    def test_installed_page_shows_mod_icons(self) -> None:
        from pathlib import Path
        from types import SimpleNamespace

        from PyQt6.QtGui import QPixmap

        from dlmm.core.mods import InstalledMod
        from dlmm.ui.installed_page import InstalledPage

        url = "https://example.com/preview.jpg"

        class _StubMods:
            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="yamato.vpk",
                        path=Path("yamato.vpk"),
                        size=10,
                        enabled=True,
                        mod_name="Yamato",
                        author="tester",
                        preview_url=url,
                    ),
                    InstalledMod(
                        file_name="manual.vpk",
                        path=Path("manual.vpk"),
                        size=20,
                        enabled=False,
                        mod_name="Manual mod",
                    ),
                ]

            def mods_search_path_enabled(self) -> bool:
                return True

            def has_noncanonical_slots(self) -> bool:
                return False

            @property
            def addons_dir(self):
                return None

        page = InstalledPage(SimpleNamespace(game_path=""), _StubMods(), None)
        # Заранее «скачанная» обложка — без сети.
        page._pixmaps[url] = QPixmap(4, 4)
        page.refresh()

        first = page._cards[0].preview
        second = page._cards[1].preview
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertFalse(first.pixmap().isNull())
        # Для мода без обложки рисуется заглушка с буквой.
        self.assertFalse(second.pixmap().isNull())
        self.assertEqual(set(page._icon_items), {"yamato.vpk", "manual.vpk"})
        page.deleteLater()

    def test_installed_page_shows_grouped_mod_as_one_card(self) -> None:
        from pathlib import Path
        from types import SimpleNamespace

        from dlmm.core.mods import InstalledMod
        from dlmm.ui.installed_page import InstalledPage

        class _GroupedMods:
            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="pak03_dir.vpk",
                        path=Path("pak03_dir.vpk"),
                        size=30,
                        enabled=True,
                        mod_name="Glorpy",
                        file_names=["pak03_dir.vpk", "pak06_dir.vpk"],
                    )
                ]

            def mods_search_path_enabled(self) -> bool:
                return True

            def has_noncanonical_slots(self) -> bool:
                return False

        page = InstalledPage(SimpleNamespace(game_path=""), _GroupedMods(), None)
        page.refresh()
        self.assertEqual(len(page._cards), 1)
        self.assertIn("Всего: 1", page._count_label.text())
        self.assertIn("файлов: 2", page._cards[0].category_label.text())
        self.assertIn("pak06_dir.vpk", page._cards[0].name_label.toolTip())
        page.deleteLater()

    def test_search_hides_and_restores_cards(self) -> None:
        self.page._append_records(self.records)
        self.page._search.setText("Mod 3")
        self._wait(20)

        visible = [card for card in self.page._cards if card.isVisible()]
        expected = [
            card
            for card in self.page._cards
            if "mod 3" in card.record.name.casefold()
        ]
        self.assertEqual(visible, expected)
        self.assertEqual(self.page._grid.count(), len(expected))

        self.page._search.clear()
        self._wait(20)
        self.assertEqual(self.page._grid.count(), len(self.records))

    def test_favorite_toggle_filters_catalog(self) -> None:
        self.page._append_records(self.records[:4])
        record = self.records[0]

        self.page._on_favorite_toggled(record, True)
        self.assertIn(record.mod_id, self.page._favorite_ids())
        card = next(c for c in self.page._cards if c.record.mod_id == record.mod_id)
        self.assertTrue(card.favorite_btn.isChecked())
        self.assertIn("Избранное", self.page._fav_btn.text())

        self.page._fav_btn.setChecked(True)
        self.page._toggle_favorites()
        self.assertEqual(self.page._grid.count(), 1)
        self.assertTrue(self.page._count_label.text().startswith("Избранное: 1"))

        self.page._fav_btn.setChecked(False)
        self.page._toggle_favorites()
        self.assertEqual(self.page._grid.count(), 4)

    def test_favorite_snapshot_is_shown_without_catalog(self) -> None:
        from dlmm.api.gamebanana import record_to_dict

        record = self.records[0]
        self.page._settings.favorites = [record_to_dict(record)]
        self.page._fav_btn.setChecked(True)
        self.page._toggle_favorites()

        self.assertEqual(self.page._grid.count(), 1)
        card = self.page._fav_cards[self.page._record_key(record)]
        self.assertEqual(card.record.name, record.name)
        self.assertTrue(card.favorite_btn.isChecked())

        self.page._fav_btn.setChecked(False)
        self.page._toggle_favorites()
        self.assertEqual(self.page._grid.count(), 0)

    def test_downloads_panel_shows_progress_and_cancel(self) -> None:
        from dlmm.ui.downloads_panel import DownloadsPanel

        panel = DownloadsPanel()
        panel.start(1, "Glorpy")
        self.assertFalse(panel.isHidden())
        row = panel._rows[1]
        row._last_time -= 1.0  # чтобы строка сразу показала скорость
        panel.progress(1, 50, 100)
        self.assertEqual(row.progress.value(), 50)
        self.assertIn("из", row.status_label.text())

        cancelled: list[int] = []
        panel.cancel_requested.connect(cancelled.append)
        row.action_btn.click()
        self.assertEqual(cancelled, [1])

        panel.fail(1, "Нет связи", retry=lambda: None)
        self.assertEqual(row.action_btn.text(), "Повторить")
        panel.remove(1)
        self.assertTrue(panel.is_empty())
        panel.deleteLater()

    def test_audio_filter_loads_sound_section(self) -> None:
        self.page._set_category(-1)
        self.assertTrue(self.page._audio_mode)
        self.assertTrue(self.page._audio_btn.isChecked())
        self.assertFalse(self.page._category_buttons[0].isChecked())
        self.assertTrue(self.page._audio_btn.text().endswith("Аудио"))
        # Звуки не делятся по героям — фильтр героев в «Аудио» скрыт.
        self.assertTrue(self.page._hero_toggle.isHidden())

        self.page._set_category(31713)
        self.assertFalse(self.page._audio_mode)
        self.assertFalse(self.page._audio_btn.isChecked())
        self.assertTrue(self.page._category_buttons[31713].isChecked())
        self.assertFalse(self.page._hero_toggle.isHidden())

    def test_hero_filter_is_sorted_alphabetically(self) -> None:
        from dlmm.api.gamebanana import CatalogCategory

        self.page._heroes = [
            CatalogCategory(cat_id=3, name="Seven", count=90),
            CatalogCategory(cat_id=1, name="Abrams", count=0),
            CatalogCategory(cat_id=2, name="bebop", count=42),
        ]
        self.page._populate_heroes()

        labels = [
            self.page._hero_buttons[hero_id].text()
            for hero_id in (0, 1, 2, 3)
        ]
        self.assertEqual(labels[0], "Все герои")
        self.assertTrue(labels[1].startswith("Abrams"))
        self.assertTrue(labels[2].startswith("bebop"))
        self.assertTrue(labels[3].startswith("Seven"))

    def test_file_picker_scrolls_and_wraps_long_names(self) -> None:
        from unittest import mock

        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QDialog, QListWidget

        from dlmm.api.gamebanana import ModFile

        captured: dict[str, QDialog] = {}

        class _CapturingDialog(QDialog):
            def __init__(self, parent=None) -> None:
                super().__init__(parent)
                captured["dialog"] = self

            def exec(self) -> int:  # не показываем окно в тесте
                return 0

        files = [
            ModFile(
                file_id=i,
                name=(
                    "gman-no-hotel-no-voiceines_5426f-very-long-file-name-"
                    "part-without-any-spaces-" * 4
                    + f"{i}.7z"
                ),
                size=1_234_567 * i,
                download_url=f"https://example.invalid/{i}",
                downloads=i,
            )
            for i in range(1, 8)
        ]
        with mock.patch.object(self._page_module, "QDialog", _CapturingDialog):
            self.assertIsNone(self.page._choose_file("G-Man", files))

        dialog = captured["dialog"]
        listing = dialog.findChild(QListWidget)
        self.assertIsNotNone(listing)
        self.assertTrue(listing.wordWrap())
        self.assertEqual(listing.count(), len(files))
        self.assertEqual(
            listing.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.assertGreaterEqual(dialog.minimumHeight(), 260)
        self.assertTrue(listing.item(0).toolTip().startswith(files[0].name))
        self.assertIn("Совместимость", listing.item(0).toolTip())
        # Невидимые точки переноса дают Qt возможность разорвать длинное имя.
        self.assertIn("\u200b", listing.item(0).text())
        dialog.show()
        listing.doItemsLayout()
        self.assertGreater(listing.sizeHintForRow(0), 24)
        dialog.close()
        dialog.deleteLater()

    def test_installed_switch_toggles_grouped_mod(self) -> None:
        from pathlib import Path
        from types import SimpleNamespace

        from PyQt6.QtCore import Qt

        from dlmm.core.mods import InstalledMod
        from dlmm.ui.installed_page import InstalledPage

        class _ToggleMods:
            def __init__(self) -> None:
                self.calls: list[tuple[str, bool]] = []

            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="pak03_dir.vpk",
                        path=Path("pak03_dir.vpk"),
                        size=30,
                        enabled=True,
                        mod_name="Glorpy",
                        file_names=["pak03_dir.vpk", "pak06_dir.vpk"],
                    )
                ]

            def mods_search_path_enabled(self) -> bool:
                return True

            def has_noncanonical_slots(self) -> bool:
                return False

            def set_enabled(self, name: str, enabled: bool) -> None:
                self.calls.append((name, enabled))

        mods = _ToggleMods()
        page = InstalledPage(SimpleNamespace(game_path=""), mods, None)
        page.refresh()
        switch = page._cards[0].toggle
        self.assertTrue(switch.isChecked())
        switch.click()
        self._wait(30)

        self.assertIn(("pak03_dir.vpk", False), mods.calls)
        self.assertIn(("pak06_dir.vpk", False), mods.calls)
        page.deleteLater()

    def test_friendly_download_errors(self) -> None:
        self.assertIn("HTTP", self.page._friendly_error("HTTP 404: Not Found"))
        self.assertIn(
            "занят", self.page._friendly_error("WinError 32: file is used")
        )
        self.assertIn(
            "место", self.page._friendly_error("No space left on device")
        )
        self.assertIn(
            "99", self.page._friendly_error("В папке addons уже 99 модов")
        )
        self.assertIn(
            "Архив",
            self.page._friendly_error("Не удалось распаковать архив мода"),
        )

    def test_collection_queue_skips_installed_and_dedupes(self) -> None:
        from pathlib import Path

        from dlmm.core.collection import CollectionItem
        from dlmm.core.mods import InstalledMod

        class _Installed:
            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="pak01_dir.vpk",
                        path=Path("pak01_dir.vpk"),
                        size=1,
                        enabled=True,
                        mod_id=1,
                        model="Mod",
                    )
                ]

        self.page._mods = _Installed()
        calls: list[int] = []
        self.page._install_next_collection_item = lambda: calls.append(1)
        self.page.install_collection(
            [
                CollectionItem(mod_id=1, model="Mod"),
                CollectionItem(mod_id=2, model="Sound"),
                CollectionItem(mod_id=2, model="Sound"),
            ]
        )

        self.assertEqual(calls, [1])
        self.assertTrue(self.page._collection_running)
        self.assertEqual(self.page._collection_total, 1)
        self.assertEqual(self.page._collection_skipped, 1)
        self.assertEqual(self.page._collection_queue[0].mod_id, 2)
        self.page._collection_running = False
        self.page._collection_queue.clear()

    def test_collection_reinstalls_when_file_id_differs(self) -> None:
        from pathlib import Path

        from dlmm.core.collection import CollectionItem
        from dlmm.core.mods import InstalledMod

        class _Installed:
            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="pak01_dir.vpk",
                        path=Path("pak01_dir.vpk"),
                        size=1,
                        enabled=True,
                        mod_id=7,
                        model="Mod",
                        file_id=100,
                    )
                ]

        self.page._mods = _Installed()
        calls: list[int] = []
        self.page._install_next_collection_item = lambda: calls.append(1)
        self.page.install_collection(
            [CollectionItem(mod_id=7, model="Mod", file_id=200)]
        )

        self.assertEqual(calls, [1])
        self.assertEqual(self.page._collection_total, 1)
        self.assertEqual(self.page._collection_skipped, 0)
        self.page._collection_running = False
        self.page._collection_queue.clear()

    def test_collection_with_all_installed_does_nothing(self) -> None:
        from pathlib import Path

        from dlmm.core.collection import CollectionItem
        from dlmm.core.mods import InstalledMod

        class _Installed:
            def list_installed(self):
                return [
                    InstalledMod(
                        file_name="pak01_dir.vpk",
                        path=Path("pak01_dir.vpk"),
                        size=1,
                        enabled=True,
                        mod_id=5,
                        model="Mod",
                    )
                ]

        self.page._mods = _Installed()
        calls: list[int] = []
        self.page._install_next_collection_item = lambda: calls.append(1)
        self.page.install_collection([CollectionItem(mod_id=5, model="Mod")])

        self.assertEqual(calls, [])
        self.assertFalse(self.page._collection_running)

    def test_cancelled_download_marks_row_cancelled(self) -> None:
        from dlmm.api.gamebanana import ModFile, ModRecord
        from dlmm.ui.downloads_panel import DownloadsPanel

        class _FakeWorker:
            was_cancelled = True
            waited = False
            deleted = False

            def wait(self) -> bool:
                self.waited = True
                return True

            def deleteLater(self) -> None:
                self.deleted = True

        worker = _FakeWorker()
        panel = DownloadsPanel()
        self.page.set_downloads_panel(panel)
        token = 7
        panel.start(token, "Звук")
        self.page._downloads[token] = {
            "worker": worker,
            "ctx": (
                ModRecord(mod_id=1, name="Звук", model="Sound"),
                {},
                ModFile(file_id=1, name="a.vpk", size=0, download_url=""),
            ),
            "done": False,
            "failed": False,
            "cancelled": False,
        }
        self.page._on_download_error(token, "Загрузка отменена")
        self.page._on_download_finished(token)

        self.assertEqual(panel._rows[token]._state, "cancelled")
        self.assertTrue(worker.waited)
        self.assertTrue(worker.deleted)
        self.assertNotIn(token, self.page._downloads)
        self.page.set_downloads_panel(None)
        panel.deleteLater()

    def test_installed_safe_mode_disables_all_mods(self) -> None:
        from pathlib import Path
        from types import SimpleNamespace

        from dlmm.core.mods import InstalledMod
        from dlmm.ui.installed_page import InstalledPage

        class _AllMods:
            def __init__(self) -> None:
                self.calls: list[tuple[str, bool]] = []
                self.enabled = {"pak03_dir.vpk": True, "pak04_dir.vpk": True}

            def list_installed(self):
                return [
                    InstalledMod(
                        file_name=name,
                        path=Path(name),
                        size=10,
                        enabled=on,
                        mod_name=f"Mod {name}",
                        category="Skins" if name.startswith("pak03") else "HUD",
                    )
                    for name, on in self.enabled.items()
                ]

            def mods_search_path_enabled(self) -> bool:
                return True

            def has_noncanonical_slots(self) -> bool:
                return False

            def set_enabled(self, name: str, enabled: bool) -> None:
                self.calls.append((name, enabled))
                self.enabled[name] = enabled

        mods = _AllMods()
        page = InstalledPage(SimpleNamespace(game_path=""), mods, None)
        page.refresh()
        page.show()
        self._wait(50)
        self.assertTrue(page._camera_bar.isVisible())
        self.assertEqual(page._safe_btn.text(), "Отключить все")

        page._set_all_enabled(False)
        self.assertEqual(
            mods.calls,
            [("pak03_dir.vpk", False), ("pak04_dir.vpk", False)],
        )
        self.assertFalse(any(mods.enabled.values()))
        self.assertEqual(page._safe_btn.text(), "Включить все")
        page.deleteLater()


if __name__ == "__main__":
    unittest.main()
