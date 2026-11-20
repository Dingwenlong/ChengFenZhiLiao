"""Offline checks using generated audio and stub model responses."""

import io
import json
import os
import shutil
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest.mock import patch

import ai_service
import media


class AudioTests(unittest.TestCase):
    def test_gui_workspace_override_and_environment_fallback(self):
        with patch.dict(os.environ, {"DASHSCOPE_WORKSPACE_ID": "w-env-test"}):
            with patch.object(ai_service, "_segments", return_value=[("客户", b"audio")]), patch.object(
                    ai_service, "_complete", return_value="收到") as send:
                ai_service.transcribe(Path("fake.wav"), key="test", workspace_id="w-gui-test")
                self.assertEqual(send.call_args.args[1][1],
                                 "https://w-gui-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions")
            with patch.object(ai_service, "_complete", return_value=json.dumps(dict.fromkeys(ai_service.FIELDS))) as send:
                ai_service.analyze("记录", "test", " ")
                self.assertIn("//w-env-test.cn-beijing.", send.call_args.args[1][1])
            with self.assertRaises(ValueError):
                ai_service.analyze("记录", "test", "fake.host/inject")
        with patch.dict(os.environ, {"DASHSCOPE_WORKSPACE_ID": ""}):
            self.assertEqual(ai_service._settings("test")[1],
                             "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions")

    def test_dshow_uses_only_named_audio_inputs(self):
        stderr = ('[dshow @ 00001] "Webcam" (video)\n'
                  '[dshow @ 00001] "CABLE-A Output (来话)" (audio)\n'
                  '[dshow @ 00001]   Alternative name "@device_cm..."\n'
                  '[dshow @ 00001] "CABLE-B Output (坐席)" (audio)\n')
        self.assertEqual(media.parse_devices(stderr.encode()), ["CABLE-A Output (来话)", "CABLE-B Output (坐席)"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_stereo_recording_path_publishes_distinct_remote_and_agent_channels(self):
        # Replace the hardware only. The production format, stereo join, staging
        # and WAV validation are exercised using a silent caller and an agent tone.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "call.wav"
            recorder = media.Recorder(path, "Caller device", "Agent device")
            command = recorder._command

            def synthetic():
                args = command()
                for i, val in enumerate(args):
                    if val == "dshow":
                        args[i] = "lavfi"
                    if val == "audio=Caller device":
                        args[i] = "anullsrc=r=16000:cl=mono:d=1"
                    if val == "audio=Agent device":
                        args[i] = "sine=frequency=440:sample_rate=16000:duration=1"
                return args

            # A one-second synthetic file completes immediately; emulate a real
            # dshow process which only emits a final WAV after stop is requested.
            import subprocess
            with patch.object(recorder, "_command", side_effect=synthetic), patch.object(
                subprocess.Popen, "wait", side_effect=subprocess.TimeoutExpired("ffmpeg", .45)
            ):
                recorder.start()
            recorder.process.wait(timeout=15)
            recorder.stop()
            with wave.open(str(path)) as wav:
                self.assertEqual((wav.getnchannels(), wav.getframerate()), (2, 16000))
                samples = array("h")
                samples.frombytes(wav.readframes(wav.getnframes()))
                self.assertEqual(max(samples[::2]), 0)
                self.assertGreater(max(samples[1::2]), 0)
            parts = list(ai_service._segments(path))
            self.assertEqual(len(parts), 1)
            self.assertIn("坐席", parts[0][0])
            with wave.open(io.BytesIO(parts[0][1])) as wav:
                self.assertEqual(wav.getnchannels(), 1)
            with self.assertRaises(FileExistsError):
                media.Recorder(path, "Input").start()

    def test_unsupported_quote_becomes_unknown(self):
        transcript = "[00:00-00:20 客户] 我想退款。"
        model = {k: {"value": "明天", "evidence": "明天下午"} for k in ai_service.FIELDS}
        model["needs"] = {"value": "申请退款", "evidence": "我想退款"}
        with patch.object(ai_service, "_complete", return_value=json.dumps(model)):
            output = ai_service.analyze(transcript, "test-placeholder")
        self.assertEqual(output["needs"], model["needs"])
        self.assertEqual(output["follow_up_time"], {"value": None, "evidence": None})


if __name__ == "__main__":
    unittest.main()
