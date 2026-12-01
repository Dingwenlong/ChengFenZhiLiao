import csv
import tempfile
import time
import tkinter as tk
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from desktop import App
from ai_service import FIELDS


class DesktopFlow(unittest.TestCase):
    def test_no_real_calls_import_to_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            root = tk.Tk()
            root.withdraw()
            self.addCleanup(root.destroy)
            app = App(root, folder)
            self.addCleanup(setattr, app, 'exit_in_progress', True)
            filename = folder / 'fixture.csv'
            with filename.open('w', encoding='utf-8-sig', newline='') as stream:
                csv.writer(stream).writerows([['姓名','手机号'], ['虚构样本','13800000001']])
            app.db.import_file(filename)
            self.assertEqual(app.db.make_queue(), 0)
            contact = app.db.contacts()[0]
            app.db.set_permission(contact['id'], 'allowed', '自动化测试虚构授权')
            app.plan()
            app.dial_mode.set('手动拨号')
            with patch('desktop.messagebox.askyesno', return_value=True), patch.object(app,'copy_phone'), patch('desktop.os.startfile') as no_external:
                app.dial(True)
                call = app.active
                with self.assertRaises(ValueError): app.start_record()
                app.consent()
                app.revoke()
                self.assertFalse(app.db.get_call(call)['recording_consent'])
                app.consent()
                # Simulate the already validated recorder contract, keeping the test entirely offline.
                audio = app.recorddir / 'fixture.wav'
                with wave.open(str(audio),'wb') as w:
                    w.setparams((2,2,16000,0,'NONE','not compressed')); w.writeframes(bytes(6400))
                app.db.attach_recording(call,audio)
                app.auto_analyze.set(True);app.key.set('offline-test');app.wid.set('fixture-space')
                text='[00:00-00:01 客户] 请发产品资料。'
                facts={field:{'value':None,'evidence':None} for field in FIELDS}
                facts['needs']={'value':'想了解产品','evidence':'请发产品资料。'}
                with patch('desktop.transcribe',return_value=text) as asr, patch('desktop.analyze',return_value=facts) as model:
                    app.outcome.set('接通并结束'); app.finish()
                    deadline=time.monotonic()+4
                    while app.cloud_busy and time.monotonic()<deadline:
                        root.update();time.sleep(.03)
                    self.assertFalse(app.cloud_busy)
                    asr.assert_called_once_with(audio,'offline-test','fixture-space')
                    model.assert_called_once_with(text,'offline-test','fixture-space',purpose='product')
                app.ht.selection_set(str(call));app.show_detail()
                self.assertIn('请发产品资料。',app.detail.get('1.0','end'))
                self.assertEqual(app.db.get_call(call)['analysis'],facts)
                app.purge()
                self.assertFalse(audio.exists());self.assertEqual(app.db.get_call(call)['analysis'],{})
                no_external.assert_not_called()


if __name__=='__main__':unittest.main()
