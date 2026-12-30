import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from backend.integrations import voices
from scripts import prepare_voices as package


ELECTRON = Path(__file__).resolve().parents[1] / 'electron'
CSC = Path(os.environ.get('WINDIR','')) / 'Microsoft.NET' / 'Framework' / 'v4.0.30319' / 'csc.exe'


def model_archive(prefix, files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:bz2') as archive:
        for name in files:
            content = name.encode()
            member = tarfile.TarInfo(prefix+'/'+name)
            member.size = len(content)
            archive.addfile(member,io.BytesIO(content))
    return buffer.getvalue()


class VoicePackagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / '.voice-model'
        self.output.mkdir()
        (self.output / 'speakers.txt').write_bytes(b'previous')
        self.tts = model_archive(package.MODEL,package.FILES)
        self.asr = model_archive('./'+package.ASR_MODEL,package.ASR_FILES)
        self.enterContext(patch.multiple(package, SHA256=hashlib.sha256(self.tts).hexdigest(),
                                         ASR_SHA256=hashlib.sha256(self.asr).hexdigest()))

    def prepare(self, asr=None):
        def fetch(url, *, timeout):
            self.assertTrue(0 < timeout <= 120)
            data = {package.URL:self.tts, package.ASR_URL:self.asr if asr is None else asr}
            return io.BytesIO(data[url])
        with patch.object(package.urllib.request,'urlopen',side_effect=fetch) as download:
            package.prepare(self.output)
            self.assertEqual(download.call_count,2)

    def test_replacing_previous_model_matches_release_manifest_and_runtime(self):
        (self.output / 'obsolete.fst').write_bytes(b'previous')
        self.prepare()
        manifest = re.search(r'const\s+VOICE_FILES\s*=\s*(\[[^]]+\])', (ELECTRON/'release.cjs').read_text('utf-8'))
        self.assertIsNotNone(manifest)
        packed = ast.literal_eval(manifest[1])
        actual = [p.relative_to(self.output).as_posix() for p in self.output.rglob('*') if p.is_file()]
        self.assertCountEqual(actual,packed)
        self.assertTrue(set(voices.RULES).issubset(actual))
        self.assertNotIn('speakers.txt',actual)
        with patch.object(voices,'model_dir',return_value=self.output):
            self.assertEqual(voices.local_engine(),'melo')
        self.assertEqual(list(self.root.iterdir()),[self.output])

    def test_second_download_failure_preserves_the_previous_model(self):
        with self.assertRaisesRegex(ValueError,'摘要'):
            self.prepare(asr=b'incomplete')
        self.assertEqual((self.output/'speakers.txt').read_bytes(),b'previous')
        self.assertEqual(list(self.root.iterdir()),[self.output])

    def test_local_archives_can_refresh_a_custom_model_directory_offline(self):
        output = self.root / 'offline'
        output.mkdir()
        (output/'speakers.txt').write_bytes(b'previous')
        tts, asr = self.root/'tts.tar.bz2', self.root/'asr.tar.bz2'
        tts.write_bytes(self.tts)
        asr.write_bytes(self.asr)
        with patch.object(package.urllib.request,'urlopen',side_effect=AssertionError('unexpected download')):
            package.prepare(output,tts,asr)
        self.assertFalse((output/'speakers.txt').exists())
        self.assertEqual((output/'asr'/'model.int8.onnx').read_bytes(),b'model.int8.onnx')

    def test_failed_activation_restores_the_previous_model(self):
        rename = Path.rename
        def fail_install(source, target):
            if source.name=='voices' and target==self.output:
                raise PermissionError('directory busy')
            return rename(source,target)
        with patch.object(Path,'rename',fail_install), self.assertRaises(PermissionError):
            self.prepare()
        self.assertEqual((self.output/'speakers.txt').read_bytes(),b'previous')
        self.assertEqual(list(self.root.iterdir()),[self.output])

    def test_custom_output_with_unrelated_asr_files_is_preserved(self):
        self.output = self.root / 'existing'
        (self.output/'asr').mkdir(parents=True)
        unrelated = self.output / 'asr' / 'notes.txt'
        unrelated.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError,'其他文件'):
            self.prepare()
        self.assertEqual(unrelated.read_bytes(),b'keep')

    def test_recovery_copy_survives_when_both_install_and_rollback_fail(self):
        rename = Path.rename
        def locked(source, target):
            if target == self.output:
                raise PermissionError('target locked')
            return rename(source,target)
        with patch.object(Path,'rename',locked), self.assertRaisesRegex(OSError,'原文件已保存') as error:
            self.prepare()
        copies = list(self.root.glob('*/previous/speakers.txt'))
        self.assertEqual(len(copies),1)
        self.assertEqual(copies[0].read_bytes(),b'previous')
        self.assertIn(str(copies[0].parent),str(error.exception))


@unittest.skipUnless(os.name=='nt' and CSC.is_file(), 'Windows .NET Framework compiler required')
class WindowsLauncherTests(unittest.TestCase):
    def test_launcher_always_targets_its_own_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = json.loads((ELECTRON/'package.json').read_text('utf-8'))
            name = meta['productName']
            probe = root/'Probe.cs'
            probe.write_text('using System.IO; class Probe { static void Main() { Directory.CreateDirectory("started"); } }', 'utf-8')
            launcher = root/'launcher.exe'
            def compile_exe(source, output):
                subprocess.run([CSC,'/nologo','/codepage:65001','/target:winexe','/reference:System.Windows.Forms.dll',
                                '/out:'+str(output),source],check=True,capture_output=True,timeout=20)
            compile_exe(ELECTRON/'Launcher.cs',launcher)
            executable = name+'.exe'
            compile_exe(probe,root/executable)
            for scenario in ('both','versioned'):
                release = root/scenario/'发布版'
                standard = release/name
                versioned = release/meta['version']/name
                versioned.mkdir(parents=True)
                shutil.copyfile(root/executable,versioned/executable)
                expected = versioned
                if scenario=='both':
                    standard.mkdir()
                    shutil.copyfile(root/executable,standard/executable)
                    self.assertNotEqual(standard,expected)
                entry = root/scenario/'launcher.exe'
                shutil.copyfile(launcher,entry)
                subprocess.run([entry],cwd=root,check=True,timeout=8)
                deadline = time.monotonic()+5
                while not (expected/'started').is_dir() and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertTrue((expected/'started').is_dir(),str(expected))
                if scenario=='both':
                    self.assertFalse((standard/'started').exists())
