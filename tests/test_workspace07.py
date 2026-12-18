"""单 Cue 跨阶段、原话投影和操作竞态回放。仅用内存音频与 SDK 替身。"""
import json
import threading
import time
import unittest
from unittest.mock import Mock

from engine.turn_context import _fmt
from engine.turn_policy import is_correction
from tests import test_steer061 as sdk
from tests import test_timing051 as timing
from tests.test_workspace05 import doc


class Delivery(unittest.TestCase):
    def setUp(self):
        # 沿用 SDK 通知路由，以实际发出的 turn/start 和 turn/steer 为准。
        s = self.s = sdk.Steering()
        self.addCleanup(s.doCleanups)
        s.setUp()
        s.agent.prime = Mock()

    def test_live_material_scope_matches_preparation_and_does_not_imply_ownership(self):
        s = self.s
        s.send("context", documents=[doc("a", text="复测由我负责，部署由同事负责。"),
                                      doc("b", "private", "PRIVATE_ONLY")])
        s.send("chat", text="这是我的项目材料，请核对分工。")
        s.at(1)
        s.finish(1, sdk.plan())
        s.at(2)
        s.finish(2, "同事做部署。")
        s.ended()
        s.send("start", source="text")
        s.send("turn", text="你也负责部署吗？")
        s.send("ask", action="latest")
        s.wait(lambda: "live" in s.agent.active)
        request = s.starts["3"]["input"][0]["text"]
        s.finish(3, "我负责复测。")
        self.assertIn("这是我的项目材料", request)
        self.assertIn("部署由同事负责", request)
        self.assertIn("随对话使用", request)
        self.assertNotIn("本人经历", request)
        self.assertNotIn("PRIVATE_ONLY", request)

    def test_search_may_complete_but_no_new_target_after_start(self):
        s = self.s
        s.start()
        s.send("start", source="text")
        s.steer("换成新目标")
        self.assertEqual(s.rows("notice")[-1]["requestId"], "s")
        self.assertFalse(s.rows("steered") or s.rpc("turn/steer"))
        s.web(2, sdk.OLD)
        self.assertIn("DOC_ONLY", s.at(3))
        s.finish(3, "原任务 " + sdk.OLD)
        s.ended()
        s.send("chat", text="新目标")
        fresh = s.at(4)
        self.assertNotIn("DOC_ONLY", fresh)
        self.assertNotIn(sdk.OLD, fresh)
        self.assertNotIn("outputSchema", s.starts["4"])
        s.finish(4, "现场答复")
        s.ended()
        self.assertEqual(len(s.starts), 4)

    def test_cross_phase_inflight_steer_cannot_restart_after_receipt(self):
        s = self.s
        s.start(search=False)
        s.steer()
        s.wait(lambda: s.rpc("turn/steer"))
        s.finish(2, "原任务")
        s.wait(lambda: s.w._chat_run.finished)
        s.send("start", source="text")
        s.confirm()
        s.ended()
        self.assertEqual(len(s.starts), 2)
        self.assertEqual(s.rows("notice")[-1]["serial"], s.w.chat_id)
        self.assertFalse(s.rows("steered"))

    def test_resuming_preparation_does_not_revive_old_retry_or_steer(self):
        s = self.s
        s.start(search=False)
        s.send("start", source="text")
        s.send("stop")
        s.steer()
        s.event(2, "error", willRetry=False, error=dict(message="failed", codexErrorInfo="serverOverloaded"))
        s.ended()
        self.assertFalse(s.rpc("turn/steer") or s.rows("chatFailed")[-1]["retryable"])
        s.send("chat", retry=s.w.chat_id, requestId="retry")
        self.assertEqual(s.rows("notice")[-1]["requestId"], "retry")
        self.assertEqual(len(s.starts), 2)

    def test_changed_context_rejects_native_supplement_without_cancelling_old_reply(self):
        s = self.s
        s.start(search=False)
        s.send("context", goal="另一份计划")
        s.steer()
        self.assertEqual(s.rows("notice")[-1]["requestId"], "s")
        s.finish(2, "旧目标已完成")
        s.ended()
        self.assertFalse(s.rpc("turn/steer") or s.rows("steered"))
        self.assertEqual(s.rows("chatResult")[-1]["text"], "旧目标已完成")


