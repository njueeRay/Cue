"""现场故障回归。只用构造文本、模拟设备和明确给出的测试题。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.asr import _weak_fragment
from engine.live_check import Check, MY_LINE, QUESTION
from engine.session import Session, without_playback
from tests.test_asr import tone
from tests.test_session import FakeSpeech


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.s = Session(self.events.append, recognizer=FakeSpeech)
        self.addCleanup(self.s.reset)
        self.s.start(dict(source="both"))
        self.sid = self.s.sid

    def heard(self, channel, text, start=1, end=4):
        self.s.heard(self.sid, channel, text, (start, end))

    def test_overlapping_playback(self):
        self.heard("system", QUESTION)
        self.heard("mic", QUESTION.replace("问", "问，"), 1.08, 4.1)
        self.assertEqual(len(self.s.turns), 1)
        self.assertEqual(self.events[-1]["event"], "echo")
        self.assertFalse(self.events[-1]["partial"])

    def test_mic_wins_decoder_race_then_drain(self):
        self.heard("mic", QUESTION)
        self.heard("system", QUESTION)
        self.s.handle(dict(cmd="stop", sid=self.sid))
        self.assertFalse(self.s.deferred_mic)
        self.assertEqual([t["speaker"] for t in self.s.turns], ["other", "other"])
        self.assertTrue(any(e["event"] == "echo" for e in self.events))

    def test_keep_immediate_reply_with_same_mic_endpoint(self):
        self.heard("system", QUESTION, 42.859, 45.804)
        self.heard("mic", QUESTION + MY_LINE, 42.879, 49.724)
        self.assertEqual([t["text"] for t in self.s.turns], [QUESTION, MY_LINE])
        self.assertTrue(any(e.get("partial") for e in self.events))

    def test_repeated_words_or_changed_numbers_and_polarity_are_not_echo(self):
        for a, b in [("这个项目周五可以验收", "这个项目周四可以验收"),
                     ("这个项目周五可以验收", "这个项目周五不可以验收"),
                     ("确认是12月15号交付", "确认是12月16号交付"),
                     ("We can deliver by Friday", "We cannot deliver by Friday")]:
            self.assertEqual(without_playback((b, (1, 4)), (a, (1, 4))), b)
        for interval in [(4.1, 7.1), (2.5, 5.5)]:
            self.assertEqual(without_playback((QUESTION, interval), (QUESTION, (1, 4))), QUESTION)

    def test_reset_cancels_pending_mic(self):
        self.heard("mic", MY_LINE)
        self.assertTrue(self.s.deferred_mic)
        self.s.reset()
        self.s.commit_mic(self.sid, (MY_LINE, (1,4)))
        self.assertFalse(self.s.turns or self.s.deferred_mic)

    def test_weak_fragment_filter_is_narrow(self):
        self.assertTrue(_weak_fragment("mic", "嗯。", tone(500)))
        self.assertFalse(_weak_fragment("mic", "可以。", tone(1200)))
        self.assertFalse(_weak_fragment("system", "是。", tone(500)))
        self.assertFalse(_weak_fragment("mic", "周五验收。", tone(500)))


class CheckTests(unittest.TestCase):
    def check_mode(self, **kwargs):
        folder = self.enterContext(TemporaryDirectory())
        check = Check(lambda _: None, path=Path(folder)/"log", **kwargs)
        self.addCleanup(check.out.close)
        self.addCleanup(check.reset)
        check.recognizer = FakeSpeech
        check.authenticated = True
        return check

    def test_playback_probe_restricts_source_and_network(self):
        check = self.check_mode(playback_only=True)
        with patch.object(check, "probe") as probe:
            check.handle(dict(cmd="hello"))
            check.handle(dict(cmd="models"))
            probe.assert_not_called()
        check.handle(dict(cmd="start", source="both", online=True, auto=True, keep=True, notes="私有文字"))
        self.assertEqual(check.source, "system")
        self.assertFalse(check.online or check.auto or check.keep or check.notes)
        check.handle(dict(cmd="play", sid=check.sid))
        self.assertFalse(check.armed)
        check.heard(check.sid, "system", "今天私有文字去哪里了？")
        self.assertIsNone(check.timer)
        self.assertNotIn("私有文字", check.path.read_text())
        self.assertEqual(check.path.stat().st_mode & 0o777, 0o600)

    def test_diagnostic_accepts_discontinuity_for_the_affected_lane(self):
        check = self.check_mode(playback_only=True)
        check.handle(dict(cmd="start"))
        with patch.object(check.asr, "discontinuity", create=True) as split:
            check.handle(dict(cmd="gap", channel="system", sid=check.sid, dropped=True))
            split.assert_called_once_with("system")
        self.assertEqual(check.asr_issues, 1)

    def test_no_unexpected_automatic_requests_or_transcripts_in_metrics(self):
        check = self.check_mode()
        check.handle(dict(cmd="start", online=False, keep=True, notes="私有文字"))
        check.heard(check.sid, "system", QUESTION)
        self.assertIsNone(check.timer)
        check.armed = True
        check.heard(check.sid, "system", "请问私有文字应该怎么处理？")
        self.assertIsNone(check.timer)
        raw = check.path.read_text()
        self.assertNotIn("私有文字", raw)
        self.assertNotIn(QUESTION, raw)
        self.assertEqual(sum(json.loads(r)["event"] == "would_trigger_local_only" for r in raw.splitlines()), 2)

    def test_only_known_question_can_reach_codex(self):
        check = self.check_mode()
        with patch("engine.live_check.suggest") as generate:
            with self.assertRaises(ValueError):
                check.generate_check(online=True, focus=QUESTION + "私有文字")
            generate.assert_not_called()
            check.generate_check(online=True, focus=QUESTION, goal="a", notes="b", turns=[{"text":"私有文字"}])
            sent = generate.call_args.kwargs
            self.assertEqual(sent["turns"], [dict(speaker="other", text=QUESTION)])
            self.assertFalse(sent["goal"] or sent["notes"])
