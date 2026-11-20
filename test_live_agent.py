"""Protocol and consent-boundary checks. No sound driver or network is used."""
import base64
import json
import os
import queue
import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import live_agent


class Socket:
    def __init__(self):
        self.incoming = queue.Queue()
        self.cancelled = threading.Event()
        self.sent = []

    def recv(self):
        event = self.incoming.get(timeout=.1)
        return json.dumps(event) if event is not None else ""

    def send(self, encoded):
        event = json.loads(encoded)
        self.sent.append(event)
        if event["type"] == "response.cancel":
            self.cancelled.set()

    def abort(self):
        self.incoming.put(None)

    def settimeout(self, seconds):
        pass

    def close(self, timeout):
        pass


class RealtimeTests(unittest.TestCase):
    def test_websocket_opens_for_chosen_workspace_and_handles_interruptions(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                socket = Socket()
                api = SimpleNamespace(create_connection=Mock(return_value=socket),
                                      WebSocketTimeoutException=queue.Empty)
                sd = Mock()
                sd.RawInputStream.side_effect = lambda **options: nullcontext()
                sd.RawOutputStream.side_effect = lambda **options: nullcontext()
                stopped = threading.Event()
                agent = live_agent.LiveAgent(3, 7, "产品已发布",
                    lambda msg: stopped.set() if "已停止" in msg else None,
                    key="form-key" if explicit else " ", workspace_id="form-id" if explicit else "")
                audio_delta = {"type": "response.audio.delta", "response_id": "sample",
                               "delta": base64.b64encode(b"abcd").decode()}
                events = [{"type": "session.created"}, {"type": "session.updated"},
                          {"type": "response.created", "response": {"id": "sample"}},
                          audio_delta, {"type": "input_audio_buffer.speech_started"}, audio_delta]
                for event in events:
                    socket.incoming.put(event)
                env = {"DASHSCOPE_API_KEY": "env-key", "DASHSCOPE_WORKSPACE_ID": "env-id"}
                with patch.dict(os.environ, env), patch.dict("sys.modules", {"websocket": api}), \
                     patch.object(live_agent, "_sound", return_value=sd):
                    try:
                        agent.start()
                        self.assertTrue(socket.cancelled.wait(3))
                        self.assertTrue(agent.running)
                        route = api.create_connection.call_args
                        chosen = "form" if explicit else "env"
                        self.assertIn(f"://{chosen}-id.cn-beijing.maas.aliyuncs.com/", route.args[0])
                        self.assertEqual(route.kwargs["header"], [f"Authorization: Bearer {chosen}-key"])
                        self.assertEqual(sd.RawInputStream.call_args.kwargs["device"], 3)
                        self.assertEqual(sd.RawOutputStream.call_args.kwargs["device"], 7)
                        self.assertEqual(socket.sent[0]["type"], "session.update")
                    finally:
                        agent.stop()
                    self.assertTrue(stopped.wait(3))
                    self.assertFalse(agent.running)
                    self.assertEqual(agent._output, b"")

    def test_invalid_workspace_stops_before_opening_devices_or_network(self):
        agent = live_agent.LiveAgent(1, 2, "", lambda msg: None,
                                     key="dummy", workspace_id="x.invalid/?x=")
        with patch.object(live_agent, "_sound") as sound:
            with self.assertRaises(ValueError):
                agent.start()
            sound.assert_not_called()

    def test_server_refusal_disables_running_without_ever_capturing_audio(self):
        socket = Socket()
        socket.incoming.put({"type":"error","error":{"code":"Denied"}})
        api = SimpleNamespace(create_connection=Mock(return_value=socket),
                              WebSocketTimeoutException=queue.Empty)
        sd = Mock()
        done = threading.Event()
        errors = []
        def status(msg):
            errors.append(msg)
            done.set()
        agent = live_agent.LiveAgent(0, 1, "", status, key="k", workspace_id="w")
        with patch.dict("sys.modules", {"websocket": api}), patch.object(live_agent, "_sound", return_value=sd):
            agent.start()
            self.assertTrue(done.wait(3))
            self.assertFalse(agent.running)
            self.assertIn("Denied", errors[-1])
            sd.RawInputStream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
