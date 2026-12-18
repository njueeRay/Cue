"""回放脚本的隔离和判定边界。只用内存事件，不启动 Codex、音频设备或 ASR。"""
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from engine import codex_bridge
from scripts import verify_continuity as replay


class ContinuityAudioTests(unittest.TestCase):
    def test_offline_hello_cannot_resolve_installed_codex(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = replay.environment(home, False)
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(Path(codex_bridge._binary()).resolve(), Path("/usr/bin/false").resolve())
                self.assertEqual(Path.home(), home)
                self.assertEqual(Path(os.environ["CODEX_HOME"]).parent, home)

    def test_isolated_home_preserves_explicit_model_and_login_paths(self):
        original = Path.home()
        with TemporaryDirectory() as tmp, patch.dict(os.environ, CUE_MODEL_DIR="~/asr", CODEX_HOME="~/cli"):
            env = replay.environment(Path(tmp), True)
            self.assertEqual(env["HOME"], tmp)
            self.assertEqual(env["CUE_MODEL_DIR"], str(original / "asr"))
            self.assertEqual(env["CODEX_HOME"], str(original / "cli"))

    def test_online_rejects_context_chat_extra_turns_and_mic_before_writing(self):
        proc = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO())
        client = replay.Engine(proc, True)
        for cmd in ("context", "chat", "turn", "ask"):
            with self.subTest(cmd=cmd), self.assertRaises(replay.Failure):
                client.send(cmd, text="私聊内容")
        audio = (dict(system=bytes(replay.FRAME), mic=b"\x01" * replay.FRAME), replay.FRAME)
        with self.assertRaises(replay.Failure):
            replay.play(client, audio, "system", replay.QUESTION, 1)
        self.assertEqual(proc.stdin.getvalue(), b"")

    def test_online_fallback_and_wrong_serial_never_count_as_success(self):
        pending = dict(serial=5, focus=1, action="cue", automatic=True, online=True)
        for serial, provider in ((5, "local"), (4, "codex")):
            result = dict(event="result", serial=serial, focus=1,
                          result=dict(headline="固定回答", provider=provider))
            client = SimpleNamespace(sid=2, online=True, automatic=[],
                                     wait=Mock(side_effect=[(1, pending), (2, result)]))
            with self.subTest(serial=serial, provider=provider), patch.object(replay, "report"), \
                    patch.object(replay, "play", return_value=0), self.assertRaises(replay.Failure):
                replay.prompt(client, None, replay.QUESTION, 1)
            self.assertFalse(client.automatic)
