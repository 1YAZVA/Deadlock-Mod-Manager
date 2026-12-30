import unittest
from unittest.mock import patch
from dlmm.api.gamebanana import GameBananaClient, GameBananaError
from dlmm.api.hero_details import hero_for_category


class ModCharacteristicsTests(unittest.TestCase):
    def test_exact_profile_and_latest_update(self):
        c = GameBananaClient()
        profile = {'_sName': 'Yamato', '_sVersion': '1.3', '_nUpdatesCount': 9, '_aCategory': {'_idRow':33328,'_sName':'Yamato'}, '_aSuperCategory': {'_sName':'Skins'}, '_sLicense':'CC-BY', '_aFiles':[]}
        changelog = {'_aRecords': [{'_idRow':466096,'_sName':'Sounds/Camera Fix', '_sVersion':'1.3', '_tsDateAdded':1792372566, '_aChangeLog':[{'text':'Fixed missing sounds','cat':'Bugfix'},{'text':'Fixed camera issues','cat':'Bugfix'},{'text':'Minor adjustments to animations','cat':'Improvement'}], '_aFileRowIds':[123]}]}
        with patch.object(c, '_get_json', side_effect=[profile,changelog]) as get:
            out = c.get_details_profile('Mod',599927)
        self.assertEqual(get.call_args.args[0], '/Mod/599927/Updates')
        self.assertEqual(out['hero_name'],'Ямато')
        self.assertTrue(out['hero_icon'].endswith('/yamato_sm.png'))
        self.assertEqual(out['updates_count'],9)
        self.assertEqual(out['sound_status'],'Изменения звуков указаны в журнале')
        self.assertEqual(out['updates'][0]['title'],'Исправление звуков и камеры')
        self.assertEqual(out['updates'][0]['changes'][0]['text'],'Исправлено отсутствие звуков')
        self.assertEqual(out['updates'][0]['changes'][1]['text'],'Исправлены проблемы с камерой')
        self.assertEqual(out['updates'][0]['changes'][2]['text'],'Minor adjustments to animations')
        self.assertEqual(out['updates'][0]['file_ids'],[123])

    def test_failure_retains_original_files_and_unknown_audio(self):
        c = GameBananaClient()
        with patch.object(c,'get_mod_profile',return_value={'files':['a'], 'updates_count':1, 'sound_status':'Не указано'}), patch.object(c,'_get_json',side_effect=GameBananaError('timeout')):
            out=c.get_details_profile('Mod',1)
        self.assertTrue(out['updates_error'])
        self.assertEqual(out['files'],['a'])
        self.assertEqual(out['sound_status'],'Не указано')

    def test_sound_without_updates_has_no_fake_notes(self):
        c = GameBananaClient()
        with patch.object(c,'get_sound_profile',return_value={'files':[], 'updates_count':0}), patch.object(c,'_get_json') as get:
            out=c.get_details_profile('Sound',2)
        get.assert_not_called()
        self.assertEqual(out['sound_status'],'Звуковой мод')
        self.assertEqual(out['updates'],[])
        self.assertEqual(hero_for_category(999999),('',''))
