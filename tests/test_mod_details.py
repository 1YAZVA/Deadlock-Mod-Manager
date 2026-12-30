import os
import unittest
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
from PyQt6.QtCore import Qt, QCoreApplication, QEvent
from dlmm.api.gamebanana import (GameBananaClient, ModRecord, ModFile, canonical_profile_url,
                                  preview_image_urls, preview_thumbnail_urls)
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
        self.assertTrue(preview_thumbnail_urls(media)[profile["preview_urls"][0]].endswith("a.jpg"))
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
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_short_update_translation_enriches_only_history(self):
        page = ModDetailsPage(ModRecord(42, "A"))
        profile = {"updates": [{"title":"Unknown title", "needs_ru":True,
                               "changes":[{"kind":"Fix","text":"Unknown note","needs_ru":True}]}],
                   "license_display": "Условия автора на GameBanana",
                   "preview_urls":["https://images.gamebanana.com/a.png",
                                   "https://images.gamebanana.com/b.png"]}
        emitted = []
        page.update_translation_requested.connect(emitted.append)
        with patch.object(page, "_load_current"):
            page.set_profile(profile)
            page._select_image(1)
            self.assertEqual(emitted, [profile])
            self.assertEqual(page.license_text.text(), "Условия автора на GameBanana")
            page.set_translated_updates({"updates": [{"title": "Исправление", "changes": [
                {"kind": "Исправление", "text": "Исправлена камера", "original": "Unknown note"}]}]})
            self.assertEqual(page._index, 1)
            self.assertEqual(len(page._urls), 2)
            from PyQt6.QtWidgets import QLabel
            self.assertTrue(any(label.text() == "Исправлена камера"
                                for label in page.update_cards.findChildren(QLabel)))
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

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
            page.close()
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        dialog = ModDetailsPage(record)
        favorites = []
        dialog.favorite_requested.connect(lambda r, checked: favorites.append((r, checked)))
        dialog.favorite_btn.click()
        self.assertEqual(favorites, [(record, True)])
        self.assertEqual(dialog.favorite_btn.text(), "★")
        dialog.set_favorite(False)
        self.assertEqual(favorites, [(record, True)])
        dialog.share_btn.click()
        self.assertEqual(QApplication.clipboard().text(), "https://gamebanana.com/sounds/42")
        self.assertIn("Ссылка скопирована", dialog.breadcrumb.text())
        with patch.object(dialog, "_load_current"):
            dialog.set_profile({"description": "<p>All text</p>",
                                "preview_urls": ["https://images.gamebanana.com/a.png",
                                                 "https://images.gamebanana.com/b.jpg"],
                                "files": [ModFile(100,"v1.zip",1,""), ModFile(200,"v2.zip",2,"", description="Variant B")],
                                "credits": ("Example Author",), "license": "<p>Example License</p>",
                                "category": "Skins / Yamato", "hero_name": "Ямато", "sound_status": "Есть",
                                "updates_count": 1, "updates": [{"title":"Version Update", "version":"2.0", "date": 1700000000,
                                 "changes":[{"kind":"Fix","text":"Fixed camera issues"}]}]})
            self.assertIn("доступно: 2", dialog.file_count.text())
            self.assertEqual(dialog.file_choice.count(), 2)
            self.assertIn("v2.zip", dialog.file_choice.item(1).text())
            self.assertEqual(len(dialog._thumb_buttons), 2)
            self.assertIn("Example Author", dialog.char_values["credits"][1].text())
            self.assertIn("Example License", dialog.license_text.toolTip())
            self.assertIn("Условия лицензии", dialog.license_text.text())
            self.assertIn("Ямато", dialog.hero_value.text())
            self.assertEqual(dialog.char_values["sound"][1].text(), "Есть")
            from PyQt6.QtWidgets import QLabel
            texts = [label.text() for label in dialog.update_cards.findChildren(QLabel)]
            self.assertTrue(any("Обновление" in t for t in texts))
            self.assertTrue(any("Version Update" in label.toolTip() for label in dialog.update_cards.findChildren(QLabel)))
            self.assertIn("Исправлено", texts)
            self.assertIn("Подробности на GameBanana", texts)
            self.assertTrue(any("Fixed camera issues" in label.toolTip() for label in dialog.update_cards.findChildren(QLabel)))
            self.assertNotIn("All text", [label.text() for label in dialog.findChildren(QLabel)])
            self.assertTrue(dialog.next.isEnabled())
            dialog._thumb_buttons[1].click()
            self.assertIn("2 из 2", dialog.count.text())
            self.assertTrue(dialog._thumb_buttons[1].isChecked())
            choices = []
            dialog.install_requested.connect(lambda r, f: choices.append((r,f)))
            dialog.file_choice.setCurrentIndex(1)
            self.assertIn("Описание варианта", dialog.file_info.text())
            self.assertIn("Variant B", dialog.file_info.toolTip())
            dialog.install_btn.click()
            self.assertEqual(choices, [(record, 200)])
            dialog.set_install_state(False, True)
            self.assertFalse(dialog.install_btn.isEnabled())
            dialog.set_error("Network down")
            self.assertIn("Не удалось", dialog.status.text())
        dialog.close()
        dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        card.close()
        card.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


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
                    self.assertIn("История", w._detail_page.status.text())
                    from PyQt6.QtWidgets import QLabel
                    pending = {"updates_count": 1, "updates": [{"title":"Обновление", "changes":[{"kind":"Исправление", "text":"Camera angle adjusted", "original":"Camera angle adjusted", "needs_ru":True}]}]}
                    with patch("dlmm.api.translation.translate_public_text", return_value="Настроен угол камеры") as translator:
                        w._mods_page.load_update_translation(w._detail_page, pending)
                        QTest.qWait(80)
                        self.assertTrue(translator.called)
                        self.assertIn("Настроен угол камеры", [l.text() for l in w._detail_page.update_cards.findChildren(QLabel)])
                    w._detail_page.favorite_btn.click()
                    self.assertTrue(w._mods_page.is_favorite(record))
                    self.assertTrue(any(f.get("mod_id") == 599927 for f in Settings.load().favorites))
                    w._detail_page.share_btn.click()
                    self.assertEqual(QApplication.clipboard().text(), "https://gamebanana.com/mods/599927")
                    w._detail_page.back_requested.emit()
                    self.assertEqual(w._stack.currentIndex(), 3)
                    QTest.mouseClick(w._dashboard_page._featured.cover, Qt.MouseButton.LeftButton)
                    QTest.qWait(50)
                    self.assertTrue(w._detail_page.favorite_btn.isChecked())
                    w._detail_page.favorite_btn.click()
                    self.assertFalse(w._mods_page.is_favorite(record))
                    self.assertFalse(any(f.get("mod_id") == 599927 for f in Settings.load().favorites))
                    w._detail_page.back_requested.emit()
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
