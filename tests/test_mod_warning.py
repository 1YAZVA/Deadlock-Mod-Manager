import os
import time
import unittest
from dlmm.api.gamebanana import GameBananaClient, ModFile, ModRecord, record_to_dict, record_from_dict
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt6.QtWidgets import QApplication
except ImportError:
    QApplication=None

class MetadataTests(unittest.TestCase):
    def test_real_fields_and_conservative_labels(self):
        c=GameBananaClient()
        r=c._parse_record({"_idRow":1,"_bIsObsolete":True,"_tsDateModified":123})
        self.assertTrue(r.obsolete)
        self.assertTrue(record_from_dict(record_to_dict(r)).obsolete)
        self.assertIsNone(c._parse_record({"_idRow":2}).obsolete)
        f=c._parse_profile({"_aFiles":[{"_idRow":1,"_sFile":"test.vpk","_sAnalysisState":"done","_sAnalysisResult":"ok","_sAvState":"done","_sAvResult":"clean"}]},1)["files"][0]
        self.assertIn("OK",f.check_label())
        self.assertIn("неизвестен",ModFile(2,"x",0,"").check_label())

@unittest.skipIf(QApplication is None,"PyQt6 не установлен")
class WarningTests(unittest.TestCase):
    def test_old_warning_clears_after_fresh_update(self):
        from dlmm.ui.widgets import ModCard
        app=QApplication.instance() or QApplication([])
        now=int(time.time())
        old=ModCard(ModRecord(1,"Old",date_modified=now-31*86400))
        fresh=ModCard(ModRecord(1,"Updated",date_modified=now))
        obsolete=ModCard(ModRecord(1,"Author obsolete",date_modified=now,obsolete=True))
        self.assertIn("Давно",old.date_label.text())
        self.assertNotIn("Давно",fresh.date_label.text())
        self.assertIn("Устаревший",obsolete.date_label.text())
        for card in (old,fresh,obsolete):card.deleteLater()
