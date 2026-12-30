import os
import unittest
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from PyQt6.QtCore import Qt
from dlmm.api.gamebanana import (GameBananaClient, ModRecord, ModFile, canonical_profile_url,
                                  preview_image_urls)
from dlmm.ui.mod_details import ModDetailsPage, plain_description
from dlmm.ui.widgets import ModCard


class ModDetailTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_canonical_source(self):
        self.assertEqual(canonical_profile_url(ModRecord(42, "A", profile_url="https://evil.example/")),
                         "https://gamebanana.com/mods/42")
        self.assertEqual(canonical_profile_url(ModRecord(42, "A", model="Sound")),
                         "https://gamebanana.com/sounds/42")
        self.assertFalse(canonical_profile_url(ModRecord(0, "A")))

    def test_full_profile_and_gallery(self):
        desc = "<p>" + "Long " * 200 + "</p><script>hidden</script><li>Second</li>"
        media = {"_aImages": [
            {"_sBaseUrl": "https://images.gamebanana.com/img/ss/mods", "_sFile": "a-original.jpg", "_sFile530": "a.jpg"},
            {"_sBaseUrl": "https://images.gamebanana.com/img/ss/mods", "_sFile": "b.png"},
            {"_sBaseUrl": "https://other.invalid", "_sFile": "c.png"},
        ]}
        profile = GameBananaClient._parse_profile(None, {"_sText": desc, "_aPreviewMedia": media}, 42)
        self.assertEqual(profile["description"], desc)
        self.assertEqual(len(preview_image_urls(media)), 2)
        self.assertTrue(preview_image_urls(media)[0].endswith("a-original.jpg"))
        self.assertEqual(profile["preview_urls"], preview_image_urls(media))
        self.assertIn("Second", plain_description(desc))
        self.assertNotIn("hidden", plain_description(desc))

    def test_out_of_order_images_do_not_evict_current(self):
        from unittest.mock import Mock
        from PyQt6.QtCore import QBuffer, QIODevice, QUrl
        from PyQt6.QtGui import QPixmap
        from PyQt6.QtNetwork import QNetworkReply
        dialog = ModDetailsPage(ModRecord(42, "A"))
        urls = [f"https://images.gamebanana.com/{i}.png" for i in range(5)]
        with patch.object(dialog, "_load_current"):
            dialog._set_gallery(urls)
            sample = QPixmap(64, 32)
            sample.fill(Qt.GlobalColor.red)
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            self.assertTrue(sample.save(buf, "PNG"))
            for url in urls:
                reply = Mock()
                reply.property.return_value = url
                reply.url.return_value = QUrl(url)
                reply.error.return_value = QNetworkReply.NetworkError.NoError
                reply.readAll.return_value = buf.data()
                dialog._image_finished(reply)
            self.assertIn(urls[0], dialog._images)
            self.assertEqual(len(dialog._images), 3)
            self.assertFalse(dialog.image.pixmap().isNull())
        dialog.close()

    def test_card_actions_and_dialog(self):
        record = ModRecord(42, "A", model="Sound")
        card = ModCard(record)
        emitted = []
        card.details_requested.connect(emitted.append)
        QTest.mouseClick(card.preview, Qt.MouseButton.LeftButton)
        self.assertEqual(emitted, [record])
        with patch("dlmm.ui.widgets.QDesktopServices.openUrl", return_value=True) as open_url:
            page = ModDetailsPage(record)
            page.source.click()
            self.assertEqual(open_url.call_args.args[0].toString(), "https://gamebanana.com/sounds/42")
        dialog = ModDetailsPage(record)
        with patch.object(dialog, "_load_current"):
            dialog.set_profile({"description": "<p>All text</p>",
                                "preview_urls": ["https://images.gamebanana.com/a.png",
                                                 "https://images.gamebanana.com/b.jpg"],
                                "files": [ModFile(100,"v1.zip",1,""), ModFile(200,"v2.zip",2,"", description="Variant B")],
                                "credits": ("Example Author",), "license": "<p>Example License</p>"})
            self.assertIn("доступно: 2", dialog.file_count.text())
            self.assertIn("Example Author", dialog.extra_info.text())
            self.assertIn("Example License", dialog.extra_info.text())
            self.assertEqual(dialog.description.text(), "All text")
            self.assertTrue(dialog.next.isEnabled())
            dialog.next.click()
            self.assertIn("2 из 2", dialog.count.text())
            choices = []
            dialog.install_requested.connect(lambda r, f: choices.append((r,f)))
            dialog.file_choice.setCurrentIndex(1)
            self.assertIn("Variant B", dialog.file_info.text())
            dialog.install_btn.click()
            self.assertEqual(choices, [(record, 200)])
            dialog.set_install_state(False, True)
            self.assertFalse(dialog.install_btn.isEnabled())
            dialog.set_error("Network down")
            self.assertIn("Не удалось", dialog.status.text())
        dialog.close()
        card.close()


