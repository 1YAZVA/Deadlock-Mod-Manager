# -*- coding: utf-8 -*-
"""Раскладка каталога: пересчёт колонок и отсутствие «прыгающих» карточек."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import QEventLoop, QTimer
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
        self.page.resize(900, 700)
        self.page.show()
        self.records = [
            ModRecord(mod_id=i, name=f"Mod {i}", author="author", category="Skins")
            for i in range(1, 37)
        ]

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        self._page_module.ModsPage.refresh = self._orig_refresh
        self._page_module.ModsPage._load_categories = self._orig_categories

    def _wait(self, ms: int) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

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

        first = page._table.item(0, 0)
        second = page._table.item(1, 0)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertFalse(first.icon().isNull())
        # Для мода без обложки рисуется заглушка с буквой.
        self.assertFalse(second.icon().isNull())
        self.assertEqual(set(page._icon_items), {"yamato.vpk", "manual.vpk"})
        page.deleteLater()

    def test_installed_page_shows_grouped_mod_as_one_row(self) -> None:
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
        self.assertEqual(page._table.rowCount(), 1)
        self.assertEqual(page._count_label.text(), "Модов: 1")
        self.assertIn("файлов: 2", page._table.item(0, 3).text())
        self.assertIn("pak06_dir.vpk", page._table.item(0, 0).toolTip())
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


if __name__ == "__main__":
    unittest.main()
