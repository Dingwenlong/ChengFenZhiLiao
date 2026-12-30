import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.storage import portable_config as pc


class PortableSettingsTests(unittest.TestCase):
    def test_executable_and_source_paths_ignore_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(root/'resources'/'call-engine.exe')):
                self.assertEqual(pc.config_path(), root/pc.FILENAME)
        with patch.object(sys, 'frozen', False, create=True):
            self.assertEqual(pc.config_path(), Path(pc.__file__).resolve().parents[2]/pc.FILENAME)

    def test_template_is_reproducible_without_customer_secrets_or_machine_ids(self):
        env = {'ARK_API_KEY':'not-for-distribution', 'GEMINI_API_KEY':'not-for-distribution'}
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, env):
            file = Path(directory)/pc.FILENAME
            self.assertEqual(pc.load(file), {})
            pc.write_template(file)
            raw = json.loads(file.read_text(encoding='utf8'))
            template = Path(__file__).parents[1]/'electron'/'portable-settings.template.json'
            self.assertEqual(raw, json.loads(template.read_text(encoding='utf8')))
            self.assertEqual(raw['dialogue_provider'], 'ark')
            self.assertNotIn('gemini_key', raw)
            saved = pc.load(file)
            self.assertTrue(all(raw[k] == '' for k in pc.SECRETS))
            self.assertFalse(pc.SECRETS.intersection(saved))
            self.assertNotIn('not-for-distribution', file.read_text(encoding='utf8'))
            self.assertNotIn('rtc_app_id', saved)
            self.assertEqual((saved['audio_transport'],saved['rtc_budget']), ('rtc',10000))
            self.assertFalse(saved['auto_analyze'])
            with self.assertRaises(FileExistsError):pc.write_template(file)

    def test_dialogue_provider_is_portable_but_gemini_key_is_only_in_memory(self):
        self.assertNotIn('gemini_key', pc.KEYS)
        self.assertNotIn('gemini_key', pc.SECRETS)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory)/pc.FILENAME
            for provider in ('ark', 'gemini_live'):
                pc.save(file, {'dialogue_provider': provider})
                self.assertEqual(pc.load(file), {'dialogue_provider': provider})
            for invalid in ({'dialogue_provider': 'unknown'}, {'gemini_key': 'memory-only'}):
                with self.assertRaises(ValueError):
                    pc.save(file, invalid)
                self.assertEqual(pc.load(file), {'dialogue_provider': 'gemini_live'})
                self.assertNotIn('memory-only', file.read_text(encoding='utf8'))
            file.write_text('{"gemini_key":"memory-only"}', encoding='utf8')
            with self.assertRaises(ValueError):
                pc.load(file)

    def test_previous_provider_and_credential_are_removed_on_save(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory)/pc.FILENAME
            raw = dict(schema_version=1, caller_name='预约中心', inference_provider='openai', openai_key='retired')
            file.write_text(json.dumps(raw),encoding='utf8')
            saved = pc.load(file)
            self.assertEqual(saved, {'caller_name':'预约中心'})
            pc.save(file,saved)
            self.assertNotIn('retired',file.read_text(encoding='utf8'))
            self.assertNotIn('inference_provider',file.read_text(encoding='utf8'))

    def test_failed_write_preserves_last_working_snapshot_and_cleans_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory)/pc.FILENAME
            first = {'caller_name':'预约服务中心','rtc_app_key':'portable-test-only','rtc_budget':0,'auto_analyze':False}
            pc.save(file, first)
            with patch('backend.storage.portable_config.os.replace',side_effect=PermissionError):
                with self.assertRaises(ValueError):pc.save(file, {'ark_key':'next-test-only'})
            self.assertEqual(pc.load(file),first)
            self.assertEqual(list(file.parent.iterdir()),[file])

    def test_unknown_keys_invalid_types_invalid_secrets_and_corrupt_files_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory)/pc.FILENAME
            for invalid in ({'input_id':3},{'rtc_budget':True},{'caller_name':'x'*61},{'asr_provider':'other'},
                            {'rtc_app_id':'short'},{'ark_key':'sensitive text'},{'rtc_budget':10001}):
                with self.subTest(settings=list(invalid)), self.assertRaises(ValueError) as caught:
                    pc.save(file,invalid)
                self.assertNotIn('sensitive text',str(caught.exception))
                self.assertFalse(file.exists())
            for raw in (b'{"schema_version":2}', b'null', b'{', b'{"ark_key":"private","ark_key":"other"}', b'\xff'):
                file.write_bytes(raw)
                with self.assertRaises(ValueError):pc.load(file)

    def test_legacy_keys_are_protected_on_save_and_foreign_user_keeps_public_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            file=Path(directory)/pc.FILENAME
            original={'caller_name':'本地测试','ark_key':'fixture-only'}
            file.write_text(json.dumps(original),encoding='utf8')
            warnings=[]
            self.assertEqual(pc.load(file,warnings=warnings),original)
            self.assertTrue(warnings)
            pc.save(file,original)
            self.assertNotIn('fixture-only',file.read_text(encoding='utf8'))
            self.assertEqual(pc.load(file),original)
            protected=file.read_bytes()
            with patch('backend.storage.credential_store._dpapi',side_effect=OSError):
                warnings=[]
                self.assertEqual(pc.load(file,warnings=warnings),{'caller_name':'本地测试'})
                self.assertTrue(warnings)
                with self.assertRaises(ValueError):pc.save(file,original)
                self.assertEqual(file.read_bytes(),protected)

    def test_device_binding_survives_reordering_and_refuses_ambiguous_names(self):
        saved = pc.device_name(2,[{'id':2,'name':'Virtual Mic · Windows WASAPI'}])
        changed = [{'id':2,'name':'Other Input · Windows WASAPI'},{'id':12,'name':saved}]
        self.assertEqual(pc.device_id(saved,changed),12)
        self.assertIsNone(pc.device_id(saved,changed[:1]))
        duplicated = [*changed,{'id':14,'name':saved}]
        self.assertIsNone(pc.device_id(saved,duplicated))
        with self.assertRaises(ValueError):pc.device_name(12,duplicated)
        with self.assertRaises(ValueError):pc.device_name(999,changed)
        self.assertEqual(pc.device_name(None,changed),'')
