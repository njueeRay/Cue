"""纯合成音测试。CUE_TEST_LOCAL_ASR=1 时另测 macOS 本地中文语音与真实模型。"""

import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave
import weakref

import numpy as np

from engine import asr


def tone(amplitude=2000, frequencies=(220, 440, 660)):
    t = np.arange(1600) / 16000
    wave = np.mean([np.cos(2 * np.pi * f * t) for f in frequencies], axis=0)
    return (amplitude * wave).astype("<i2").tobytes()


def segment(text, silence=0.01, score=-0.1, ratio=1.0):
    return SimpleNamespace(text=text, no_speech_prob=silence,
                           avg_logprob=score, compression_ratio=ratio)


class ASRTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.model = Mock()
        self.model.transcribe.return_value = ([segment(" 你好 ")], None)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.enterContext(patch.object(asr, "_model", None))
        self.enterContext(patch.dict(os.environ, CUE_MODEL_DIR="mock-whisper"))
        self.load = self.enterContext(patch.object(asr, "_load_whisper", return_value=self.model))

    def start(self, **kwargs):
        def record(*event):
            self.events.append(event)

        instance = asr.WhisperASR(record, record, **kwargs)
        self.addCleanup(instance._worker.join, 3)
        self.addCleanup(self.release.set)
        self.addCleanup(instance.close)
        return instance

    def hold(self, *args, **kwargs):
        self.entered.set()
        if not self.release.wait(4):
            raise TimeoutError
        return self.model

    def drain(self, instance):
        instance.finish()
        instance._worker.join(3)
        self.assertFalse(instance._worker.is_alive())
        self.assertEqual(self.events[-1], ("finished", ""))

    def test_async_load_shared_and_finish_during_loading(self):
        self.load.side_effect = self.hold
        a = self.start()
        self.assertTrue(self.entered.wait(2))
        b = self.start()
        a.feed("mic", tone() * 3)
        a.finish()
        a.feed("system", tone() * 4)
        a.flush()
        b.finish()
        self.release.set()
        for instance in (a, b):
            instance._worker.join(3)
            self.assertFalse(instance._worker.is_alive())
        self.load.assert_called_once()
        self.assertEqual(self.events.count(("finished", "")), 2)
        self.assertEqual(self.events.count(("mic", "你好")), 1)
        self.assertNotIn(("system", "你好"), self.events)

    def test_independent_silence_flush_and_final_only(self):
        self.model.transcribe.side_effect = lambda *a, **kw: (
            iter([segment("请"), segment("介绍")]), None)
        a = self.start()
        a.feed("mic", tone(1000) * 4)
        a.feed("system", tone(3000) * 4 + bytes(16000))
        a.flush()
        a.flush()
        self.drain(a)
        self.assertEqual([s for s, _ in self.events],
                         ["loading", "ready", "system", "mic", "finished"])
        self.assertEqual(self.events[2:4], [("system", "请介绍"), ("mic", "请介绍")])
        first, second = self.model.transcribe.call_args_list
        self.assertEqual(first.kwargs["language"], "zh")
        self.assertTrue(first.kwargs["vad_filter"])
        self.assertGreater(first.args[0].max(), second.args[0].max())
        self.assertEqual(second.args[0].dtype, np.float32)

    def test_noise_dc_click_and_low_confidence(self):
        a = self.start()
        a.feed("mic", bytes(32000) + tone(80) * 10 + b"\x00\x40" * 16000)
        a.feed("system", tone() + bytes(32000))
        a.flush()
        self.model.transcribe.return_value = ([
            segment("静音", silence=0.9), segment("重复", ratio=4),
            segment("幻觉", score=-2), segment("。")], None)
        a.feed("system", tone() * 5)
        self.drain(a)
        self.model.transcribe.assert_called_once()
        self.assertEqual([s for s, _ in self.events], ["loading", "ready", "finished"])

    def test_long_input_fragmentation_and_tail(self):
        a = self.start(language="en")
        data = tone() * 96 + tone()[:100]
        for offset in range(0, len(data), 3001):
            a.feed("mic", data[offset:offset + 3001])
        self.drain(a)
        calls = self.model.transcribe.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].kwargs["language"], "en")
        samples = np.concatenate([call.args[0] for call in calls])
        np.testing.assert_array_equal(samples * 32768, np.frombuffer(data, "<i2"))

    def test_overload_keeps_recent_and_finish_preserves_both_tails(self):
        self.load.side_effect = self.hold
        a = self.start()
        self.assertTrue(self.entered.wait(2))
        for amplitude in range(1000, 6000, 1000):
            a.feed("mic", tone(amplitude) * 3)
            a.flush()
        a.feed("mic", tone(6000) * 3)
        a.feed("system", tone(7000) * 3)
        a.finish()
        self.release.set()
        self.drain(a)
        peaks = [int(call.args[0].max() * 32768) for call in self.model.transcribe.call_args_list]
        self.assertEqual(peaks, [3000, 4000, 5000, 6000, 7000])
        self.assertEqual(sum(s == "warning" for s, _ in self.events), 1)
        self.assertEqual(self.events[-2], ("system", "你好"))

    def test_close_cancels_inflight_and_finished(self):
        def transcribe(*args, **kwargs):
            self.hold()
            return [segment("迟到")], None

        self.model.transcribe.side_effect = transcribe
        a = self.start()
        a.feed("mic", tone() * 3)
        a.flush()
        self.assertTrue(self.entered.wait(2))
        a.feed("system", tone() * 3)
        a.finish()
        a.close()
        a.close()
        a.feed("mic", tone() * 4)
        self.release.set()
        a._worker.join(2)
        self.assertFalse(a._worker.is_alive())
        self.model.transcribe.assert_called_once()
        self.assertEqual([s for s, _ in self.events], ["loading", "ready"])

    def test_close_during_load_suppresses_ready_and_finished(self):
        self.load.side_effect = self.hold
        a = self.start()
        self.assertTrue(self.entered.wait(2))
        a.feed("mic", tone() * 4)
        a.finish()
        a.close()
        self.release.set()
        a._worker.join(2)
        self.assertFalse(a._worker.is_alive())
        self.model.transcribe.assert_not_called()
        self.assertEqual([s for s, _ in self.events], ["loading"])

    def test_load_failure_and_decode_recovery(self):
        self.load.side_effect = [FileNotFoundError("private"), self.model]
        self.drain(self.start())
        self.assertEqual([s for s, _ in self.events], ["loading", "error", "finished"])
        self.model.transcribe.side_effect = [ValueError("private"), ([segment("恢复")], None)]
        a = self.start()
        for channel in ("mic", "system"):
            a.feed(channel, tone() * 3)
        self.drain(a)
        self.assertEqual(self.events[-2], ("system", "恢复"))
        self.assertEqual([s for s, _ in self.events[-3:]], ["warning", "system", "finished"])
        self.assertNotIn("private", str(self.events))


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(asr, "_model", None))

    def test_sense_voice_parameters_and_single_cache(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(asr, "_SENSE_DIR", folder))
        for name in ("model.int8.onnx", "tokens.txt"):
            (folder / name).write_bytes(b"test")
        instances = []
        languages = []

        class Recognizer:
            @classmethod
            def from_sense_voice(cls, **kwargs):
                self.assertTrue(all(ref() is None for ref in instances))
                languages.append(kwargs.pop("language"))
                self.assertEqual(kwargs, dict(model=str(folder / "model.int8.onnx"),
                                              tokens=str(folder / "tokens.txt"),
                                              use_itn=True, num_threads=3))
                model = cls()
                instances.append(weakref.ref(model))
                return model

        fake = SimpleNamespace(OfflineRecognizer=Recognizer)
        with patch.dict("sys.modules", sherpa_onnx=fake):
            for lang in ("zh", "zh", "en", "en", "zh"):
                self.assertEqual(asr._ensure_model(lang, None), "SenseVoice")
        self.assertEqual(languages, ["zh", "en", "zh"])

    def test_fallback_and_explicit_whisper(self):
        with patch.object(asr, "_load_sense_voice") as sense, \
                patch.object(asr, "_load_whisper") as whisper:
            sense.side_effect = [ModuleNotFoundError(), FileNotFoundError()]
            for lang in ("zh", "en"):
                self.assertEqual(asr._ensure_model(lang, None), "Whisper")
                whisper.assert_called_with(asr._SNAPSHOT)
            for lang in ("zh", "en"):
                self.assertEqual(asr._ensure_model(lang, "/custom"), "Whisper")
            self.assertEqual(sense.call_count, 2)
            self.assertEqual(whisper.call_count, 3)
            whisper.assert_called_with("/custom")

    def test_sense_voice_rejects_pure_tones_before_decode(self):
        model = Mock()
        stream = model.create_stream.return_value
        stream.result.text = " 你好 "
        events = []
        with patch.dict(os.environ, CUE_MODEL_DIR=""), \
                patch.object(asr, "_load_sense_voice", return_value=model) as load:
            a = asr.WhisperASR(lambda *args: events.append(args), lambda *_: None)
            self.addCleanup(a.close)
            for hz in (440, 1000):
                a.feed("mic", bytes(3200) + tone(frequencies=(hz,)) * 6 + bytes(16000))
            a.feed("system", tone() * 4)
            a.finish()
            a._worker.join(3)
            self.assertFalse(a._worker.is_alive())
        load.assert_called_once_with("zh")
        model.decode_stream.assert_called_once_with(stream)
        rate, samples = stream.accept_waveform.call_args.args
        self.assertEqual((rate, samples.dtype), (16000, np.float32))
        self.assertEqual(events, [("system", "你好")])

    def test_model_dir_requires_local_tokenizer(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, CUE_MODEL_DIR=folder):
            for name in ("model.bin", "config.json", "vocabulary.txt"):
                (Path(folder) / name).touch()
            with self.assertRaisesRegex(FileNotFoundError, "tokenizer.json"):
                asr._ensure_model("zh", folder)
            (Path(folder) / "tokenizer.json").touch()
            with patch.dict("sys.modules", faster_whisper=Mock()) as modules:
                asr._ensure_model("zh", folder)
                call = modules["faster_whisper"].WhisperModel.call_args
                self.assertEqual(call.args[0], folder)
                self.assertTrue(call.kwargs["local_files_only"])

    @unittest.skipUnless(os.getenv("CUE_TEST_LOCAL_ASR") == "1", "需要本地模型和 Tingting")
    def test_local_mandarin(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            subprocess.run(["/usr/bin/say", "-v", "Tingting", "-o", str(path),
                            "--file-format=WAVE", "--data-format=LEI16@16000",
                            "请介绍一下你最近做过的项目。"], check=True, timeout=20)
            with wave.open(str(path)) as source:
                self.assertEqual((source.getframerate(), source.getnchannels(),
                                  source.getsampwidth()), (16000, 1, 2))
                pcm = source.readframes(source.getnframes())
        texts, states = [], []
        a = asr.WhisperASR(lambda *args: texts.append(args), lambda *args: states.append(args))
        self.addCleanup(a.close)
        a.feed("mic", bytes(32000) + tone(frequencies=(440,)) * 6 + bytes(16000))
        for i in range(0, len(pcm), 3200):
            a.feed("system", pcm[i:i + 3200])
        a.finish()
        a._worker.join(60)
        self.assertEqual([s for s, _ in states], ["loading", "ready", "finished"], states)
        self.assertEqual([channel for channel, _ in texts], ["system"], texts)
        self.assertIn("项目", texts[0][1])
