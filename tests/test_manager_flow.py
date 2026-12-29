"""Integration of the updated settings and launch controls with the mod manager."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton
except ImportError:
    QApplication = None

@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class ManagerFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test-manager"])

    def setUp(self):
        from dlmm.api.gamebanana import GameBananaClient
        from dlmm.config import Settings
        from dlmm.core.mods import ModManager
        from dlmm.ui.main_window import MainWindow
        from dlmm.ui.mods_page import ModsPage

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"APPDATA": self.tmp.name, "XDG_CONFIG_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.game = Path(self.tmp.name) / "Deadlock"
        self.citadel = self.game / "game" / "citadel"
        self.citadel.mkdir(parents=True)
        self.gameinfo = self.citadel / "gameinfo.gi"
        self.gameinfo.write_text("SearchPaths\n{\n Game citadel\n Game core\n Mod citadel\n Write citadel\n Mod core\n Write core\n}\n", encoding="utf-8")
        self.settings = Settings(game_path=str(self.game), check_updates=False)
        self.mods = ModManager(self.settings)

        for name in ("refresh", "_load_categories"):
            mock = patch.object(ModsPage, name)
            mock.start()
            self.addCleanup(mock.stop)
        self.window = MainWindow(self.settings, GameBananaClient(), self.mods)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self._close)

    def _close(self):
        self.window.shutdown_cleanup()
        self.window.close()
        self.app.processEvents()

    def test_explicit_repair_from_installed_page_creates_addons(self):
        from dlmm.core import steam
        with patch.object(steam, "is_game_running", return_value=False), patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
            self.window._installed_page.repair_requested.emit()
        self.assertTrue((self.citadel / "addons").is_dir())
        self.assertIn("citadel/addons", self.gameinfo.read_text(encoding="utf-8"))
        self.assertTrue(self.mods.mods_search_path_enabled())

    def test_settings_save_persists_page_size_and_creates_folder(self):
        from dlmm.core import steam
        page = self.window._settings_page
        page._per_page_spin.setValue(36)
        with (patch.object(steam, "is_game_running", return_value=False),
              patch("dlmm.ui.settings_page.set_autostart"),
              patch("dlmm.ui.settings_page.set_protocol_handler"),
              patch.object(QMessageBox, "information"),
              patch.object(QMessageBox, "warning") as warn):
            # Real registry/machine changes never belong in an isolated UI test.
            page._save()
            warn.assert_not_called()
        self.assertEqual(self.settings.per_page,36)
        self.assertTrue(self.mods.addons_dir.is_dir())

    def test_launch_buttons_do_not_touch_files_during_game(self):
        from dlmm.core import steam
        with patch.object(steam, "is_game_running", return_value=True), patch.object(steam,"launch_game") as launch, patch.object(QMessageBox,"information"):
            self.window.play_with_mods()
            self.window.play_vanilla()
            self.window.repair_mods()
            launch.assert_not_called()
        self.assertFalse((self.citadel / "addons").exists())

    def test_manual_update_works_when_auto_check_disabled(self):
        with patch.object(self.window, "_check_updates") as check:
            self.window._settings_page.update_requested.emit()
        check.assert_called_once_with(manual=True)

    def test_launch_controls_and_repair_are_clear(self):
        labels={button.text() for button in self.window.findChildren(QPushButton)}
        self.assertIn("Играть с модами",labels)
        self.assertIn("Играть без модов",labels)
        self.assertIn("Починить моды",labels)
        self.assertTrue(self.window._restore_btn.isHidden())
