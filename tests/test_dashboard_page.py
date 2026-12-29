# -*- coding: utf-8 -*-
"""Главная страница: реальные записи из фикстуры, кэш и действия пользователя."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["dashboard-tests"])

    def setUp(self) -> None:
        from dlmm.api.gamebanana import ModRecord
        from dlmm.ui.dashboard_page import DashboardPage

        self.tmp = tempfile.TemporaryDirectory(prefix="dlmm-dashboard-test-")
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"APPDATA": self.tmp.name, "XDG_CONFIG_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.records = [ModRecord(i, f"Mod {i}", author="Author", likes=i,
                                  date_added=1_700_000_000, obsolete=i == 1) for i in range(1, 10)]
        self.client = mock.Mock()
        self.client.base_url = "https://gamebanana.com/apiv11"
        self.client.game_id = 20948
        self.client.list_mods.side_effect = lambda **kw: (
            (self.records[:6] if kw["sort"] == "Generic_MostLiked" else self.records[4:]), 30)
        self.mods = mock.Mock()
        self.mods.list_installed.return_value = [SimpleNamespace(model="Mod", mod_id=2, enabled=True),
                                                SimpleNamespace(model="Mod", mod_id=4, enabled=False)]
        self.mods.is_vanilla_active.return_value = False
        self.page = DashboardPage(SimpleNamespace(), self.client, self.mods)
        self.page.resize(850, 730)
        self.assertEqual(self.client.list_mods.call_count, 0)  # конструктор не ходит в сеть
        self.pages = [self.page]

    def tearDown(self) -> None:
        for page in self.pages:
            page.shutdown()
            page.close()
            page.deleteLater()
        QTest.qWait(20)

    def _wait(self, page=None) -> None:
        page = page or self.page
        for _ in range(60):
            QTest.qWait(20)
            if not page._pending:
                break
        self.assertFalse(page._pending)
        QTest.qWait(60)

    def test_dashboard_records_actions_stats_and_resize(self) -> None:
        p = self.page
        p.show()
        self._wait()
        self.assertEqual(self.client.list_mods.call_count, 2)
        self.assertEqual(p._featured.record.mod_id, 3)  # не устаревший и не установленный
        self.assertIn("по лайкам", p._featured.blurb.text())
        ids = [card.record.mod_id for section in p._sections.values() for card in section.cards]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(3, ids)
        installed = next(card for card in p._sections["popular"].cards if card.record.mod_id == 2)
        self.assertEqual(installed.action.text(), "Установлен")
        self.assertFalse(installed.action.isEnabled())
        p.refresh_stats(5, 0)
        self.assertEqual([tile.value.text() for tile in p._stats], ["2", "1", "5", "0"])
        p.refresh_stats(2, None)
        self.assertEqual(p._stats[3].value.text(), "—")
        self.assertEqual(p._stats[3].hint.text(), "Не проверено")
        install = []
        p.install_requested.connect(install.append)
        p._featured.action.click()
        self.assertEqual(install, [p._featured.record])
        card = next(card for card in p._sections["new"].cards if card.action.isEnabled())
        card.action.click()
        self.assertEqual(install[-1], card.record)
        wide = p._sections["popular"]._cols
        p.resize(620, 680)
        QTest.qWait(120)
        self.assertLess(p._sections["popular"]._cols, wide)
        self.assertEqual(p._stats_cols, 2)
        self.assertLessEqual(max(card.geometry().right() for card in p._sections["popular"].cards),
                             p._sections["popular"].host.width())

    def test_cached_data_survives_partial_failure_and_empty_snapshot(self) -> None:
        from dlmm.ui.dashboard_page import DashboardPage

        p = self.page
        p.show()
        self._wait()
        self.assertTrue(p._cache_path.exists())
        original = [record.mod_id for record in p._records["popular"]]
        self.client.list_mods.side_effect = lambda **kw: ([], 0) if kw["sort"] == "Generic_MostLiked" else (_ for _ in ()).throw(RuntimeError("offline"))
        p.refresh()
        self._wait()
        self.assertEqual([record.mod_id for record in p._records["popular"]], original)
        self.assertIn("сохранённые данные", p._sections["popular"].status.text())
        self.assertIn("сохранено", p._featured.blurb.text())
        q = DashboardPage(SimpleNamespace(), self.client, self.mods)
        self.pages.append(q)
        count = self.client.list_mods.call_count
        self.assertEqual([r.mod_id for r in q._records["popular"]], original)
        self.assertEqual(self.client.list_mods.call_count, count)
        self.assertIn("Сохранённые данные", q._sections["popular"].status.text())

    def test_offline_without_cache_and_new_fallback(self) -> None:
        p = self.page
        self.client.list_mods.side_effect = RuntimeError("network unreachable")
        p.show()
        self._wait()
        self.assertIsNone(p._featured.record)
        self.assertIn("недоступ", p._featured.name.text())
        self.assertIn("недоступен", p._sections["new"].status.text())
        opened = []
        p.catalog_requested.connect(lambda: opened.append(True))
        p._featured.action.click()
        self.assertEqual(opened, [True])

        self.client.list_mods.side_effect = lambda **kw: ([], 0) if kw["sort"] == "Generic_MostLiked" else (self.records[4:], 5)
        p.refresh()
        self._wait()
        self.assertIsNotNone(p._featured.record)
        self.assertIn("недавно добавленных", p._featured.blurb.text())
        self.assertEqual(p._sections["popular"].status.text(), "Нет записей в каталоге")


    def test_cover_bytes_are_loaded_async_and_cached(self) -> None:
        from PyQt6.QtCore import QBuffer, QIODevice
        from PyQt6.QtGui import QColor, QPixmap

        pixmap = QPixmap(64, 32)
        pixmap.fill(QColor("#c8a96a"))
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        pixmap.save(buf, "PNG")
        data = bytes(buf.data())
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status_code = 200
        response.headers = {"Content-Type": "image/png", "Content-Length": str(len(data))}
        response.iter_content.return_value = [data]
        for r in self.records:
            r.preview_url = "https://images.gamebanana.com/dashboard-fixture.png"
        with mock.patch("dlmm.ui.dashboard_page.requests.get", return_value=response) as get:
            self.page.show()
            self._wait()
            for _ in range(60):
                QTest.qWait(20)
                if not self.page._cover_jobs:
                    break
            self.assertEqual(len(self.page._pixmaps), 1)
            self.assertFalse(self.page._featured.cover._pixmap.isNull())
            self.assertEqual(get.call_count, 1)  # одинаковая обложка не скачивается повторно
            self.assertTrue(self.page._image_cache_file(self.records[0].preview_url).is_file())


    def test_all_dashboard_covers_show_the_whole_frame_after_resize(self) -> None:
        from PyQt6.QtGui import QColor, QPainter, QPixmap

        def frame(width, height):
            """Четыре разные кромки, чтобы тест заметил именно обрезку края."""
            pixmap = QPixmap(width, height)
            pixmap.fill(QColor("#808080"))
            painter = QPainter(pixmap)
            painter.fillRect(0, 0, width, height // 4, QColor("#22cc22"))
            painter.fillRect(0, height * 3 // 4, width, height // 4, QColor("#eeee22"))
            painter.fillRect(0, 0, width // 4, height, QColor("#ee2222"))
            painter.fillRect(width * 3 // 4, 0, width // 4, height, QColor("#2222ee"))
            painter.end()
            return pixmap

        self.page.show()
        self._wait()
        covers = [self.page._featured.cover, self.page._sections["popular"].cards[0].cover,
                  self.page._sections["new"].cards[0].cover]
        for viewport_width in (1150, 620):
            self.page.resize(viewport_width, 780)
            QTest.qWait(120)
            for cover in covers:
                for width, height in ((800, 140), (140, 800), (400, 400), (640, 360)):
                    with self.subTest(viewport=viewport_width, cover=cover.height(), source=(width, height)):
                        cover.set_pixmap(frame(width, height))
                        QTest.qWait(10)
                        target = cover._image_rect()
                        self.assertAlmostEqual(target.width() / target.height(), width / height, places=5)
                        self.assertGreaterEqual(target.left(), 4 - 0.01)
                        self.assertGreaterEqual(target.top(), 4 - 0.01)
                        self.assertLessEqual(target.right(), cover.width() - 4 + 0.01)
                        self.assertLessEqual(target.bottom(), cover.height() - 4 + 0.01)
                        self.assertAlmostEqual(target.center().x(), cover.width() / 2)
                        self.assertAlmostEqual(target.center().y(), cover.height() / 2)
                        img = cover.grab().toImage()
                        # Все настоящие цветные края должны быть в нарисованном кадре.
                        points = ((0.12, 0.5, "#ee2222"), (0.88, 0.5, "#2222ee"),
                                  (0.5, 0.12, "#22cc22"), (0.5, 0.88, "#eeee22"))
                        for fx, fy, hex_color in points:
                            dpr = img.devicePixelRatio()
                            pixel = img.pixelColor(round((target.left() + target.width() * fx) * dpr),
                                                   round((target.top() + target.height() * fy) * dpr))
                            expected = QColor(hex_color)
                            self.assertLess(max(abs(pixel.red() - expected.red()),
                                                abs(pixel.green() - expected.green()),
                                                abs(pixel.blue() - expected.blue())), 20)


    def test_feature_first_horizontal_rails_and_catalog_navigation(self) -> None:
        p = self.page
        p.show()
        self._wait()
        # Витрина действительно стоит раньше статистики, полки не уходят в сетку.
        widgets = [p._body.itemAt(i).widget() for i in range(p._body.count())]
        self.assertLess(widgets.index(p._featured), widgets.index(p._stats_host))
        p.resize(620, 760)
        QTest.qWait(120)
        section = p._sections["popular"]
        self.assertGreater(section.rail.horizontalScrollBar().maximum(), 0)
        self.assertEqual(len({card.geometry().top() for card in section.cards}), 1)
        self.assertTrue(section.next_btn.isEnabled())
        self.assertFalse(section.prev_btn.isEnabled())
        section.next_btn.click()
        QTest.qWait(260)
        self.assertGreater(section.rail.horizontalScrollBar().value(), 0)
        self.assertTrue(section.prev_btn.isEnabled())
        section.prev_btn.click()
        QTest.qWait(260)
        self.assertEqual(section.rail.horizontalScrollBar().value(), 0)
        opened = []
        p.catalog_requested.connect(lambda: opened.append(True))
        section.catalog_btn.click()
        p._featured.catalog.click()
        self.assertEqual(opened, [True, True])


if __name__ == "__main__":
    unittest.main()
