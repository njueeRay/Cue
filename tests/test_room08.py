"""从 Workspace 到 SDK stdin 的权限矩阵、身份、时间窗及练习状态。全为合成材料。"""
from itertools import count
import json
from threading import Event
import unittest
from unittest.mock import Mock

from engine.workspace import Workspace
from tests import test_member_rpc08 as wire


def doc(key, kind="project"):
    return dict(id=key, name=f"{key}.md", text=f"DOC_{key}", kind=kind)


class Rooms(unittest.TestCase):
    def setUp(self):
        self.seq = count()
        self.pipe = p = wire.MemberRPC()
        self.addCleanup(p.doCleanups)
        p.setUp()
        self.events = []
        self.w = w = Workspace(self.events.append, agent=p.agent, history=Mock())
        self.addCleanup(w.close)
        self.time = 100.
        w._now = lambda: self.time
        self.cmd("context", documents=[doc("SHARED"), doc("PRIVATE", "private"),
                                      doc("PREP", "prep"), doc("OTHER")], goal="PERSONAL_GOAL")
        self.cmd("options", preference="MY_PREFERENCE")

    def rows(self, name):
        return [e for e in self.events if e["event"] == name]

    def cmd(self, command, **kw):
        self.w.handle(dict(cmd=command, sid=self.w.sid, **kw))

    def room(self, op, ok=True, **params):
        key = params.pop("requestId", str(next(self.seq)))
        if op == "join":
            params = dict(dict(name="同名", role="核对", revision=self.w.rev), **params)
        self.cmd("room", op=op, requestId=key, **params)
        row = self.rows("roomAck")[-1]
        self.assertEqual((row["ok"], row["requestId"]), (ok, key), row)
        return row

    def send(self, i, **kw):
        return self.room("send", **dict(dict(targets=[i], replyTo=i, text="发给你"), **kw))

    def wait(self, n):
        p = self.pipe
        p.wait(lambda: p.agent.active.get("member", (None, None))[1] == str(n))
        for j in p.rpc("thread/start"):
            self.assertTrue(j["ephemeral"])
            self.assertEqual((j["sandbox"], j["approvalPolicy"]), ("read-only", "never"))
            self.assertEqual(j["config"]["web_search"], "disabled")
            self.assertFalse(j["dynamicTools"] or j["selectedCapabilityRoots"] or
                             j["config"]["skills"]["include_instructions"] or
                             j["config"]["mcp_servers"]["synthetic"]["enabled"])
        turn = p.rpc("turn/start")[n-1]
        self.assertEqual([i["type"] for i in turn["input"]], ["text"])
        return turn["input"][0]["text"]

    def finish(self, n, text="完成"):
        prompt = self.wait(n)
        self.pipe.finish(n, text)
        self.pipe.wait(lambda: sum(r["status"] == "done" for r in self.rows("roomReply")) >= n)
        return prompt

    def spoken(self, value, start, end, source="mic"):
        self.w.append("me" if source == "mic" else "other", value, source, span=(start, end))

    def test_delta_lane_and_final_snapshot_are_isolated_from_chat_and_each_other(self):
        from engine.preview_wire import PreviewWire
        wire = PreviewWire()
        def member(text, i=1, state="writing"):
            return wire.encode(dict(event="roomReply", serial=1, sid=1, id=i, status=state, text=text))
        self.assertEqual(member("首")["text"], "首")
        self.assertIn("text", wire.encode(dict(event="chatPreview", sid=1, serial=1, text="首甲")))
        self.assertEqual(member("首乙")["delta"], "乙")
        self.assertEqual(member("首乙丙", 2)["text"], "首乙丙")
        self.assertEqual(member("改写", 2)["text"], "改写")
        self.assertEqual(member("改写后", 2, "done")["text"], "改写后")
        self.assertIn("text", member("改写后新题", 2))

    def test_six_scopes_by_four_states_at_sdk_write(self):
        tags = ["PRIVATE_ONLY", "TOPIC_ONLY", "DOC_SHARED", "WINDOW_ONLY", "DRAFT_ONLY", "EXCERPT_ONLY"]
        self.w.messages = [Mock(text=tags[0])]
        self.room("join", role="旁听")
        self.send(1, draft=tags[4])
        before = self.finish(1)
        for restricted in ["PRIVATE", "PREP", "UNKNOWN"]:
            self.room("join", docs=[restricted], ok=False)
        self.room("join", revision=0, ok=False)
        self.room("join", topic=tags[1], history=tags[5], docs=["SHARED"], channels=["mic"])
        self.time = 112.
        self.spoken("LATE_BEFORE", 96, 98)
        self.spoken("STRADDLE", 99, 102)
        self.spoken("OTHER_CHANNEL", 102, 104, "system")
        self.spoken(tags[3], 105, 108)
        self.w.append("me", "PERSONAL_TYPED")
        self.send(2, draft=tags[4], summary="PRIVATE_SUMMARY")
        during = self.finish(2, "DERIVED_SECRET")
        self.room("pause", id=2)
        self.send(2, ok=False)
        self.send(1)
        revoked = self.finish(3)
        self.room("leave", id=2)
        self.room("join")
        self.send(2, ok=False)
        self.send(3)
        after = self.finish(4)
        for stage, prompt in enumerate([before, during, revoked, after]):
            for scope, tag in enumerate(tags):
                with self.subTest(stage=stage, tag=tag):
                    self.assertEqual(tag in prompt, stage == 1 and scope in (1, 2, 3, 5))
            for forbidden in ("PERSONAL_GOAL", "MY_PREFERENCE", "PERSONAL_TYPED", "PRIVATE_SUMMARY",
                              "STRADDLE", "LATE_BEFORE", "DOC_OTHER", "OTHER_CHANNEL", "DERIVED_SECRET"):
                self.assertNotIn(forbidden, prompt)
        self.assertEqual(len(self.pipe.rpc("turn/start")), 4)

    def test_pause_resume_suppresses_gap_prior_derivatives_and_old_retry(self):
        self.room("join", channels=["system"])
        self.time = 104.
        self.spoken("BEFORE_PAUSE", 101, 103, "system")
        self.send(1)
        self.assertIn("BEFORE_PAUSE", self.finish(1, "DERIVATIVE"))
        self.room("pause", id=1)
        self.time = 110.
        self.room("resume", id=1)
        self.time = 126.
        self.spoken("DURING_PAUSE", 106, 108, "system")
        self.spoken("ACROSS_RESUME", 109, 112, "system")
        self.spoken("AFTER_RESUME", 114, 117, "system")
        self.send(1)
        body = self.finish(2)
        self.assertIn("AFTER_RESUME", body)
        for t in ("DURING_PAUSE", "ACROSS_RESUME", "BEFORE_PAUSE", "DERIVATIVE"):
            self.assertNotIn(t, body)

    def test_group_answer_uses_only_explicit_message_and_role(self):
        self.room("join", role="REVIEW", history="EXCERPT_A", topic="TOPIC_A",
                  docs=["SHARED"], channels=["mic"])
        self.room("join", role="RECORD", docs=["OTHER"])
        self.time = 110.
        self.spoken("SPEECH_A", 101, 103)
        self.send(1, text="ONLY_A")
        self.assertIn("DOC_SHARED", self.finish(1, "DERIVED_A"))
        self.send(1, targets=[1, 2], text="GROUP_INPUT")
        shared = self.finish(2, "GROUP_REPLY")
        self.assertIn("REVIEW", shared)
        self.assertIn("GROUP_INPUT", shared)
        for tag in ("EXCERPT_A", "TOPIC_A", "DOC_SHARED", "DOC_OTHER",
                    "SPEECH_A", "ONLY_A", "DERIVED_A"):
            self.assertNotIn(tag, shared)
        self.send(2)
        body = self.finish(3)
        self.assertIn("GROUP_INPUT", body)
        self.assertNotIn("GROUP_REPLY", body)
        self.room("pause", id=2)
        self.send(1, targets=[1, 2], text="BLOCKED", ok=False)
        self.send(1)
        body = self.finish(4)
        self.assertIn("DERIVED_A", body)
        self.assertNotIn("BLOCKED", body)
        self.assertEqual(len(self.pipe.rpc("turn/start")), 4)

    def test_group_retry_keeps_restricted_input_and_single_record(self):
        self.room("join", history="EXCERPT_A", docs=["SHARED"])
        self.room("join")
        self.send(2, text="HOLD")
        self.wait(1)
        serial = self.send(1, targets=[1, 2], text="ASK_GROUP")["serial"]
        self.room("cancel", id=1, serial=serial)
        self.room("retry", id=1, serial=serial)
        self.finish(1)
        body = self.finish(2)
        self.assertIn("ASK_GROUP", body)
        self.assertNotIn("EXCERPT_A", body)
        self.assertNotIn("DOC_SHARED", body)
        self.send(2)
        self.assertEqual(self.finish(3).count("ASK_GROUP"), 1)

    def test_named_or_recorded_no_broadcast_no_late_delivery(self):
        for _ in range(3):
            self.room("join")
        self.send(1, targets=[1, 2], replyTo=0, text="DECISION")
        self.send(2, targets=[1, 3], ok=False)
        self.send(1, targets=[True], ok=False)
        self.send(2, targets=[2, 2], ok=False)
        self.assertFalse(self.pipe.calls)
        self.send(1, requestId="once")
        self.send(1, requestId="once", ok=False)
        self.wait(1)
        self.send(1, ok=False)
        self.send(2)
        self.send(3)
        self.room("cancel", id=3, serial=4)
        self.room("retry", id=3, serial=4)
        self.room("leave", id=3)
        self.assertIn("DECISION", self.finish(1, "A_ONLY"))
        body = self.finish(2, "B_ONLY")
        self.assertIn("DECISION", body)
        self.assertNotIn("A_ONLY", body)
        self.pipe.wait(lambda: not self.w.room._running)
        self.assertEqual([r["id"] for r in self.rows("roomReply") if r["status"] == "done"], [1, 2])
        self.assertEqual(len(self.pipe.rpc("turn/start")), 2)
        self.assertEqual(self.rows("roomPost")[0]["recipients"], ["同名 · 1", "同名 · 2"])

    def test_revoking_document_while_waiting_for_sdk_write_and_no_resurrection(self):
        self.room("join", docs=["SHARED"])
        self.pipe.hold = "thread/start"
        self.send(1)
        self.pipe.wait(lambda: self.pipe.deferred)
        with self.pipe.client._lock:
            self.pipe.release()
            self.pipe.wait(lambda: self.pipe.client._router._pending_turn_requests)
            self.cmd("context", documents=[doc("SHARED", "private")])
        self.pipe.wait(lambda: not self.w.room._running)
        self.assertFalse(self.pipe.rpc("turn/start"))
        self.cmd("context", documents=[doc("SHARED")])
        self.room("resume", id=1)
        self.room("retry", id=1, serial=1, ok=False)
        self.send(1)
        self.assertNotIn("DOC_SHARED", self.finish(1))

    def test_invalid_update_and_reset_while_queued(self):
        self.room("join")
        self.room("join", docs=["SHARED"])
        self.send(1)
        self.wait(1)
        self.send(2)
        self.cmd("context", documents=99)
        self.room("resume", id=2, ok=False)
        self.room("leave", id=2)
        self.cmd("reset")
        self.pipe.wait(lambda: self.pipe.rpc("turn/interrupt"))
        self.pipe.finish(1, "LATE")
        self.assertFalse(self.w.room.members)
        self.assertNotIn("LATE", str(self.events))
        self.assertEqual(len(self.pipe.rpc("turn/start")), 1)

    def test_correction_during_queue_blocks_retry_and_clears_derived(self):
        self.room("join")
        self.room("join", channels=["mic"])
        self.time = 107.
        self.spoken("OLD_WORD", 101, 103)
        self.send(2)
        self.assertIn("OLD_WORD", self.finish(1, "OLD_GUESS"))
        self.send(1)
        self.wait(2)
        self.send(2)
        with self.w.lock:
            self.w.correct(dict(id=1, text="NEW_WORD"))
        self.room("retry", id=2, serial=3, ok=False)
        self.finish(2)
        self.send(2)
        body = self.finish(3)
        self.assertIn("NEW_WORD", body)
        self.assertNotIn("OLD_", body)

    def test_private_cue_does_not_inherit_practice_audio_even_after_leave(self):
        self.spoken("ORDINARY", 96, 98)
        self.room("join", practice=True)
        self.time = 110.
        self.spoken("DRAFT", 101, 103)
        self.assertNotIn("DRAFT", str(self.w._snapshot(True)))
        # 只有主动选中这一句时才作为本轮焦点。
        self.assertIn("DRAFT", str(self.w._snapshot(True, include=2)))
        self.room("leave", id=1)
        self.time = 130.
        self.spoken("LATE_DRAFT", 104, 107)
        self.spoken("STRADDLING", 109, 112)
        self.spoken("AFTER", 114, 120)
        for live in (True, False):
            params, _ = self.w._snapshot(live)
            self.assertEqual([r["text"] for r in params["turns"]], ["ORDINARY", "AFTER"])

    def test_untrusted_cannot_be_promoted_by_speaker_confirmation(self):
        self.room("join", channels=["mic"])
        self.time = 104.
        self.w._unverified.append(("mic", 101., 102.))
        self.spoken("UNTRUSTED", 101., 103.)
        with self.w.lock:
            self.w.correct({"id": 1, "speaker": "me"})
        self.spoken("TRUSTED_OK", 103., 104.)
        self.send(1)
        body = self.finish(1)
        self.assertIn("TRUSTED_OK", body)
        self.assertNotIn("UNTRUSTED", body)

    def test_protected_no_implicit_latest_or_late_unverified(self):
        self.cmd("start", source="text")
        self.room("join", practice=True)
        self.time = 104.
        self.spoken("NOT_SUBMITTED", 101., 103., "system")
        self.cmd("ask", action="latest")
        self.assertFalse(self.rows("pending"))
        self.room("leave", id=1)
        self.time = 109.
        self.w.append("me", "NO_CLOCK", "mic")
        self.w._unverified.append(("mic", 106., 107.))
        self.spoken("UNCERTAIN", 106., 108.)
        self.assertEqual(self.w._snapshot(False)[0]["turns"], [])
        self.spoken("OK_NOW", 108., 109., "system")
        self.assertEqual([r["text"] for r in self.w._snapshot(True)[0]["turns"]], ["OK_NOW"])

    def test_selected_practice_help_is_local_and_bound_to_active_question(self):
        self.cmd("start", source="text")
        self.room("join", practice=True)
        self.room("begin", id=1, step=0)
        self.finish(1, "为什么选这种架构？")
        self.time = 108.
        self.spoken("ORAL_DRAFT", 101, 103)
        self.cmd("ask", action="latest")
        self.assertEqual(self.rows("roomState")[-1]["members"][0]["helped"], [])
        self.cmd("ask", id=1)
        self.pipe.wait(lambda: "live" in self.pipe.agent.active)
        self.pipe.finish(2, "CUE_PRIVATE")
        self.pipe.wait(lambda: self.rows("result"))
        self.assertEqual(self.rows("roomState")[-1]["members"][0]["helped"], [1])
        self.room("review", id=1, step=1)
        body = self.wait(3)
        for private in ("ORAL_DRAFT", "CUE_PRIVATE", "曾求助"):
            self.assertNotIn(private, body)
        self.pipe.finish(3, "复盘完毕")
        self.pipe.wait(lambda: not self.w.room._running)
        self.assertIn("第 1 题曾求助", self.rows("roomReply")[-1]["text"])

    def test_selected_practice_sources_retract_all_and_do_not_enter_private_history(self):
        self.cmd("start", source="text")
        self.room("join", practice=True)
        self.time = 108.
        self.spoken("FIRST", 101, 103, "system")
        self.spoken("SECOND", 103.2, 106, "system")
        def ask():
            self.cmd("ask", id=2, startId=1, sourceIds=[1, 2])
        ask()
        self.pipe.wait(lambda: "live" in self.pipe.agent.active)
        self.pipe.finish(1, "DERIVED_ONLY")
        self.pipe.wait(lambda: self.rows("result"))
        self.assertNotIn("DERIVED_ONLY", str(self.w._snapshot(True)))
        self.cmd("correct", id=1, text="FIX_FIRST")
        self.assertTrue(self.rows("invalidated")[-1]["cueSerials"])
        self.pipe.hold = "thread/start"
        ask()
        self.pipe.wait(lambda: self.pipe.deferred)
        with self.pipe.client._lock:
            self.pipe.release()
            self.pipe.wait(lambda: self.pipe.client._router._pending_turn_requests)
            self.cmd("correct", id=1, text="CHANGED_AGAIN")
        self.pipe.wait(lambda: not self.pipe.agent.active)
        self.assertEqual(len(self.pipe.rpc("turn/start")), 1)

    def test_narrower_practice_selection_never_reuses_the_wider_thread(self):
        self.pipe.agent.prime = Mock()
        self.cmd("start", source="text")
        self.room("join", practice=True)
        self.time = 108.
        self.spoken("FIRST_SECRET", 101, 103, "system")
        self.spoken("SECOND", 103.2, 106, "system")
        self.cmd("ask", id=2, startId=1, sourceIds=[1, 2])
        self.pipe.wait(lambda: "live" in self.pipe.agent.active)
        self.pipe.finish(1, "BOTH_DERIVED")
        self.pipe.wait(lambda: self.rows("result"))
        first = self.rows("result")[0]["serial"]
        self.cmd("ask", id=2, startId=2, sourceIds=[2])
        self.pipe.wait(lambda: self.pipe.agent.active.get("live", (None, None))[1] == "2")
        left, right = self.pipe.rpc("turn/start")
        self.assertIn("FIRST_SECRET", str(left["input"]))
        self.assertIn("SECOND", str(right["input"]))
        self.assertNotIn("FIRST_SECRET", str(right["input"]))
        self.assertNotIn("BOTH_DERIVED", str(right["input"]))
        self.assertNotEqual(left["threadId"], right["threadId"])
        self.cmd("correct", id=1, text="FIRST_CORRECTED")
        self.assertEqual(self.rows("invalidated")[-1]["cueSerials"], [first])
        self.pipe.finish(2, "SECOND_ONLY")
        self.pipe.wait(lambda: len(self.rows("result")) == 2)
        released = {row["threadId"] for row in self.pipe.rpc("thread/unsubscribe")}
        self.assertTrue({left["threadId"], right["threadId"]} <= released)
        self.assertEqual(self.rows("result")[-1]["result"]["headline"], "SECOND_ONLY")

    def test_queued_cancellation_does_not_forward_old_prompt_or_reuse_old_model(self):
        self.room("join")
        self.room("join")
        self.send(1)
        self.wait(1)
        self.send(2, text="CANCELLED")
        self.room("cancel", id=2, serial=2)
        self.send(2, text="KEEP")
        self.finish(1)
        body = self.finish(2)
        self.assertNotIn("CANCELLED", body)
        self.assertIn("KEEP", body)
        self.send(1)
        self.wait(3)
        self.send(2)
        self.room("cancel", id=2, serial=5)
        self.pipe.agent.items.append(dict(id="next", default=False, efforts=["low"], defaultEffort="low"))
        self.cmd("options", model="next")
        self.room("retry", id=2, serial=5)
        self.finish(3)
        self.finish(4)
        self.assertEqual(self.pipe.rpc("turn/start")[-1]["model"], "next")

    def test_private_practice_long_pause_edit_skip_help_retry_and_review(self):
        seen, gate = [], Event()
        def member(prompt, cancel, **kw):
            seen.append(prompt)
            if len(seen) == 3:
                raise RuntimeError("Codex 断开。")
            if len(seen) == 1:
                gate.wait(1)
            return f"第{len(seen)}轮"
        self.w.agent.member = member
        self.room("join", channels=["mic"])
        self.room("join", practice=True, channels=["mic"], ok=False)
        self.room("join", practice=True)
        self.room("join", practice=True, ok=False)
        self.send(2, ok=False)
        def act(op, step, ok=True, **kw):
            return self.room(op, ok=ok, id=2, step=step, **kw)
        def idle():
            self.pipe.wait(lambda: not self.w.room._running)
        act("begin", 0)
        act("begin", 0, ok=False)
        gate.set()
        idle()
        for step in range(1, 11):
            self.assertEqual(self.w.room.members[2].step, step)
            n = len(seen)
            self.time += 130
            self.spoken(f"UNSENT_{step}", self.time-90, self.time-88)
            if step in (1, 7):
                act("help", step, draft="PRIVATE_HELP")
            self.assertEqual(len(seen), n)
            if step == 10:
                break
            if step == 4:
                act("skip", step, text="SKIPPED")
            else:
                act("submit", step, text=f"EDITED_{step}")
            idle()
            self.assertEqual(len(seen), n+1)
            if step == 2:
                self.room("retry", id=2, serial=3)
                idle()
                self.assertEqual(seen[-1], seen[-2])
                self.room("retry", id=2, serial=3, ok=False)
            act("submit", step, ok=False, text="DUPLICATE")
        act("review", 10)
        idle()
        self.assertEqual(self.w.room.members[2].phase, "ended")
        self.assertIn("第 1、7 题曾求助", self.rows("roomReply")[-1]["text"])
        self.assertEqual(len(seen), 12)
        self.assertEqual(seen[-1].count("EDITED_2"), 1)
        self.assertEqual(len(json.loads(seen[-1].split("\n", 1)[1])["往来"]), 9)
        self.send(1)
        idle()
        for t in ["UNSENT", "SKIPPED", "求助", "PRIVATE_HELP", "DUPLICATE"]:
            self.assertNotIn(t, str(seen))
        self.assertNotIn("EDITED", seen[-1])
        act("submit", 10, text="已结束", ok=False)