class Live(unittest.TestCase):
    def setUp(self):
        replay = timing.TimingTests()
        self.addCleanup(replay.doCleanups)
        replay.setUp()
        self.send, self.pcm = replay.send, replay.pcm
        self.w, self.events, self.agent = replay.w, replay.events, replay.agent

    def rows(self, event):
        return [row for row in self.events if row["event"] == event]

    def ask(self, action="latest", **fields):
        prior = len(self.rows("result"))
        self.send("ask", action=action, **fields)
        self.w.timer.join(1)
        self.assertEqual(len(self.rows("result")), prior + 1, self.events[-2:])
        return self.agent.cues[-1]["focus"]

    def test_stop_with_waiting_operation_after_finalization_and_stale_cancel(self):
        self.send("start", source="system")
        end = time.monotonic()
        self.pcm(end)
        self.send("ask", action="latest", pressedAt=time.monotonic())
        waiting = self.rows("pending")[-1]
        self.assertEqual(waiting["sourceIds"], [])
        with self.w.lock:
            self.w.asr.heard("system", "问题", (end - .2, end))
            locked = self.rows("pending")[-1]
            self.assertLess(waiting["serial"], locked["serial"])
            self.assertEqual(waiting["operationId"], locked["operationId"])
            self.assertFalse(self.rows("cancelled"))
            old = self.w.timer
            self.send("cancel", serial=waiting["serial"])
            self.assertTrue(self.w.cue_busy)
            self.send("cancel", serial=waiting["serial"], operationId=waiting["operationId"])
            self.assertFalse(self.w.cue_busy)
            self.send("ask", action="latest")
            for bad in (waiting["operationId"], True, None, "bad"):
                self.send("cancel", serial=self.w.serial, operationId=bad)
                self.assertTrue(self.w.cue_busy)
        old.join(1)
        self.w.timer.join(1)
        self.assertEqual([e["operationId"] for e in self.rows("cancelled")], [waiting["operationId"]])
        self.assertEqual([e["operationId"] for e in self.rows("result")], [self.w.serial])

    def test_negation_and_hypothesis_preserve_private_history_and_answer(self):
        self.send("start", source="text")
        self.send("turn", text="怎样优化编译速度？")
        self.ask()
        self.send("chat", text="保留上次的格式。")
        self.w.chat_thread.join(1)
        for text in ("新版不再支持导出。", "不是所有客户都是管理员。", "如果撤回申请，保存副本。",
                     "用户可以撤回消息。", "Actually the new release is faster.", "This is not a responsibility matrix."):
            with self.subTest(text=text):
                self.assertFalse(is_correction(text))
                self.send("turn", text=text)
        self.assertFalse(self.rows("invalidated"))
        self.assertTrue(self.w.last_cue)
        self.assertEqual(len(self.w.messages), 3)
        self.send("turn", text="刚才说错了，撤回上一个问题。")
        self.assertTrue(self.w.last_cue)
        self.assertFalse(self.rows("invalidated"))

    def speak(self, text, start, end, channel="system"):
        self.w.asr.heard(channel, text, (start, end))

    def projected(self):
        return {e["turn"]["id"]: e for e in self.events if e["event"] in ("turn", "corrected")}

    def test_system_question_and_explicit_range_skip_only_suspected_echo(self):
        self.send("start", source="both")
        first = "请解释一下这项技术，"
        self.speak(first, 1, 2)
        self.speak(first, 1.18, 2.18, "mic")
        self.speak("它的局限是什么？", 2.65, 3.7)
        rows = self.projected()
        self.assertTrue(rows[2]["suspectedEcho"])
        self.assertEqual([rows[i]["groupStartId"] for i in (1, 2, 3)], [1, 2, 1])
        self.assertEqual(self.ask()["sourceIds"], [1, 3])
        self.assertEqual(self.rows("pending")[-1]["sourceIds"], [1, 3])
        self.assertEqual(self.agent.cues[-1]["focus"]["text"].count(first), 1)
        self.assertTrue(self.agent.cues[-1]["turns"][1]["suspectedEcho"])
        self.assertEqual(self.ask("cue", id=2, startId=2)["text"], first)
        selected = dict(id=3, startId=1, sourceIds=[1, 3], sourceRevisions=[0, 0])
        self.assertEqual(self.ask("cue", **selected)["sourceIds"], [1, 3])
        self.send("correct", id=3, splitBefore=True)
        self.assertEqual(self.ask()["text"], "它的局限是什么？")
        self.send("correct", id=3, splitBefore=False)
        self.assertEqual(self.projected()[3]["groupStartId"], 1)
        self.send("correct", id=2, speaker="me")
        self.assertEqual(self.projected()[3]["groupStartId"], 3)
        self.send("ask", action="cue", **selected)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_late_echo_preserves_selection_but_ambiguous_interjection_blocks_it(self):
        self.send("start", source="both")
        self.speak("总共十五万，", 1, 2)
        self.speak("怎么分配？", 2.5, 3.5)
        self.speak("总共十五万，", 1.18, 2.18, "mic")
        self.assertTrue(self.projected()[3]["suspectedEcho"])
        selected = dict(id=2, startId=1, sourceIds=[1, 2], sourceRevisions=[0, 0])
        self.assertEqual(self.ask("cue", **selected)["sourceIds"], [1, 2])
        self.speak("不是十五万", 1.06, 2.06, "mic")
        actual = self.projected()[4]
        self.assertTrue(actual["manualOnly"])
        self.assertFalse(actual["suspectedEcho"])
        self.send("ask", action="cue", **selected)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.assertEqual(self.ask()["text"], "怎么分配？")

    def test_separate_repetition_is_an_interjection_not_an_echo(self):
        self.send("start", source="both")
        self.speak("总共十五万，", 1, 2)
        self.speak("总共十五万，", 2.1, 2.4, "mic")
        # 用无 PCM 的假识别器，确定性地结束等待另一侧文字的窗口。
        for phrase in list(self.w.deferred_mic):
            self.w.commit_mic(self.w.sid, phrase)
        self.speak("怎么分配？", 2.6, 3.5)
        self.assertFalse(self.projected()[2]["suspectedEcho"])
        self.assertEqual(self.projected()[3]["groupStartId"], 3)
        self.assertEqual(self.ask()["text"], "怎么分配？")
        self.send("ask", action="cue", startId=1, id=3, sourceIds=[1, 3])
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_role_statement_preserves_both_lanes_but_explicit_retraction_targets_answer(self):
        self.send("start", source="text")
        self.send("turn", text="如何管理需求变更？")
        self.ask()
        first = self.rows("result")[-1]["serial"]
        self.send("chat", text="保留现在的格式。")
        self.w.chat_thread.join(1)
        for statement in ("我们只负责前端开发", "我只做部署。", "只负责维护。"):
            self.send("turn", text=statement)
            self.assertFalse(self.rows("invalidated"), statement)
            self.assertTrue(self.w.last_cue)
        self.send("turn", text="那谁来发布？")
        self.ask()
        serial = self.rows("result")[-1]["serial"]
        self.send("turn", text="刚才说错了，撤回上一个问题。")
        invalid = self.rows("invalidated")[-1]
        self.assertEqual(invalid["cueSerials"], [serial])
        self.assertEqual(invalid["chatSerials"], [])
        self.assertIn(first, self.w._cues)
        self.assertIn("保留现在的格式", str(self.w.messages))
        # 用户直接修订已投递原话时仍按真实读过该原话的依赖严格撤回。
        self.send("correct", id=1, text="如何记录变更？")
        self.assertEqual(self.rows("invalidated")[-1]["chatSerials"], [self.w.chat_id])

    def blocked_answer(self):
        entered, release = threading.Event(), threading.Event()
        original = self.agent.cue

        def blocked(**kw):
            entered.set()
            release.wait(2)
            return original(**kw)

        self.addCleanup(release.set)
        self.agent.cue = blocked
        self.send("start", source="text")
        self.send("turn", text="第一题")
        self.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        return release, self.w.timer, self.rows("pending")[-1]

    def test_unpin_follows_without_changing_inflight_target(self):
        release, worker, pending = self.blocked_answer()
        self.send("turn", text="第二题")
        self.send("unpin")
        self.assertEqual(self.rows("focus")[-1]["focus"], 2)
        self.send("turn", text="第三题")
        self.assertEqual(self.rows("focus")[-1]["focus"], 3)
        self.assertFalse(self.rows("cancelled") or self.w.cancel.is_set())
        release.set()
        worker.join(1)
        self.assertEqual([e["focus"] for e in self.rows("result")], [1])
        self.assertEqual(self.rows("result")[0]["operationId"], pending["operationId"])
        self.assertEqual(self.ask()["id"], 3)

    def test_stop_keeps_snapshot_and_cancel_after_unpin_targets_original(self):
        release, worker, pending = self.blocked_answer()
        self.send("turn", text="另一题")
        self.send("unpin")
        self.send("stop")
        self.assertTrue(self.rows("stopped"))
        self.assertFalse(self.rows("cancelled") or self.w.cancel.is_set())
        self.send("cancel", operationId=pending["operationId"], serial=pending["serial"])
        release.set()
        worker.join(1)
        self.assertEqual([e["focus"] for e in self.rows("cancelled")], [1])
        self.assertFalse(self.rows("result") or self.rows("preview"))

    def test_stop_preserves_only_authorized_snapshot_and_revocation_still_cancels(self):
        self.send("context", documents=[doc("A"), doc("B", "prep")])
        release, worker, pending = self.blocked_answer()
        self.send("stop")
        self.assertFalse(self.rows("cancelled"))
        self.send("context", documents=[doc("A"), doc("B"), doc("C")])
        release.set()
        worker.join(1)
        self.assertEqual([e["serial"] for e in self.rows("result")], [pending["serial"]])
        self.assertEqual([d["id"] for d in self.agent.cues[-1]["documents"]], ["A"])
        release, worker, pending = self.blocked_answer()
        self.send("stop")
        self.send("context", documents=[])
        release.set()
        worker.join(1)
        self.assertEqual([e["serial"] for e in self.rows("cancelled")], [pending["serial"]])
        self.assertEqual(len(self.rows("result")), 1)

    def test_pause_resume_keeps_manual_request_and_single_final_across_sid(self):
        release, worker, pending = self.blocked_answer()
        self.send("pause")
        self.assertTrue(self.w.paused and self.w.cue_busy)
        self.send("resume")
        self.assertNotEqual(self.w.sid, pending["sid"])
        self.send("turn", text="恢复后才到达")
        release.set()
        worker.join(1)
        self.assertFalse(self.rows("cancelled"))
        for event in ("preview", "result"):
            self.assertEqual([(e["sid"], e["operationId"], e["serial"], e["focus"]) for e in self.rows(event)],
                             [(self.w.sid, pending["operationId"], pending["serial"], 1)])
        self.assertNotIn("恢复后才到达", str(self.agent.cues[-1]["turns"]))

    def test_stop_then_new_segment_preserves_old_answer_without_adopting_it(self):
        release, worker, pending = self.blocked_answer()
        self.send("stop")
        self.send("start", source="text")
        self.send("ask", action="latest")  # 空段没有可替换的问题
        self.send("turn", text="新段第一题")
        release.set()
        worker.join(1)
        self.assertFalse(self.rows("cancelled"))
        self.assertEqual(self.rows("result")[-1]["operationId"], pending["operationId"])
        self.assertEqual(self.rows("result")[-1]["sid"], self.w.sid)
        self.assertIsNone(self.w.last_cue)
        self.assertEqual(self.ask()["id"], 2)

    def test_pause_cancels_undecoded_tail_even_if_asr_finishes_during_drain(self):
        self.send("start", source="system")
        speech = self.w.asr
        speech.finish.side_effect = None
        end = time.monotonic()
        self.pcm(end)
        self.send("ask", action="latest")
        waiting = self.rows("pending")[-1]
        self.send("pause")
        speech.heard("system", "收尾才到达", (end-.2, end))
        speech.status("finished", "")
        self.assertEqual([e["operationId"] for e in self.rows("cancelled")], [waiting["operationId"]])
        self.assertFalse(self.agent.cues or self.w.cue_busy)
        self.assertTrue(self.w.paused)

    def test_four_fragments_three_sources_ten_pauses(self):
        texts = ("我们开始吧。", "看过你的简历。", "请介绍一下 TVM 的核心的。", "这个概念吧。")
        clock = 100.
        self.w._now = lambda: clock
        stopped = threading.Event()

        def emit(event):
            self.events.append(event)
            if event["event"] == "stopped":
                stopped.set()

        self.w.emit = emit
        for source in ("system", "mic", "both"):
            for gap in (.18, .30, .42, .46, .48, .52, .8, 1.2, 2.2, 3.8):
                with self.subTest(source=source, gap=gap):
                    self.send("start", source=source)
                    base = clock
                    clock += 25
                    ids = list(range(self.w.count + 1, self.w.count + 5))
                    for i, text in enumerate(texts):
                        at = base + i * (1 + gap)
                        self.speak(text, at, at + 1, "mic" if source == "mic" else "system")
                    turns = self.rows("turn")[-4:]
                    self.assertEqual([e["turn"]["text"] for e in turns], list(texts))
                    self.assertEqual([(e["start"], e["end"]) for e in turns],
                                     [(base+i*(1+gap), base+i*(1+gap)+1) for i in range(4)])
                    self.assertEqual([e["groupStartId"] for e in turns], [ids[0]]*4 if gap <= 1.8 else ids)
                    focus = self.ask(pressedAt=clock)
                    self.assertEqual(focus["id"], ids[-1])
                    expected = ids[2:] if gap <= 1.8 else ids[-1:]
                    self.assertEqual(self.rows("pending")[-1]["sourceIds"], expected)
                    self.assertEqual(self.rows("pending")[-1]["sourceRevisions"], [0]*len(expected))
                    self.assertEqual(focus["text"], " ".join(texts[-len(expected):]))
                    self.assertEqual([t["id"] for t in self.agent.cues[-1]["turns"]][-4:], ids)
                    stopped.clear()
                    self.send("stop")
                    self.assertTrue(stopped.wait(1))

    def test_automatic_boundaries_explicit_range_and_exact_derived_version(self):
        self.send("start", source="system")
        self.speak("第一项怎么做？", 1, 2)
        self.speak("能否解释一下，", 2.5, 3)
        self.speak("下一步的限制？", 3.1, 4)
        self.assertEqual(self.ask()["sourceIds"], [2, 3])
        initial = self.rows("result")[-1]["serial"]
        self.send("ask", action="cue", id=3)
        self.assertEqual(len(self.rows("pending")), 1)
        self.assertEqual(self.ask("cue", id=3, startId=3)["text"], "下一步的限制？")
        self.assertEqual(self.rows("pending")[-1]["sourceIds"], [3])
        fields = dict(id=3, startId=1, sourceIds=[1, 2, 3], sourceRevisions=[0, 0, 0])
        self.assertEqual(self.ask("cue", **fields)["sourceIds"], [1, 2, 3])
        self.send("correct", id=3, splitBefore=True)
        for action in ("shorten", "translate", "followup"):
            self.assertEqual(self.ask(action, id=3, sourceSerial=initial)["sourceIds"], [2, 3])
        self.send("correct", id=2, text="请解释一下，")
        self.assertIn(initial, self.rows("invalidated")[-1]["cueSerials"])
        self.send("ask", action="cue", **fields)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.send("ask", action="translate", id=3, sourceSerial=initial)
        self.assertEqual(self.events[-1]["event"], "notice")
        fields["sourceRevisions"] = [0, 1, 0]
        self.ask("cue", **fields)
        self.assertNotIn("能否解释", str(self.agent.cues[-1]))
        self.assertNotIn("original", str(self.agent.cues[-1]))

    def test_asr_end_punctuation_does_not_separate_a_reference(self):
        # v07/run1/range-ok：实际 ASR 给第 3 片补了问号，第 4 片“它”识别为“他”。
        self.send("start", source="system")
        self.speak("我们开始今天的面试吧。", 0, 2.140)
        self.speak("刚才看了你的项目经理。", 3.273, 5.370)
        self.speak("能不能介绍一下深度学习编译器？", 6.465, 9.636)
        self.speak("他的核心思路是什么？", 10.773, 12.554)
        focus = self.ask()
        self.assertEqual(self.rows("pending")[-1]["sourceIds"], [3, 4])
        self.assertEqual(focus["id"], 4)
        self.assertIn("他的核心思路", focus["text"])
        self.assertNotIn("项目经理", focus["text"])
        self.assertEqual(self.ask("cue", startId=1, id=4)["sourceIds"], [1, 2, 3, 4])
        self.assertEqual(self.ask("cue", startId=4, id=4)["text"], "他的核心思路是什么？")

    def test_independent_request_and_reference_with_different_subjects(self):
        self.send("start", source="mic")
        for i, text in enumerate(("预算怎么定？", "能否讲一讲供应链？", "它的成本如何估算？")):
            self.speak(text, i*2, i*2+1, "mic")
        self.assertEqual(self.ask()["sourceIds"], [2, 3])
        self.speak("还需要哪些人？", 6, 7, "mic")
        self.speak("地点怎么选？", 8, 9, "mic")
        self.assertEqual(self.ask()["text"], "地点怎么选？")
        self.speak("它的交通方便吗？", 10, 11, "mic")
        self.assertEqual(self.ask()["text"], "它的交通方便吗？")

    def test_late_turn_inserted_then_split_merge_and_regroup(self):
        self.send("start", source="system")
        self.speak("后半句", 3, 4)
        self.speak("前半句", 1, 2)
        self.assertEqual(self.projected()[1]["groupStartId"], 2)
        self.assertEqual(self.ask()["sourceIds"], [2, 1])
        self.speak("中间", 2.2, 2.7)
        self.send("ask", action="cue", id=1, startId=2, sourceIds=[2, 1])
        self.assertEqual(self.events[-1]["event"], "notice")
        self.assertEqual(self.ask()["sourceIds"], [2, 3, 1])
        self.send("correct", id=3, splitBefore=True)
        self.assertEqual(self.projected()[1]["groupStartId"], 3)
        self.assertEqual(self.ask()["sourceIds"], [3, 1])
        self.send("correct", id=3, splitBefore=False)
        self.assertEqual(self.projected()[1]["groupStartId"], 2)
        self.assertFalse(self.rows("invalidated"))
        self.assertEqual(self.ask()["sourceIds"], [2, 3, 1])
        self.send("correct", id=3, speaker="other")
        self.assertTrue(self.projected()[3]["speakerConfirmed"])
        self.assertEqual(self.projected()[3]["revision"], 1)
        self.assertEqual(self.projected()[1]["groupStartId"], 1)
        self.assertEqual(self.ask()["text"], "后半句")
        self.send("correct", id=3, splitBefore=False)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.send("correct", id=3, speaker="me")
        self.send("ask", action="cue", startId=2, id=1)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_explicit_range_can_cross_long_gap_but_not_capture_boundary(self):
        self.send("start", source="system")
        self.speak("前半句", 1, 2)
        self.speak("后半句", 6, 7)
        self.assertEqual(self.ask()["text"], "后半句")
        self.assertEqual(self.ask("cue", id=2, startId=1)["sourceIds"], [1, 2])
        self.send("correct", id=2, splitBefore=False)
        self.assertEqual(self.projected()[2]["groupStartId"], 1)
        self.send("gap", channel="system", receivedAt=7.2)
        self.speak("重开设备", 7.5, 8)
        self.assertNotEqual(self.projected()[3]["captureId"], self.projected()[2]["captureId"])
        self.assertEqual(self.ask()["text"], "重开设备")
        self.send("ask", action="cue", startId=2, id=3)
        self.assertEqual(self.events[-1]["event"], "notice")
        self.send("correct", id=3, splitBefore=False)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_late_microphone_frame_cannot_move_system_cutoff_past_press(self):
        self.send("start", source="both")
        self.w._now = lambda: 101.3
        self.w._capture_start = 100
        self.pcm(101)
        self.pcm(101.2)
        self.send("pcm", channel="mic", data="ABAA8A==", receivedAt=101.05)
        self.send("ask", action="latest", pressedAt=101.1)
        self.assertEqual(self.w._tail.end, 101)
        self.speak("新题", 101.11, 101.2)
        self.speak("按下之前", 100.9, 101)
        self.w.timer.join(1)
        self.assertEqual(self.agent.cues[-1]["focus"]["text"], "按下之前")

    def test_uncertain_frame_demands_explicit_selection_and_recovers(self):
        self.send("start", source="system")
        self.w._now = lambda: 101.3
        self.w._capture_start = 100
        self.speak("之前的问题", 100.1, 100.4)
        self.send("pcm", channel="system", data="ABAA8A==", receivedAt=101, clockReliable=False)
        self.send("ask", action="latest", pressedAt=101)
        self.assertFalse(self.w.cue_busy)
        self.assertIn("选择", self.rows("notice")[-1]["message"])
        self.speak("不确定时间的问题", 100.9, 101)
        self.assertTrue(self.projected()[2]["manualOnly"])
        self.send("ask", action="latest", pressedAt=101)
        self.assertFalse(self.agent.cues)
        self.assertEqual(self.ask("cue", id=2, startId=2)["id"], 2)
        self.pcm(101.2)
        self.speak("怎么验证吞吐率？", 101.1, 101.2)
        self.assertEqual(self.ask(pressedAt=101.25)["id"], 3)
        self.assertEqual(self.rows("pending")[-1]["sourceIds"], [3])

    def test_delayed_trigger_excludes_next_utterance_and_can_stop_while_waiting(self):
        self.send("start", source="system")
        end = time.monotonic()
        self.speak("解释一下，", end-1.5, end-1)
        self.pcm(end)
        pressed = time.monotonic()
        self.send("ask", action="latest", pressedAt=pressed)
        first = self.rows("pending")[-1]
        self.send("cancel", operationId=first["operationId"])
        self.speak("这条限制", end-.4, end)
        self.assertFalse(self.w.cue_busy or self.agent.cues)
        self.speak("下一题", pressed+.1, pressed+.5)
        focus = self.ask(pressedAt=pressed)
        self.assertEqual(focus["sourceIds"], [1, 2])
        self.assertNotIn("下一题", str(self.agent.cues[-1]))
        self.assertEqual(self.w.queued, 3)
        self.assertNotEqual(first["operationId"], self.rows("pending")[-1]["operationId"])

    def test_transcript_overlap_does_not_become_a_second_promise(self):
        self.send("start", source="both")
        self.speak("我同意", 1, 2)
        self.speak("我同意", 1.02, 2.02, "mic")
        mic = self.projected()[2]
        self.assertTrue(mic["suspectedEcho"] and mic["manualOnly"])
        self.assertEqual(self.ask()["id"], 1)
        raw = [json.loads(line) for line in _fmt(self.agent.cues[-1]["turns"]).splitlines()]
        self.assertIn("身份未确认", raw[0]["来源"])
        self.assertIn("疑似回声", raw[1]["来源"])
        self.assertEqual(self.ask("cue", id=2, startId=2)["id"], 2)
        self.send("correct", id=2, speaker="me")
        mic = self.projected()[2]
        self.assertTrue(mic["speakerConfirmed"])
        self.assertFalse(mic["suspectedEcho"] or mic["manualOnly"])
        self.assertEqual(self.ask()["id"], 1)

    def test_window_eviction_and_continuous_speech_are_bounded(self):
        from collections import deque
        self.w.turns = deque(maxlen=12)
        self.send("start", source="mic")
        for i in range(20):
            self.speak(str(i), i, i+.7, "mic")
        self.assertEqual(len(self.w._speech), 12)
        self.assertEqual(self.projected()[20]["groupStartId"], 9)
        self.assertEqual(self.ask()["sourceIds"], list(range(13, 21)))
        self.send("ask", action="cue", startId=8, id=20)
        self.assertEqual(self.events[-1]["event"], "notice")

    def test_eviction_only_reanchors_the_clipped_paragraph(self):
        from collections import deque
        self.w.turns = deque(maxlen=45)
        self.send("start", source="system")
        for i in range(46):
            self.speak(str(i), 1.5*i, 1.5*i+1)
        self.assertEqual([r["turn"]["id"] for r in self.rows("corrected")], list(range(2, 21)))
        self.assertEqual(self.projected()[46]["groupStartId"], 41)

    def test_interrupted_twice_rejects_stale_selection_and_every_late_callback(self):
        self.send("start", source="system")
        gates = [threading.Event(), threading.Event()]
        entered = [threading.Event(), threading.Event()]
        requests = self.agent.cues

        def generate(**kw):
            index = len(requests)
            requests.append(kw)
            if index < len(gates):
                entered[index].set()
                gates[index].wait(2)
            kw["on_text"](str(index))
            kw["on_progress"]("生成中")
            return str(index)

        self.agent.cue = generate
        workers = []
        for i in range(2):
            self.addCleanup(gates[i].set)
            self.speak(f"题目{i}", i, i+.7)
            self.send("ask", action="latest")
            workers.append(self.w.timer)
            self.assertTrue(entered[i].wait(1))
        self.speak("第三题", 2, 2.7)
        for bad in (dict(startId=True), dict(startId=999), dict(startId=2, sourceIds=[2]),
                    dict(startId=3, sourceRevisions=[False]), dict(startId=2, sourceIds=[2, True])):
            self.send("ask", action="cue", id=3, **bad)
            self.assertEqual(self.events[-1]["event"], "notice")
            self.assertFalse(requests[1]["cancel"].is_set())
        self.assertEqual(self.ask()["text"], "第三题")
        for i in (1, 0):
            gates[i].set()
            workers[i].join(1)
        self.assertEqual([e["focus"] for e in self.rows("cancelled")], [1, 2])
        for event in ("result", "preview", "cueProgress"):
            self.assertEqual([e["focus"] for e in self.rows(event)], [3])
