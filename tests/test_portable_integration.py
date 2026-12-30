import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.storage import portable_config as portable
from backend.app.service import Service


ENV_KEYS = {
    'VOLC_RTC_APP_KEY':'rtc_app_key', 'ARK_API_KEY':'ark_key', 'DASHSCOPE_API_KEY':'key',
    'FISH_API_KEY':'fish_key',
}


class PortableWorkbenchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root/'工作台'
        self.release.mkdir()
        self.settings = self.release/portable.FILENAME
        env = dict.fromkeys(ENV_KEYS,'')
        env.update(VOLC_RTC_APP_ID='',FISH_AUDIO_API_KEY='',DASHSCOPE_WORKSPACE_ID='',
                   CALL_DESK_SDK_DEMO='0',CALL_DESK_SEED_DEMO='0')
        override = patch.dict(os.environ,env)
        override.start()
        self.addCleanup(override.stop)

    def start(self,name='database',file=None):
        svc = Service(self.root/name,portable_path=file or self.settings)
        self.addCleanup(lambda: None if svc.closed else svc.call('shutdown',{'force':True}))
        return svc

    def test_copied_program_loads_credentials_and_remaps_both_devices_without_old_database(self):
        portable.write_template(self.settings)
        source = self.start()
        secrets = {name:'explicit-'+name for name in portable.SECRETS}
        old = {'inputs':[{'id':2,'name':'A output · Windows WASAPI'}],
               'outputs':[{'id':5,'name':'B input · Windows WASAPI'}]}
        with patch('backend.storage.portable_config.device_bindings',return_value=old):
            source.call('settings',{**secrets,'rtc_app_id':'a'*24,'rtc_budget':6000,
                        'voice_provider':'fish','caller_name':'预约中心','asr_provider':'local','input_id':2,'output_id':5})
            source.call('select_voice',{'voice_id':'linche'})
        source.call('shutdown',{})
        destination = self.root/'另一台电脑'
        shutil.copytree(self.release,destination)
        other_file=destination/portable.FILENAME
        raw=json.loads(other_file.read_text(encoding='utf8'))
        self.assertNotIn('input_id',raw);self.assertNotIn('output_id',raw)
        self.assertEqual(raw['input_device'],old['inputs'][0]['name'])
        self.assertEqual(raw['output_device'],old['outputs'][0]['name'])
        new={'inputs':[{'id':2,'name':'实体麦克风 · Windows WASAPI'},{'id':11,'name':raw['input_device']}],
             'outputs':[{'id':5,'name':'内置扬声器 · Windows WASAPI'},{'id':14,'name':raw['output_device']}]}
        with patch('backend.storage.portable_config.device_bindings',return_value=new):
            moved=self.start('fresh-db',other_file)
        state=moved.call('snapshot',{})
        settings=state['settings']
        self.assertEqual((settings['input_id'],settings['output_id']), (11,14))
        self.assertEqual((settings['rtc_app_id'],settings['rtc_budget'],settings['caller_name']),('a'*24,6000,'预约中心'))
        self.assertEqual((settings['audio_transport'],settings['voice_provider'],state['voice_id']),('rtc','fish','linche'))
        for k,value in secrets.items():
            self.assertEqual(moved.config[k],value)
            self.assertNotIn(value,json.dumps(state))
            self.assertNotIn(value.encode(),moved.db.path.read_bytes())
        self.assertEqual(state['calls'],[])

    def test_environment_secrets_are_usable_but_only_explicit_entries_are_written(self):
        env={k:'env-'+field for k,field in ENV_KEYS.items()}
        env['VOLC_RTC_APP_ID']='e'*24
        with patch.dict(os.environ,env):
            portable.write_template(self.settings)
            svc=self.start()
            for field in portable.SECRETS:
                self.assertEqual(svc.config[field],'env-'+field)
            svc.call('settings',{'caller_name':'本次工作台'})
            svc.call('select_voice',{'voice_id':'zhiwei'})
            saved=self.settings.read_text(encoding='utf8')
            self.assertNotIn('env-',saved)
            svc.call('settings',{'ark_key':'operator-entered'})
            saved=json.loads(self.settings.read_text(encoding='utf8'))
            self.assertNotIn('operator-entered',json.dumps(saved))
            self.assertIn('ark_key',saved['protected_keys'])
            self.assertEqual([saved[k] for k in portable.SECRETS-{'ark_key'}],['']*(len(portable.SECRETS)-1))
            svc.call('shutdown',{})
        fresh=self.start()
        self.assertTrue(fresh.call('snapshot',{})['settings']['has_ark_key'])
        self.assertEqual(fresh.config['ark_key'],'operator-entered')
        self.assertFalse(any(fresh.config[k] for k in portable.SECRETS-{'ark_key'}))

    def test_demo_neither_reads_nor_writes_owner_settings(self):
        # The corrupt file would fail startup if the demo attempted to load it.
        contents=b'{"ark_key":"owner-private",'
        self.settings.write_bytes(contents)
        folder=self.root/'isolated-demo'
        with patch.dict(os.environ,{'CALL_DESK_SDK_DEMO':'1','CALL_DESK_DATA':str(folder),'CALL_DESK_DEMO_MODEL':'fixture'}):
            svc=self.start('isolated-demo')
            state=svc.call('snapshot',{})
            self.assertTrue(state['article_demo_enabled'])
            self.assertFalse(state['settings']['has_ark_key'])
            self.assertEqual(state['settings']['portable_path'],'')
            svc.call('select_voice',{'voice_id':'wenchuan'})
            svc.call('settings',{'caller_name':'演示'})
        self.assertEqual(self.settings.read_bytes(),contents)

    def test_changing_rtc_app_clears_the_old_live_and_portable_app_key(self):
        svc=self.start()
        svc.call('settings',{'rtc_app_id':'a'*24,'rtc_app_key':'fixture-app-A'})
        svc.call('settings',{'rtc_app_id':'b'*24})
        self.assertFalse(svc.call('snapshot',{})['settings']['has_rtc_key'])
        self.assertNotIn('fixture-app-A',self.settings.read_text(encoding='utf8'))
        svc.call('shutdown',{})
        with patch.dict(os.environ,{'VOLC_RTC_APP_ID':'a'*24,'VOLC_RTC_APP_KEY':'environment-for-A'}):
            restarted=self.start()
            self.assertEqual(restarted.config['rtc_app_id'],'b'*24)
            self.assertFalse(restarted.call('snapshot',{})['settings']['has_rtc_key'])

    def test_unrelated_settings_save_preserves_disconnected_audio_binding(self):
        portable.save(self.settings,{'input_device':'A · WASAPI','output_device':'B · WASAPI'})
        with patch('backend.storage.portable_config.device_bindings',return_value={'inputs':[],'outputs':[]}):
            svc=self.start()
            self.assertIsNone(svc.config['input_id']);self.assertIsNone(svc.config['output_id'])
            svc.call('settings',{'rtc_budget':450,'input_id':None,'output_id':None})
        saved=portable.load(self.settings)
        self.assertEqual((saved['input_device'],saved['output_device']),('A · WASAPI','B · WASAPI'))

    def test_corrupt_file_reports_fatal_in_the_real_json_lines_entrypoint(self):
        invalid=b'{"rtc_app_key":"must-stay-private"'
        self.settings.write_bytes(invalid)
        command=('import sys; from pathlib import Path; from backend.storage import portable_config; from backend.app import bridge; '
                 'portable_config.config_path=lambda: Path(sys.argv[1]); raise SystemExit(bridge.main())')
        run=subprocess.run([sys.executable,'-B','-X','utf8','-c',command,str(self.settings)],
                           encoding='utf8',capture_output=True,input='',timeout=25,cwd=Path(__file__).resolve().parents[1],
                           env={**os.environ,'CALL_DESK_DATA':str(self.root/'failed-db')})
        self.assertNotEqual(run.returncode,0)
        self.assertNotIn('must-stay-private',run.stdout+run.stderr)
        events=[json.loads(line) for line in run.stdout.splitlines() if line.strip()]
        self.assertTrue(any(e.get('event')=='fatal' and '便携配置' in e['message'] for e in events),events)
        self.assertFalse((self.root/'failed-db'/'calls.sqlite3').exists())
        self.assertEqual(self.settings.read_bytes(),invalid)

    def test_save_failure_preserves_runtime_and_file(self):
        portable.write_template(self.settings)
        svc=self.start()
        old=self.settings.read_bytes()
        with patch('backend.storage.portable_config.os.replace',side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError,'无法保存便携配置'):
                svc.call('settings',{'rtc_budget':1200,'ark_key':'failure-only-secret'})
        self.assertFalse(svc.config['ark_key']);self.assertEqual(svc.config['rtc_budget'],10000)
        self.assertEqual(self.settings.read_bytes(),old)
