"""A1 离线回放。合成时间线及 PCM，无设备、模型、真实录音或持久化。"""
import base64
from collections import deque
import threading
import unittest
from unittest.mock import Mock, patch

from engine import asr
from engine.capture import without_playback
from engine.workspace import Workspace
from tests.test_audio061 import Recognizer, SILENT, VOICE


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.stopped = threading.Event()
        self.delivered = threading.Event()
        self.now = 100.
        self.w = Workspace(self.emit, recognizer=Recognizer, history=Mock(), agent=Mock())
        self.w._now = lambda: self.now
        self.addCleanup(self.w.close)

    def emit(self, event):
        self.events.append(event)
        if event["event"] == "stopped":
            self.stopped.set()
        if event["event"] == "turn":
            self.delivered.set()

    def send(self, cmd, **fields):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **fields))

    def start(self, source="both"):
        self.events.clear()
        self.delivered.clear()
        self.send("start", source=source)
        self.now += 10
        return self.w.asr

    def stop(self, cmd="stop"):
        self.stopped.clear()
        self.send(cmd)
        self.assertTrue(self.stopped.wait(2))
        self.assertFalse(self.w.deferred_mic)
        self.w.history.save.assert_not_called()

    def turns(self):
        return [e for e in self.events if e["event"] == "turn"]

    def replay(self, source, rows, *, reverse=False, gap=None):
        """每组独立开停。逐条比较输入、按时间投影的原话与发给客户端的采集信息。"""
        base = self.now
        lane = self.start(source)
        if gap:
            self.send("gap", channel=gap, receivedAt=base+1)
            self.send("pcm", channel=gap, receivedAt=base+1.1, data=SILENT)
        for channel, text, start, end, _ in reversed(rows) if reverse else rows:
            lane.heard(channel, text, (base+start, base+end))
        self.stop()
        events = {e["turn"]["id"]: e for e in self.turns()}
        self.assertEqual(len(events), len(rows))
        self.assertEqual(len(self.turns()), len(rows))
        ordered = self.w.ordered(e["turn"] for e in events.values())
        for turn, (channel, text, start, end, speaker) in zip(ordered, rows, strict=True):
            i = turn["id"]
            event = events[i]
            self.assertEqual((turn["text"], turn["speaker"]), (text, speaker))
            self.assertEqual((event["start"], event["end"]), (base+start, base+end))
            self.assertEqual(event["channel"], channel)
            self.assertEqual(event["captureId"], self.w.turn_epochs[i])
            self.assertEqual(event["segment"], self.w.segment)
            self.assertEqual(event["sid"], self.w.sid)
            self.assertFalse({"start", "end", "channel", "captureId"} & turn.keys())
        first, second = [events[t["id"]] for t in ordered]
        self.assertEqual(first["captureId"] != second["captureId"], bool(gap))
        if gap or first["channel"] != second["channel"] or first["end"] > second["start"]:
            self.assertEqual(second["groupStartId"], second["turn"]["id"])
        self.assertFalse(any(e["event"] == "pending" for e in self.events))

    # 六种来源和身份场景各五组；每组两条原片段。覆盖零间隔、乱序及跨代次。
    def test_dual_source(self):
        for i, pause in enumerate((0, .02, .2, .8, 2.4)):
            with self.subTest(pause=pause):
                self.replay("both", [("system", "请确认", .1, .6, "other"),
                                     ("mic", "请确认", .6+pause, 1.1+pause, "me")],
                            reverse=bool(i % 2))

    def test_microphone_only(self):
        for i, pause in enumerate((0, .1, .6, 1.2, 3)):
            with self.subTest(pause=pause):
                self.replay("mic", [("mic", "我来负责", .1, .6, "room"),
                                    ("mic", "好", .6+pause, 1+pause, "room")],
                            reverse=bool(i % 2))

    def test_system_only(self):
        for i, pause in enumerate((0, .2, .48, 1.8, 3.5)):
            with self.subTest(pause=pause):
                self.replay("system", [("system", "前提", .2, .7, "other"),
                                       ("system", "补充", .7+pause, 1+pause, "other")],
                            reverse=bool(i % 2))

    def test_same_source_different_voices_do_not_infer_names_or_drop_repeats(self):
        for i, text in enumerate(("同意", "不同意", "一万", "I can", "小周来确认")):
            with self.subTest(text=text):
                self.replay("system", [("system", text, .1, 1.8, "other"),
                                       ("system", text, .4, .9, "other")],
                            reverse=bool(i % 2))

    def test_overlap_keeps_both_originals(self):
        for i, (original, response) in enumerate((
                ("都可以", "都不可以"), ("15万", "1.5万"), ("5%", "50%"),
                ("我来", "我来。"), ("We can", "We can't"))):
            with self.subTest(original=original):
                self.replay("both", [("system", original, .2, .9, "other"),
                                     ("mic", response, .24, .86, "room")],
                            reverse=bool(i % 2))
                mic = next(e for e in self.turns() if e["channel"] == "mic")
                self.assertEqual(mic["suspectedEcho"], original == "我来")

    def test_switch_device_reorders_late_old_span_but_never_joins_it(self):
        for source, channel, gap in (
                ("mic", "mic", "mic"), ("system", "system", "system"),
                ("both", "system", "mic"), ("both", "system", "system"),
                ("both", "mic", "mic")):
            with self.subTest(source=source, channel=channel, gap=gap):
                # 即使选择双路，本组也没有任何系统帧证明麦克风是本人。
                who = "other" if channel == "system" else "room"
                self.replay(source, [(channel, "原设备", .5, 1, who),
                                     (channel, "新设备", 1.1, 1.5, who)], gap=gap, reverse=True)

    def test_short_playback_either_decoder_first_with_unrelated_late_sentence(self):
        for first in ("system", "mic"):
            for text in ("嗯", "我来", "没问题", "十五万", "−15.5%", "OK"):
                with self.subTest(first=first, text=text):
                    base = self.now
                    lane = self.start()
                    span = (base+.1, base+.3)
                    lane.heard(first, text, span)
                    lane.heard("system", "下一段", (base+2, base+3))
                    lane.heard("mic" if first == "system" else "system", text, span)
                    self.stop()
                    self.assertEqual(len(self.turns()), 3)
                    mic = next(e for e in self.turns() if e["channel"] == "mic")
                    self.assertEqual((mic["turn"]["speaker"], mic["turn"]["text"]), ("room", text))
                    self.assertTrue(mic["suspectedEcho"])
                    ids = {e["turn"]["id"] for e in self.turns()}
                    self.assertEqual(self.w.turn_echoes & ids, {mic["turn"]["id"]})
                    self.assertFalse(any(e["event"] == "echo" for e in self.events))

    def test_keep_near_matches_signed_amounts_negation_and_late_human_repeat(self):
        for original, response in (
                ("明天可以按时交付", "明天不可以按时交付"),
                ("明天可以按时交付", "明天可以延时交付"),
                ("今天确认批准这笔款项", "今天确认否决这笔款项"),
                ("计划转入的资金是15万", "计划转入的资金是1.5万"),
                ("计划转入的资金是15万", "计划转入的资金是−15万"),
                ("计划转入的资金是15万", "计划转入的资金是- 15万"),
                ("计划转入的资金是5万", "计划转入的资金是.5万"),
                ("计划转入的资金是15万", "计划转入的资金是$15万"),
                ("计划转入的资金是15", "计划转入的资金是15,000"),
                ("预计收入为十五万", "预计收入为十五万亿"),
                ("We can deliver it", "We can't deliver it")):
            with self.subTest(response=response):
                for end in (3, 3.6):
                    self.assertEqual(without_playback((response, (1, end)), (original, (1, 3))), response)
        phrase = "我可以在周五前交付"
        lane = self.start()
        lane.heard("system", phrase, (101, 103))
        lane.heard("mic", phrase, (101.3, 103.3))
        lane.heard("mic", phrase, (103.3, 105.3))
        self.stop()
        self.assertEqual([t["text"] for t in self.w.turns], [phrase] * 3)
        self.assertEqual([t["speaker"] for t in self.w.turns], ["other", "room", "me"])
        self.assertEqual(self.w.turn_echoes, {2})

    def test_gap_must_not_remove_aligned_long_sentence(self):
        lane = self.start()
        text = "本周由我们负责后续工作"
        self.send("gap", channel="system", receivedAt=101.9)
        lane.heard("system", text, (101, 102))
        lane.heard("mic", text, (101, 102))
        self.stop()
        first, second = self.turns()
        self.assertNotEqual(first["captureId"], second["captureId"])
        self.assertEqual(second["turn"]["speaker"], "room")
        self.assertEqual(second["turn"]["text"], text)
        self.assertFalse(second["suspectedEcho"])

    def test_unclocked_unknowns_are_separate_and_cannot_fabricate_timing(self):
        lane = self.start()
        invalid_spans = (None, True, ["x", "y"], (101, 100), (101, 101), (-1, 1), (101, 10**400),
                         (False, 102), (101, float("inf")), (float("nan"), 102))
        for invalid in invalid_spans:
            lane.heard("mic", "确认", invalid)
        self.stop()
        turns = self.turns()
        self.assertEqual(len(turns), len(invalid_spans))
        self.assertEqual(len({e["captureId"] for e in turns}), len(invalid_spans))
        for event in turns:
            self.assertEqual((event["start"], event["end"]), (self.now, self.now))
            self.assertEqual(event["turn"]["speaker"], "room")
            self.assertEqual(event["groupStartId"], event["turn"]["id"])

    def test_equal_onsets_use_stable_ids_and_keep_chronological_end_for_selection(self):
        lane = self.start("system")
        lane.heard("system", "刚才的问题", [102, 104])
        lane.heard("system", "接话", (102, 103))
        lane.heard("system", "接话", (102, 103))  # 同一回调重放
        lane.heard("system", "开场", (101, 105))
        lane.heard("system", "刚才的问题", (102, 104))  # 乱序重放
        lane.heard("mic", "错误通道", (105, 106))
        self.assertEqual([t["id"] for t in self.w.ordered(reversed(self.w.turns))], [3, 1, 2])
        self.assertEqual(self.w.turn_times, {1: 104, 2: 103, 3: 105})
        self.assertEqual(self.w._latest_at(104), 1)
        self.stop()

    def test_pause_ignores_late_old_decoder_and_clears_echo_reference(self):
        old = self.start()
        text = "我们会负责后续安排"
        old.heard("system", text, (109, 110))
        self.stop("pause")
        self.send("resume")
        old.heard("mic", "旧回调", (110, 110.2))
        self.w.asr.heard("mic", text, (110, 111))
        self.stop()
        first, second = self.turns()
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertNotEqual(first["captureId"], second["captureId"])
        self.assertEqual(first["segment"], second["segment"])
        self.assertFalse(second["suspectedEcho"])
        self.assertFalse(self.w.played)

    def test_eviction_and_reset_drop_in_memory_indexes(self):
        self.w.turns = deque(maxlen=3)
        lane = self.start()
        lane.heard("system", "确定", (101, 102))
        lane.heard("mic", "确定", (101, 102))
        self.assertEqual(self.w.turn_echoes, {2})
        for i in range(5):
            lane.heard("system", str(i), (103+i, 104+i))
        self.stop()
        self.assertFalse(self.w.turn_echoes)
        for index in (self.w.turn_times, self.w.turn_starts, self.w.turn_channels, self.w.turn_epochs):
            self.assertEqual(set(index), {5, 6, 7})
        self.send("reset")
        for index in (self.w.turn_times, self.w.turn_starts, self.w.turn_channels, self.w.turn_epochs):
            self.assertFalse(index)

    def test_pcm_decoder_order_preserves_interjection_selection_and_history(self):
        self.enterContext(patch.object(asr, "_ensure_model", return_value="test"))
        decode = self.enterContext(patch.object(asr, "_decode"))
        self.w.recognizer = None
        self.w.history.save.return_value = "saved"
        tail = "怎么分配？"
        for remote, reply, offset, echo in (
                ("总共十五万，", "不是十五万", .06, False),
                ("总共十五万，", "总共十五万", .18, True),
                ("总共十五万，", "总共五十万", 0, False),
                ("", "不是十五万", .06, False)):
            for order in (("mic", "system"), ("system", "mic")):
                with self.subTest(reply=reply, remote=remote, order=order):
                    self.events.clear()
                    self.stopped.clear()
                    base = self.now
                    words = {"mic": reply, "system": remote}
                    decode.side_effect = [*(words[c] for c in order), tail]
                    self.send("start", source="both", keep=True)
                    worker = self.w.asr
                    self.now += 5
                    # 同一组有声帧和静音端点，只切换入队顺序。用实际分帧和解码回调。
                    with self.w.lock:
                        for i in range(15):
                            for channel in order:
                                at = base + 1 + i/10 + (offset if channel == "mic" else 0)
                                self.send("pcm", channel=channel, receivedAt=at, data=VOICE if i < 10 else SILENT)
                        for i in range(10):
                            self.send("pcm", channel="system", receivedAt=base+2.5+i/10, data=VOICE)
                    self.send("stop")
                    self.assertTrue(self.stopped.wait(2))
                    worker._worker.join(2)
                    self.assertFalse(worker._worker.is_alive())
                    saved = self.w.history.save.call_args.args[1]
                    self.assertEqual([row["text"] for row in saved], list(filter(None, (remote, reply, tail))))
                    mic = next(row for row in saved if row["channel"] == "mic")
                    self.assertEqual((mic["speaker"], mic["suspectedEcho"]), ("room", echo))
                    event = next(e for e in reversed(self.events) if e.get("turn", {}).get("id") == mic["id"])
                    self.assertEqual(event["suspectedEcho"], echo)
                    target = self.w.find_turn(saved[-1]["id"])
                    selected = self.w._selection(target, None, {}, None)
                    self.assertEqual([row["text"] for row in selected], [remote, tail] if echo else [tail])
                    self.assertEqual(mic["id"] in {t["id"] for t in self.w._range_order(target)}, not echo)

    def test_late_system_text_cannot_override_edits_or_distinct_speech(self):
        for reply, correct in (("不可以", False), ("可以", True), ("可以", False)):
            with self.subTest(reply=reply, correct=correct):
                base = self.now
                lane = self.start()
                phrase = (reply, (base+1.06, base+2.06))
                lane.heard("mic", *phrase)
                self.w.commit_mic(self.w.sid, phrase)  # 确定性结束等待窗口
                [mic] = self.turns()
                self.assertFalse(mic["suspectedEcho"])
                i = mic["turn"]["id"]
                if correct:
                    self.send("correct", id=i, speaker="me")
                lane.heard("system", "可以", (base+1, base+2))
                self.stop()
                self.assertEqual(i in self.w.turn_echoes, not correct and reply == "可以")
                self.assertEqual(mic["turn"]["text"], reply)
                self.assertEqual(self.w.find_turn(i)["speaker"], "me" if correct else "room")

    def test_pcm_clock_before_decoder_and_unfinished_system_speech(self):
        # 系统声仍在说话，麦克风先自然断句。只替换模型，不强制 flush，不等系统转写。
        self.enterContext(patch.object(asr, "_ensure_model", return_value="test"))
        self.enterContext(patch.object(asr, "_decode", return_value="我来"))
        self.w.recognizer = None
        worker = self.start()
        self.addCleanup(worker._worker.join, 2)
        self.addCleanup(worker.close)
        self.send("pcm", channel="system", receivedAt=101, data=VOICE)
        self.send("pcm", channel="system", receivedAt=101.1, data=VOICE)
        for i in range(2):
            self.send("pcm", channel="mic", receivedAt=101+i/10, data=VOICE)
        self.send("pcm", channel="mic", receivedAt=101.56, data=base64.b64encode(bytes(640*23)).decode())
        self.assertFalse(worker._pending or self.delivered.is_set())
        self.send("pcm", channel="mic", receivedAt=101.58, data=base64.b64encode(bytes(640)).decode())
        self.assertTrue(self.delivered.wait(2))
        self.assertFalse(self.w.deferred_mic)
        [mic] = self.turns()
        self.assertEqual(mic["channel"], "mic")
        self.assertEqual(mic["turn"]["speaker"], "room")
        self.assertFalse(mic["suspectedEcho"])  # 此时只有系统有声区间，没有系统文字
        self.assertAlmostEqual(mic["start"], 100.9)
        self.assertAlmostEqual(mic["end"], 101.1)
        self.stop()
        worker._worker.join(2)
        self.assertFalse(worker._worker.is_alive())
        self.assertFalse(worker.system_intervals())
        self.assertEqual([e["channel"] for e in self.turns()], ["mic", "system"])
        [updated] = [e for e in self.events if e["event"] == "corrected"]
        self.assertEqual(updated["turn"]["id"], mic["turn"]["id"])
        self.assertTrue(updated["suspectedEcho"])

    def test_contiguous_hard_cut_roundoff_does_not_create_false_overlap(self):
        stream = asr._Channel()
        raw = base64.b64decode(VOICE) * 96
        intervals = []
        for offset in range(0, len(raw), 1153):
            block = raw[offset:offset+1153]
            stream.received_at = 10000 + (offset+len(block))/32000
            for _ in stream.feed(block):
                intervals.append(stream.interval)
        self.assertIsNotNone(stream.flush())
        self.assertEqual(intervals, [(10000., 10009.)])
        self.assertEqual(stream.interval[0], intervals[0][1])
        self.assertAlmostEqual(stream.interval[1], 10009.6)
