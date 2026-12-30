import os
import unittest
from unittest.mock import patch
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from dlmm.api.gamebanana import (GameBananaClient, ModRecord, canonical_profile_url,
                                  preview_image_urls)
from dlmm.ui.mod_details import ModDetailsDialog, plain_description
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
            {"_sBaseUrl": "https://images.gamebanana.com/img/ss/mods", "_sFile530": "a.jpg"},
            {"_sBaseUrl": "https://images.gamebanana.com/img/ss/mods", "_sFile": "b.png"},
            {"_sBaseUrl": "https://other.invalid", "_sFile": "c.png"},
        ]}
        profile = GameBananaClient._parse_profile(None, {"_sText": desc, "_aPreviewMedia": media}, 42)
        self.assertEqual(profile["description"], desc)
        self.assertEqual(len(preview_image_urls(media)), 2)
        self.assertEqual(profile["preview_urls"], preview_image_urls(media))
        self.assertIn("Second", plain_description(desc))
        self.assertNotIn("hidden", plain_description(desc))

    def test_card_actions_and_dialog(self):
        record = ModRecord(42, "A", model="Sound")
        card = ModCard(record)
        emitted = []
        card.details_requested.connect(emitted.append)
        card.details_btn.click()
        self.assertEqual(emitted, [record])
        with patch("dlmm.ui.widgets.QDesktopServices.openUrl", return_value=True) as open_url:
            card.source_btn.click()
            self.assertEqual(open_url.call_args.args[0].toString(), "https://gamebanana.com/sounds/42")
        dialog = ModDetailsDialog(record)
        with patch.object(dialog, "_load_current"):
            dialog.set_profile({"description": "<p>All text</p>",
                                "preview_urls": ["https://images.gamebanana.com/a.png",
                                                 "https://images.gamebanana.com/b.jpg"]})
            self.assertEqual(dialog.description.toPlainText(), "All text")
            self.assertTrue(dialog.next.isEnabled())
            dialog.next.click()
            self.assertIn("2 из 2", dialog.count.text())
            dialog.set_error("Network down")
            self.assertIn("Не удалось", dialog.status.text())
        dialog.close()
        card.close()


if __name__ == "__main__":
    unittest.main()
