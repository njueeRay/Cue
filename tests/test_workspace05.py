"""只用内存中的 Participant、识别器与存储。不会启动设备、模型或旧连接。"""
import base64
import threading
import time
import unittest
from unittest.mock import Mock, patch

from engine.workspace import Workspace


def doc(key, kind="unknown", text=None):
    return dict(id=key, name="同名.pdf", kind=kind, text=text or key)


class Speech:
    def __init__(self, heard, status, language):
        self.heard, self.status = heard, status
        self.feed = Mock()
        self.flush = Mock()
        self.discontinuity = Mock()
        self.finish = Mock(side_effect=lambda: status("finished", ""))
        self.close = Mock()


class Agent:
    def __init__(self):
        self.chats, self.cues = [], []
        self.reset = Mock()
        self.close = Mock()
        self.invalidate = Mock()
        self.steer = Mock(return_value=True)
        self.catalog = Mock(return_value=dict(items=[], preferred="", effort="",
                                              skills=[dict(name="练习", path="/demo", description="模拟")]))

    def chat(self, **kw):
        self.chats.append(kw)
        kw["on_progress"]("正在读取")
        kw["on_text"]("准备")
        return "准备完成 " + kw["text"]

    def cue(self, **kw):
        self.cues.append(kw)
        kw["on_text"]("现场")
        return "现场建议 " + kw["focus"]["text"]


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.agent = Agent()
        self.history = Mock()
        self.history.save.return_value = "saved"
        self.w = Workspace(self.events.append, agent=self.agent, history=self.history,
                           recognizer=Speech, delay=0)
        self.addCleanup(self.w.close)

    def send(self, cmd, **data):
        data.setdefault("sid", self.w.sid)
        self.w.handle(dict(cmd=cmd, **data))

    def all(self, event):
        return [e for e in self.events if e["event"] == event]

    def wait(self, event, n=1):
        until = time.monotonic() + 1.5
        while len(self.all(event)) < n and time.monotonic() < until:
            time.sleep(.002)
        self.assertGreaterEqual(len(self.all(event)), n, self.events)
        return self.all(event)[-1]

    def chat(self, text="准备", **kw):
        self.send("chat", text=text, **kw)
        self.w.chat_thread.join(1)
        self.assertFalse(self.w.chat_busy)
        return self.agent.chats[-1]

    def ask(self, action="latest", **kw):
        self.send("ask", action=action, **kw)
        self.w.timer.join(1)
        self.assertFalse(self.w.cue_busy)
        return self.agent.cues[-1]

    def turn(self, text, speaker="other"):
        self.send("turn", speaker=speaker, text=text)

    def audio(self, channel="system", silence=False):
        data = (bytes(4) if silence else b"\x00\x10\x00\xf0") * 1600
        self.send("pcm", channel=channel, data=base64.b64encode(data).decode())

    def blocked(self, name):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        original = getattr(self.agent, name)

        def run(**kw):
            entered.set()
            release.wait(2)
            return original(**kw)

        setattr(self.agent, name, run)
        return entered, release

    def test_cold_catalog_does_not_gate_first_message_or_run_legacy_probe(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def catalog():
            gate.wait(2)
            raise RuntimeError("登录受限")

        self.agent.catalog.side_effect = catalog
        with patch("engine.session.available", side_effect=AssertionError) as old:
            self.send("hello")
            call = self.chat("https://example.org/job", skill="练习")
            self.assertEqual((call["messages"], call["model"], call["effort"]), ([], "", ""))
            self.assertEqual(call["skill"], "练习")
            self.assertEqual(self.wait("chatProgress")["message"], "正在读取")
            self.assertEqual(self.wait("chatResult")["provider"], "codex")
            gate.set()
            self.assertEqual(self.wait("models")["message"], "登录受限")
            self.agent.catalog.side_effect = None
            self.send("models")
            self.assertEqual(self.wait("models", 2)["skills"][0]["name"], "练习")
            old.assert_not_called()
        self.send("options", model="abc", effort="high", online=False, auto=True, auto_codex=True)
        self.assertEqual(self.wait("options")["model"], "abc")
        self.assertFalse(self.w.auto)
        self.assertNotIn("online", self.wait("options"))

    def test_failure_retry_has_no_partial_history(self):
        self.send("context", documents=[doc("简历")])
        chat = self.agent.chat
        self.agent.chat = Mock(side_effect=RuntimeError("额度不足"))
        self.send("chat", text="原问题", skill="练习")
        failed = self.wait("chatFailed")
        self.assertEqual(failed["message"], "额度不足")
        self.assertFalse(self.w.messages)
        self.agent.chat = chat
        self.send("chat", retry=failed["serial"])
        self.wait("chatResult")
        call = self.agent.chats[-1]
        self.assertEqual((call["text"], call["skill"], call["messages"]), ("原问题", "练习", []))
        self.assertEqual(call["documents"], [doc("简历")])

    def test_steer_only_successful_supplement_is_replayed(self):
        entered, release = self.blocked("chat")
        self.send("chat", text="原问题")
        self.assertTrue(entered.wait(1))
        self.send("steer", text="只问一道")
        self.assertEqual(self.wait("steered")["text"], "只问一道")
        self.agent.steer.return_value = False
        self.send("steer", text="不生效")
        self.wait("notice")
        release.set()
        self.wait("chatResult")
        history = self.chat("继续")["messages"]
        self.assertEqual([r["text"] for r in history], ["原问题", "只问一道", "准备完成 原问题"])

    def test_handoff_and_revoke_only_dependent_entries(self):
        self.chat("无关历史")
        resume = doc("A", "unknown", "首页" + "文" * 59991 + "末页独有事实")
        local, restricted = doc("B", "private", "绝密"), doc("C", "prep", "内部")
        self.send("context", documents=[resume, local])
        first = self.chat("本人只做部署")
        self.assertTrue(first["documents"][0]["text"].endswith("末页独有事实"))
        self.assertNotIn("绝密", str(first))
        resume["kind"] = "personal"
        self.send("context", documents=[resume, local, restricted])
        self.assertEqual(len(self.chat("仅供准备")["messages"]), 4)
        self.send("start", source="text")
        self.turn("你负责了什么")
        cue = self.ask()
        self.assertEqual(cue["documents"], [resume])
        self.assertEqual(len(cue["messages"]), 4)
        self.assertNotIn("仅供准备", str(cue))
        live = self.chat("现场私聊")
        self.assertNotIn("内部", str(live))
        self.assertNotIn("仅供准备", str(live))
        self.send("stop")
        self.assertIn("仅供准备", str(self.chat("复盘")["messages"]))
        self.send("context", documents=[local, restricted])
        self.assertEqual(len(self.w.messages), 2)
        next_call = self.chat("继续准备")
        self.assertEqual(next_call["documents"], [restricted])
        self.assertIn("无关历史", str(next_call["messages"]))
        self.assertNotIn("部署", str(next_call["messages"]))
        self.assertGreaterEqual(self.agent.invalidate.call_count, 1)

    def test_correct_retracts_derived_answer_and_keeps_original_off_wire(self):
        self.send("start", source="text")
        self.turn("为什么不用锁引？")
        self.ask()
        self.send("correct", id=1, text="为什么不用索引？")
        self.assertEqual(self.wait("corrected")["turn"]["original"],"为什么不用锁引？")
        self.assertIsNone(self.w.last_cue)
        fresh = self.ask()
        self.assertEqual(fresh["focus"]["text"],"为什么不用索引？")
        self.assertNotIn("锁引", str(fresh["turns"]+fresh["messages"]))
        self.assertNotIn("锁引", str(fresh["focus"]))
        self.send("stop")
        self.send("start",source="text")
        self.send("correct",id=1,text="其他内容")
        self.assertEqual(len(self.all("corrected")),1)

    def test_failed_snapshot_cannot_send_old_attachment(self):
        self.send("context", documents=[doc("旧")])
        for bad in ([doc("x")] * 2, [doc("x", text="a" * 60001)],
                    [doc(str(i)) for i in range(11)], [doc(str(i), text="a"*55000) for i in range(3)]):
            self.send("context", documents=bad)
            self.send("chat", text="问新材料")
        self.assertFalse(self.agent.chats or self.w.chat_busy)
        self.send("context", documents=[])
        self.assertEqual(self.chat()["documents"], [])

    def test_replacement_cancels_chat_and_disallows_late_preview(self):
        self.send("context", documents=[doc("A")])
        entered, release = self.blocked("chat")
        self.send("chat", text="旧材料")
        self.assertTrue(entered.wait(1))
        self.send("context", documents=[doc("A", text="新版")])
        release.set()
        self.w.chat_thread.join(1)
        self.assertTrue(self.all("chatCancelled"))
        self.assertFalse(self.all("chatPreview") or self.all("chatResult"))
        self.assertFalse(self.chat("继续")["messages"])
        self.agent.invalidate.assert_called_once()

    def test_manual_latest_ignores_selected_and_uses_time_order(self):
        self.send("start", source="text")
        self.turn("你做了什么？")
        self.turn("具体说说部署取舍")
        self.turn("我先想想", "me")
        self.send("select", id=1)
        self.assertEqual(self.ask(id=1)["focus"]["id"], 2)
        self.ask()
        self.assertEqual(len(self.agent.cues), 1)
        self.assertEqual(self.ask("shorten", id=2)["previous"], "现场建议 具体说说部署取舍")
        self.assertEqual(self.ask("cue", id=1)["focus"]["id"], 1)
        self.assertEqual(self.ask()["focus"]["id"], 2)
        self.turn("先讲风险")
        self.assertEqual(self.w.queued, 4)
        self.assertEqual(self.w.focus_id, 2)
        self.assertEqual(self.ask()["focus"]["id"], 4)
        self.assertEqual(len(self.agent.chats), 0)

    def test_inflight_preparation_does_not_block_or_bleed_into_cue(self):
        entered, release = self.blocked("chat")
        self.send("chat", text="耗时检索")
        self.assertTrue(entered.wait(1))
        self.send("start", source="text")
        self.turn("Why this choice?")
        self.assertEqual(self.ask()["messages"], [])
        release.set()
        self.wait("chatResult")
        self.assertEqual(self.w.last_cue["headline"], "现场建议 Why this choice?")
        self.assertEqual(len(self.w.turns), 1)
        self.turn("Why not?")
        self.assertIn("耗时检索", str(self.ask()["messages"]))

    def test_live_private_chat_waits_for_cue_before_invalidating_prep(self):
        self.send("context", documents=[doc("prep", "prep")])
        self.chat("内部计划")
        self.send("start", source="text")
        self.turn("这一步呢")
        entered, release = self.blocked("cue")
        self.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        self.send("chat", text="请核对")
        self.assertTrue(self.w.chat_busy)
        self.agent.invalidate.assert_not_called()
        release.set()
        self.wait("result")
        self.wait("chatResult", 2)
        self.agent.invalidate.assert_called_once()
        self.assertNotIn("内部计划", str(self.agent.chats[-1]))
        self.assertNotIn("内部计划", str(self.agent.cues[-1]))

    def test_selective_chat_cancel_and_manual_preemption(self):
        self.send("start", source="text")
        self.turn("第一题")
        entered, release = self.blocked("cue")
        self.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        old, cancel = self.w.timer, self.w.cancel
        self.send("cancel", lane="chat")
        self.assertFalse(cancel.is_set())
        self.turn("第二题")
        self.send("ask", action="latest")
        self.assertTrue(cancel.is_set())
        release.set()
        old.join(1)
        self.assertEqual(self.wait("result")["focus"], 2)
        self.assertEqual([m["focus"] for m in self.all("preview")], [2])

    def test_tail_only_includes_history_from_keypress(self):
        entered, release = self.blocked("chat")
        self.send("chat", text="尚未完成")
        self.assertTrue(entered.wait(1))
        self.send("start", source="system")
        self.audio()
        self.send("ask", action="latest")
        tail = self.w._tail
        release.set()
        self.wait("chatResult")
        self.w.asr.heard("system", "按键以后", (tail.pressed, tail.pressed+.1))
        self.assertFalse(self.agent.cues)
        self.w.asr.heard("system", "按键时的问题", (tail.end-.1, tail.end))
        self.wait("result")
        cue = self.agent.cues[-1]
        self.assertFalse(cue["messages"])
        self.assertEqual([x["text"] for x in cue["turns"]], ["按键时的问题"])
        self.assertEqual(self.ask()["focus"]["text"], "按键以后")

    def test_no_restart_or_delayed_tail_after_stop(self):
        self.send("start", source="system")
        self.audio()
        speech = self.w.asr
        self.send("ask", action="latest")
        self.send("stop")
        self.wait("stopped")
        self.send("start", source="text")
        speech.heard("system", "旧段")
        self.assertFalse(self.w.turns or self.agent.cues or self.w.cue_busy)

    def test_blocking_invalidation_cannot_leak_stale_history_or_hold_lock(self):
        self.send("context", documents=[doc("A")])
        self.chat("敏感")
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.agent.invalidate.side_effect = lambda: gate.wait(2)
        self.send("context", documents=[])
        self.assertFalse(self.w.messages)
        self.send("chat", text="重建")
        self.send("start", source="text")
        self.turn("当前")
        self.assertTrue(self.w.active)
        self.assertEqual(len(self.agent.chats), 1)
        gate.set()
        self.wait("chatResult", 2)
        self.assertFalse(self.agent.chats[-1]["messages"])

    def test_correction_cancel_then_no_late_output(self):
        self.send("start", source="text")
        self.turn("Is Friday confirmed?")
        entered, release = self.blocked("cue")
        self.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        old, cancel = self.w.timer, self.w.cancel
        self.send("ask", action="latest")
        self.assertEqual(len(self.all("pending")), 1)
        self.turn("Scratch that.")
        self.assertTrue(cancel.is_set())
        self.assertIn("更正", self.wait("cleared")["reason"])
        release.set()
        old.join(1)
        self.assertFalse(self.all("result") or self.all("preview"))
        self.assertEqual(self.ask()["focus"]["id"], 2)

    def test_retry_failed_cue_same_focus(self):
        self.send("start", source="text")
        self.turn("讲讲项目")
        with patch.object(self.agent, "cue", side_effect=RuntimeError("断开")):
            self.send("ask", action="latest")
            self.assertEqual(self.wait("failed")["message"], "断开")
        self.assertEqual(self.ask()["focus"]["id"], 1)

    def test_audio_tail_flush_once_wait_for_right_channel_and_endpoint(self):
        self.send("start", source="both")
        asr = self.w.asr
        asr.heard("system", "旧题？")
        self.audio()
        self.w.TAIL_HINT = .02
        self.send("ask", action="latest")
        self.send("ask", action="latest")
        asr.flush.assert_called_once()
        hint = self.wait("notice")
        self.assertEqual(hint["message"], "还在听清最后一句")
        self.assertEqual((hint["code"], hint["serial"]), ("tailWaiting", self.w.serial))
        asr.heard("mic", "我插话")
        end = self.w._audio_end["system"]
        asr.heard("system", "先到达的铺垫", (end-2, end-.5))
        self.assertFalse(self.agent.cues)
        asr.heard("system", "不，讲代价", (end-.4, end))
        self.assertEqual(self.wait("result")["focus"], 4)
        self.assertEqual(self.agent.cues[0]["focus"]["text"], "不，讲代价")
        self.assertNotIn("我插话", str(self.agent.cues[0]["turns"]))

    def test_real_asr_framer_without_decoder_silence_and_queued_endpoint(self):
        from engine.asr import _Channel

        self.send("start", source="system")
        asr = self.w.asr
        stream = _Channel()
        asr._channels = {"system": stream}
        asr.feed.side_effect = lambda ch, pcm: list(stream.feed(pcm))
        asr.flush.side_effect = stream.flush
        self.audio(silence=True)
        asr.heard("system", "第一句")
        self.assertEqual(self.ask()["focus"]["text"], "第一句")
        asr.flush.assert_not_called()
        self.audio()
        self.audio()
        self.assertEqual(stream.voiced, 20)
        self.send("ask", action="latest")
        asr.flush.assert_called_once()
        self.assertEqual(len(self.agent.cues), 1)
        asr.heard("system", "尾音", stream.interval)
        self.assertEqual(self.wait("result", 2)["focus"], 2)
        self.audio()
        self.audio()
        for _ in range(3):
            self.audio(silence=True)
        interval = stream.interval
        self.assertIsNone(stream.offset)
        self.send("ask", action="latest")
        self.assertTrue(self.w.cue_busy)
        asr.heard("system", "已经断句但未交付", interval)
        self.assertEqual(self.wait("result", 3)["focus"], 3)

    def test_relabel_as_prep_filters_history_and_preserves_unrelated_chat(self):
        self.chat("先用英文")
        self.send("context", documents=[doc("A", "project")])
        self.chat("只限内部")
        self.send("context", documents=[doc("A", "prep")])
        self.send("start", source="text")
        self.turn("Why?")
        cue = self.ask()
        self.assertNotIn("只限内部", str(cue))
        self.assertIn("先用英文", str(cue))
        self.agent.invalidate.assert_called_once()
        self.send("stop")
        self.assertIn("只限内部", str(self.chat("继续")["messages"]))

    def test_steer_and_close_do_not_hold_session_lock(self):
        entered, release = self.blocked("chat")
        self.send("chat", text="原问题")
        self.assertTrue(entered.wait(1))
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.agent.steer.side_effect = lambda text, cancel, **kw: gate.wait(2)
        self.agent.close.side_effect = lambda: gate.wait(2)
        self.send("steer", text="晚到")
        self.send("start", source="text")
        self.turn("独立现场")
        self.assertEqual(self.ask()["focus"]["text"], "独立现场")
        self.w.close()
        release.set()
        gate.set()
        self.w.steer_thread.join(1)
        self.assertFalse(self.all("steered"))

    def test_tail_timeout_does_not_revert_to_old_question(self):
        self.send("start", source="system")
        self.w.asr.heard("system", "第一题")
        self.audio()
        self.w.TAIL_TIMEOUT = .03
        self.send("ask", action="latest")
        self.wait("failed")
        self.assertFalse(self.agent.cues)
        self.w.asr.heard("system", "已经太晚")
        self.assertFalse(self.agent.cues)
        self.audio(silence=True)
        self.assertEqual(self.ask()["focus"]["text"], "已经太晚")

    def test_mic_gap_echo_and_chronological_order(self):
        self.send("start", source="both")
        asr = self.w.asr
        t = time.monotonic()
        asr.heard("system", "远端说的第一句话", (t-3, t-2))
        asr.heard("mic", "远端说的第一句话", (t-3, t-2))
        self.assertEqual(len(self.w.turns), 1)
        self.send("gap", channel="system", dropped=True)
        asr.heard("mic", "无法归属")
        self.assertEqual(self.w.turns[-1]["speaker"], "room")
        asr.heard("system", "更早", (t-6, t-5))
        cue = self.ask()
        self.assertEqual([x["id"] for x in cue["turns"]], [3, 1, 2])
        self.assertEqual(cue["focus"]["speaker"], "room")

    def test_pause_timeout_resume_stop_and_empty_next_segment(self):
        self.send("start", source="system")
        asr = self.w.asr
        sid = self.w.sid
        asr.finish.side_effect = None
        self.w.DRAIN_TIMEOUT = .03
        self.turn("第一句")
        self.send("pause")
        self.assertTrue(self.wait("stopped")["timeout"])
        self.send("resume")
        self.assertNotEqual(self.w.sid, sid)
        self.send("stop", sid=sid)
        self.assertTrue(self.w.active)
        asr.heard("system", "旧代")
        self.turn("第二句", "me")
        self.ask()
        self.send("stop")
        stop = self.wait("stopped", 2)
        self.assertTrue(stop["timeout"])
        self.assertEqual((stop["count"], stop["asr_issues"]), (2, 1))
        self.send("start", source="text")
        self.send("ask", action="latest")
        self.assertEqual(len(self.agent.cues), 1)
        self.send("stop")
        self.assertEqual(self.wait("stopped", 3)["count"], 0)
        self.assertEqual([e["segment"] for e in self.all("started")], [1, 1, 2])
        call = self.chat("上一段说了什么")
        self.assertEqual([t["segment"] for t in call["turns"]], [1, 1])
        self.assertIn("第 2 段暂无原话", str(call["messages"]))
        self.assertIn("非实际发言", str(call["messages"]))

    def test_save_hang_does_not_hold_lock_or_double_commit(self):
        release = threading.Event()
        self.addCleanup(release.set)
        self.w.SAVE_TIMEOUT = .04
        self.history.save.side_effect = lambda *a: release.wait(2) and "saved"
        self.send("start", source="text", keep=True)
        self.turn("只有原话")
        self.ask()
        self.send("pause")
        self.history.save.assert_not_called()
        self.send("stop")
        self.assertTrue(self.wait("stopped", 2)["saving"])
        self.chat("仍可私聊")
        self.send("retrySave")
        self.assertEqual(self.history.save.call_count, 1)
        release.set()
        self.assertEqual(self.wait("saveResult")["saved"], "saved")
        self.assertEqual(self.history.save.call_args.args[-1], [])
        self.assertNotIn("现场建议", str(self.history.save.call_args))
        self.assertFalse(self.w.save_failed)

    def test_save_error_retry_and_reset(self):
        self.history.save.side_effect = [OSError(), "ok"]
        self.send("start", source="text", keep=True)
        self.turn("原话")
        self.send("stop")
        self.assertTrue(self.wait("stopped")["save_failed"])
        self.send("start", source="text")
        self.assertFalse(self.w.active)
        self.send("retrySave")
        self.assertEqual(self.wait("saveResult")["saved"], "ok")
        self.send("reset")
        self.assertTrue(self.w._barrier.wait(1))
        self.agent.reset.assert_called_once()
        self.assertEqual(self.w.segment, 0)

    def test_auto_is_test_only_not_retroactive_or_for_room(self):
        self.w.allow_auto = True
        self.send("start", source="both")
        self.turn("为什么？")
        self.send("options", auto=True)
        t = self.w.auto_since
        self.w.asr.heard("system", "上一题呢？", (t-2, t-.1))
        self.turn("我说了什么？", "me")
        self.turn("这是真的吗？", "room")
        self.assertFalse(self.all("pending"))
        self.turn("为什么这么做？")
        self.wait("result")
        self.assertEqual(len(self.agent.cues), 1)

    def test_late_reset_and_close_suppress_callbacks(self):
        entered, release = self.blocked("chat")
        self.send("chat", text="旧问")
        self.assertTrue(entered.wait(1))
        self.send("reset")
        self.w.close()
        release.set()
        self.w.chat_thread.join(1)
        self.assertFalse(self.all("chatResult") or self.all("chatPreview"))


if __name__ == "__main__":
    unittest.main()
