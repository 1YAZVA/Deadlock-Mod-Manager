"""Whole-mod atomic replacement and namespace safety."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from dlmm.config import Settings
from dlmm.core.mods import ModManager, ModError
from dlmm.core import steam

class AtomicUpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        env=patch.dict(os.environ,{"APPDATA":str(self.root/"app"),"XDG_CONFIG_HOME":str(self.root/"app")})
        env.start();self.addCleanup(env.stop)
        self.game=self.root/"Deadlock";(self.game/"game/citadel").mkdir(parents=True)
        self.manager=ModManager(Settings(game_path=str(self.game)))
        guard=patch.object(steam,"is_game_running",return_value=False);guard.start();self.addCleanup(guard.stop)
        self.addons=self.manager.ensure_addons_dir()
    def source(self,name,body):
        p=self.root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(body);return p
    def test_model_and_sound_id_do_not_overwrite(self):
        a=self.manager.install_vpk(self.source("pak01_dir.vpk",b"mod"),{"mod_id":1,"model":"Mod","source_name":"a.zip"})
        b=self.manager.install_vpk(self.source("sound/pak01_dir.vpk",b"sound"),{"mod_id":1,"model":"Sound"})
        self.assertNotEqual(a.file_name,b.file_name)
        self.manager.install_vpk(self.source("new/pak01_dir.vpk",b"mod2"),{"mod_id":1,"model":"Mod","source_name":"b.zip","source_md5":"abcd","source_date_added":7,"source_version":"1.2"})
        self.assertEqual((self.addons/b.file_name).read_bytes(),b"sound")
        mods=self.manager.list_installed();self.assertEqual(len(mods),2)
        first=next(m for m in mods if m.model=="Mod")
        self.assertEqual((first.source_name,first.source_md5,first.source_date_added,first.source_version),("b.zip","abcd",7,"1.2"))
    def test_second_archive_copy_failure_preserves_entire_mod(self):
        import shutil
        self.manager._install_extracted(self.root/"old.zip",[self.source("old/pak01_dir.vpk",b"old1"),self.source("old/pak02_dir.vpk",b"old2")],{"mod_id":10})
        before={p.name:p.read_bytes() for p in self.addons.glob("*.vpk")}
        original=shutil.copy2
        n=0
        def fail_second(src,dest,*a,**kw):
            nonlocal n
            n+=1
            if n==2:raise OSError("test failure")
            return original(src,dest,*a,**kw)
        with patch.object(shutil,"copy2",side_effect=fail_second),self.assertRaises(ModError):
            self.manager._install_extracted(self.root/"new.zip",[self.source("new/pak01_dir.vpk",b"new1"),self.source("new/pak02_dir.vpk",b"new2")],{"mod_id":10})
        self.assertEqual({p.name:p.read_bytes() for p in self.addons.glob("*.vpk")},before)
    def test_disabled_mod_update_with_extra_parts_remains_disabled(self):
        a=self.manager.install_vpk(self.source("pak01_dir.vpk",b"old"),{"mod_id":11})
        self.manager.set_enabled(a.file_name,False)
        new=self.manager._install_extracted(self.root/"new.zip",[self.source("new/pak01_dir.vpk",b"new1"),self.source("new/pak02_dir.vpk",b"new2")],{"mod_id":11})
        self.assertEqual(len(new),2)
        self.assertTrue(all(not m.enabled for m in new))
        self.assertTrue(all(m.path.name.endswith(".off") for m in new))
    def test_failed_database_save_rolls_back_originals(self):
        a=self.manager.install_vpk(self.source("pak01_dir.vpk",b"old"),{"mod_id":12})
        with patch.object(self.manager,"_save_db",side_effect=ModError("write denied")),self.assertRaises(ModError):
            self.manager.install_vpk(self.source("new/pak01_dir.vpk",b"new"),{"mod_id":12})
        self.assertEqual(a.path.read_bytes(),b"old")
        self.assertFalse(any(p.name.startswith(".dlmm-install-") for p in self.addons.iterdir()))
