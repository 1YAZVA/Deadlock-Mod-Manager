"""Real Qt queue with disposable files and a deterministic local fake GameBanana."""
from __future__ import annotations
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtTest import QTest
except ImportError:
    QApplication = None

@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class QueueIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["queue-test"])

    def setUp(self):
        from dlmm.api.gamebanana import ModFile, ModRecord, DownloadCancelled
        from dlmm.config import Settings
        from dlmm.ui.mods_page import ModsPage
        from dlmm.ui.downloads_panel import DownloadsPanel
        from dlmm.core import steam
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"APPDATA": self.temp.name, "XDG_CONFIG_HOME": self.temp.name})
        env.start(); self.addCleanup(env.stop)
        self.calls = []
        self.downloads = []
        self.installed = []
        self.fail_downloads = {3}
        self.release = threading.Event()
        outer = self
        class Client:
            def get_mod_profile(self, mod_id):
                outer.calls.append(mod_id)
                return {"name":f"Mod {mod_id}", "files":[ModFile(mod_id, f"{mod_id}.vpk", 5000, f"fake:{mod_id}")]}
            get_sound_profile=get_mod_profile
            def download_file(self,url,dest,progress_cb,cancel_cb,expected_md5):
                mid=int(url.split(":")[-1]);outer.downloads.append(mid)
                progress_cb(1000,5000)
                if mid == 1:
                    while not outer.release.wait(0.01):
                        if cancel_cb():raise DownloadCancelled("Загрузка отменена")
                if cancel_cb():raise DownloadCancelled("Загрузка отменена")
                if mid in outer.fail_downloads: raise RuntimeError("timeout")
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes(b"fake")
                progress_cb(5000,5000)
                return dest
        class Mods:
            def list_installed(self):
                return [SimpleNamespace(mod_id=n) for n in outer.installed]
            def is_installed(self, mid):return mid in outer.installed
            def prepare_game_folder(self):return Path(outer.temp.name)
            def is_vanilla_active(self):return False
            def install_download(self,path,meta):
                outer.installed.append(meta["mod_id"])
                return [SimpleNamespace(file_name=path.name)]
            def ensure_mods_search_path(self):return True
            def mods_search_path_enabled(self):return True
        for name in ("refresh","_load_categories"):
            m=patch.object(ModsPage,name);m.start();self.addCleanup(m.stop)
        p=patch.object(steam,"is_game_running",return_value=False);p.start();self.addCleanup(p.stop)
        self.page=ModsPage(Settings(),Client(),Mods())
        self.panel=DownloadsPanel()
        self.page.set_downloads_panel(self.panel)
        self.records=[ModRecord(mod_id=i,name=f"Mod {i}") for i in range(1,11)]
        self.page._append_records(self.records)
        self.addCleanup(self.close_page)

    def close_page(self):
        self.release.set()
        self.page.shutdown()
        self.page.close();self.panel.close()
        self.page.deleteLater();self.panel.deleteLater()
        QTest.qWait(20)

    def until(self, condition, timeout=4000):
        deadline=time.monotonic()+timeout/1000
        while not condition() and time.monotonic()<deadline:QTest.qWait(10)
        self.assertTrue(condition())

    def test_ten_clicks_fifo_cancel_failure_and_rebuilt_card(self):
        for card in self.page._cards:card.install_btn.click()
        self.assertEqual(len(self.panel._rows),10)
        self.assertEqual(list(self.page._downloads),list(range(1,11)))
        self.assertEqual(self.page._cards[1]._download_state,"queued")
        self.until(lambda:self.downloads==[1] and self.page._cards[0].download_progress.value()==20)
        self.assertEqual(self.calls,[1])
        self.assertEqual(self.panel._rows[2]._state,"queued")
        self.page.cancel_download(2)
        self.assertEqual(self.panel._rows[2]._state,"cancelled")
        # Reloading catalog does not reset current or queued progress.
        self.page._clear_cards();self.page._append_records(self.records)
        self.assertEqual(self.page._cards[0].download_progress.value(),20)
        self.assertEqual(self.page._cards[2]._download_state,"queued")
        self.release.set()
        self.until(lambda:not self.page.has_install_work())
        self.assertEqual(self.downloads,[1,3,4,5,6,7,8,9,10])
        self.assertEqual(self.installed,[1,4,5,6,7,8,9,10])
        self.assertEqual(self.panel._rows[3]._state,"failed")
        self.assertTrue(self.page._cards[0].is_installed)
        self.assertEqual(self.page._cards[2]._download_state,"failed")
        self.assertEqual(len(self.panel._rows),10)

    def test_catalog_success_clears_previous_download_error(self):
        card = self.page._cards[2]
        card.install_btn.click()
        self.until(lambda: not self.page.has_install_work())
        self.assertEqual(self.panel._rows[1]._state, "failed")
        self.assertEqual(card._download_state, "failed")
        self.fail_downloads.clear()
        # Новая попытка из карточки, а не из истории загрузок.
        card.install_btn.click()
        self.until(lambda: not self.page.has_install_work())
        self.assertEqual(self.installed, [3])
        self.assertEqual(list(self.panel._rows), [2])
        self.assertEqual(self.panel._rows[2]._state, "done")
        self.assertNotIn(1, self.panel._retry_actions)
        self.assertNotIn("Ошибки:", self.panel._count.text())
        self.assertTrue(card.is_installed)

    def test_profile_error_replaced_by_success_from_catalog(self):
        card = self.page._cards[1]
        existing = self.page._client.get_mod_profile
        attempts = 0

        def profile(mod_id):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("connection timeout")
            return existing(mod_id)

        self.page._client.get_mod_profile = profile
        card.install_btn.click()
        self.until(lambda: not self.page.has_install_work())
        self.assertEqual(self.panel._rows[1]._state, "failed")
        self.assertFalse(self.installed)
        card.install_btn.click()
        self.until(lambda: not self.page.has_install_work())
        self.assertEqual(attempts, 2)
        self.assertEqual(self.installed, [2])
        self.assertEqual(list(self.panel._rows), [2])
        self.assertEqual(self.panel._rows[2]._state, "done")
        self.assertFalse(self.panel._retry_actions)

    def test_active_cancel_advances_without_install(self):
        self.page._cards[0].install_btn.click()
        self.page._cards[1].install_btn.click()
        self.until(lambda:self.downloads==[1])
        self.page.cancel_download(1)
        self.until(lambda:not self.page.has_install_work())
        self.assertEqual(self.installed,[2])
        self.assertEqual(self.panel._rows[1]._state,"cancelled")

    def test_variant_choice_does_not_race_worker_finished(self):
        from dlmm.api.gamebanana import ModFile
        def profile(mid):
            return {"name":f"Mod {mid}", "files":[ModFile(10,"x.vpk",5000,"fake:10"),ModFile(11,"y.vpk",5000,"fake:11")]}
        self.page._client.get_mod_profile=profile
        def choose(*args, **kwargs):
            QTest.qWait(30)  # Simulate modal nested Qt event loop.
            return args[1][1]
        with patch.object(self.page,"_choose_file",side_effect=choose):
            self.page._cards[1].install_btn.click()
            self.until(lambda:not self.page.has_install_work())
        self.assertEqual(self.downloads,[11])
        self.assertEqual(self.installed,[2])
        self.assertEqual(self.panel._rows[1]._state,"done")

    def test_import_uses_same_visible_queue(self):
        from dlmm.core.collection import CollectionItem
        self.page.install_collection([CollectionItem(mod_id=i,model="Mod",name=f"Mod {i}") for i in [1,2,4]])
        self.assertEqual(len(self.panel._rows),3)
        self.release.set()
        self.until(lambda:not self.page.has_install_work())
        self.assertEqual(self.installed,[1,2,4])
        self.assertEqual(self.page._collection_ok,3)