if __name__ == "__main__":
    unittest.main()

class DetailNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_feature_cover_open_and_return_preserves_catalog_state(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from dlmm.config import Settings
        from dlmm.core.mods import ModManager
        from dlmm.ui.main_window import MainWindow
        from dlmm.ui.mods_page import ModsPage
        from dlmm.ui.dashboard_page import DashboardPage
        from dlmm.ui.mod_updates_page import ModUpdatesPage
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp, "APPDATA": tmp}), \
             patch.object(ModsPage, "refresh"), patch.object(ModsPage, "_load_categories"), \
             patch.object(DashboardPage, "refresh"), patch.object(ModUpdatesPage, "refresh"):
            settings = Settings(game_path=str(Path(tmp)/"Deadlock"), check_updates=False)
            client = GameBananaClient()
            with patch.object(client, "get_mod_profile", return_value={"description": "<p>text</p>"}):
                w = MainWindow(settings, client, ModManager(settings))
                w.resize(1200, 760)
                w.show()
                try:
                    record = ModRecord(599927,"Yamato")
                    w._switch_page(3)
                    w._dashboard_page._featured.show_record(record)
                    QTest.qWait(60)
                    QTest.mouseClick(w._dashboard_page._featured.cover, Qt.MouseButton.LeftButton)
                    QTest.qWait(80)
                    self.assertIsInstance(w._stack.currentWidget(), ModDetailsPage)
                    self.assertTrue(w.windowFlags() & Qt.WindowType.FramelessWindowHint)
                    self.assertTrue(w._window_chrome.controls.isVisible())
                    self.assertIn("ГЛАВНАЯ", w._detail_page.breadcrumb.text())
                    self.assertEqual(w._detail_page.record.mod_id, 599927)
                    self.assertEqual(w._detail_page.description.text(), "text")
                    w._detail_page.back_requested.emit()
                    self.assertEqual(w._stack.currentIndex(), 3)
                    w._switch_page(0)
                    cat = w._mods_page
                    cat._append_records([ModRecord(i, f"retained Record {i}") for i in range(1, 25)])
                    cat._search.blockSignals(True)
                    cat._search.setText("retained")
                    cat._search.blockSignals(False)
                    QTest.qWait(100)
                    bar = cat._scroll.verticalScrollBar()
                    self.assertGreater(bar.maximum(), 0)
                    bar.setValue(min(260,bar.maximum()))
                    saved = bar.value()
                    QTest.mouseClick(cat._cards[3].preview, Qt.MouseButton.LeftButton)
                    QTest.qWait(80)
                    self.assertIsInstance(w._stack.currentWidget(), ModDetailsPage)
                    w._detail_page.back_requested.emit()
                    QTest.qWait(40)
                    self.assertEqual(w._stack.currentIndex(),0)
                    self.assertEqual(cat._search.text(),"retained")
                    self.assertEqual(bar.value(),saved)
                finally:
                    w.shutdown_cleanup()
                    w.close()
