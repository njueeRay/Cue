"""RC2 A02/A07。复用合成 SDK 管道，逐条检查下一次 turn/start 的完整往来。"""
import json
import unittest

from tests import test_room08


class Order(unittest.TestCase):
    def setUp(self):
        self.r = test_room08.Rooms()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()

    def history(self, n, member=1):
        self.r.send(member, text="核对")
        return json.loads(self.r.finish(n).split("\n", 1)[1])["往来"]

    def test_a02_correction_during_answer_keeps_acceptance_order(self):
        r = self.r
        r.room("join")
        r.send(1, text="金额 5")
        r.wait(1)
        r.send(1, replyTo=0, text="改为 8")
        self.assertNotIn("改为 8", r.finish(1, "旧答"))
        self.assertEqual(self.history(2), [["用户", "金额 5"], ["成员", "旧答"], ["用户", "改为 8"]])

    def test_a02_control_correction_after_answer(self):
        r = self.r
        r.room("join")
        r.send(1, text="金额 5")
        r.finish(1, "旧答")
        r.send(1, replyTo=0, text="改为 8")
        self.assertEqual(self.history(2), [["用户", "金额 5"], ["成员", "旧答"], ["用户", "改为 8"]])

    def test_a07_pause_keeps_independent_record_only(self):
        r = self.r
        r.room("join", channels=["mic"])
        r.send(1, replyTo=0, text="只记文字")
        r.time = 110.
        r.spoken("授权转写", 101, 104)
        r.send(1, text="根据原话回答")
        self.assertIn("授权转写", r.finish(1, "转写衍生"))
        r.room("pause", id=1)
        r.room("resume", id=1)
        self.assertEqual(self.history(2), [["用户", "只记文字"]])

    def test_a07_control_pause_without_audio(self):
        r = self.r
        r.room("join", channels=["mic"])
        r.send(1, replyTo=0, text="只记文字")
        r.room("pause", id=1)
        r.room("resume", id=1)
        self.assertEqual(self.history(1), [["用户", "只记文字"]])

    def test_a07_overflow_refuses_all_recipients_before_post(self):
        r = self.r
        r.room("join")
        r.room("join")
        texts = [str(i).zfill(2) + "文" * 11998 for i in range(13)]
        for text in texts:
            r.send(2, replyTo=0, text=text)
        ack = r.send(1, targets=[1, 2], replyTo=0, text="拒" * 12000, ok=False)
        self.assertIn("草稿", ack["message"])
        self.assertEqual(len(r.rows("roomPost")), 13)
        self.assertFalse(r.pipe.calls)
        self.assertEqual(self.history(1), [])
        self.assertEqual(self.history(2, member=2), [["用户", t] for t in texts])

    def test_a02_queued_cancel_drops_only_pending_pair(self):
        r = self.r
        r.room("join")
        r.room("join")
        r.send(1)
        r.wait(1)
        serial = r.send(2, text="不应再出现")["serial"]
        r.send(2, replyTo=0, text="保留我")
        r.room("cancel", id=2, serial=serial)
        r.finish(1)
        self.assertEqual(self.history(2, member=2), [["用户", "保留我"]])

    def test_a02_retry_uses_original_position_and_frozen_input(self):
        r = self.r
        r.room("join")
        r.room("join")
        r.send(1)
        r.wait(1)
        old = r.send(2, text="初稿")["serial"]
        r.send(2, replyTo=0, text="第一次修订")
        r.room("cancel", id=2, serial=old)
        self.assertNotEqual(r.room("retry", id=2, serial=old)["serial"], old)
        r.send(2, replyTo=0, text="第二次修订")
        r.finish(1)
        self.assertNotIn("修订", r.finish(2, "初稿的回复"))
        self.assertEqual(self.history(3, member=2), [
            ["用户", "初稿"], ["成员", "初稿的回复"], ["用户", "第一次修订"], ["用户", "第二次修订"]])

    def test_a07_pending_input_counts_before_shared_post(self):
        r = self.r
        r.room("join")
        r.room("join")
        for _ in range(12):
            r.send(1, replyTo=0, text="文" * 12000)
        r.send(1, text="问" * 12000)
        r.wait(1)
        # 另一个成员被点名，接收人 1 正在回答。即使原文能放下，转义后也会超限。
        r.send(2, targets=[2, 1], text='"' * 2500, ok=False)
        r.send(1, replyTo=0, text="修订")
        r.finish(1, "答")
        self.assertEqual(self.history(2)[-3:], [["用户", "问" * 12000], ["成员", "答"], ["用户", "修订"]])
        self.assertEqual(self.history(3, member=2), [])

    def test_a07_unexpected_long_answer_fails_visibly_and_can_retry(self):
        r = self.r
        r.room("join")
        for _ in range(13):
            r.send(1, replyTo=0, text="文" * 12000)
        serial = r.send(1, text="问")["serial"]
        r.wait(1)
        r.send(1, replyTo=0, text="保留修订")
        r.pipe.finish(1, "长" * 5000)
        r.pipe.wait(lambda: not r.w.room._running)
        failure = r.rows("roomReply")[-1]
        self.assertEqual(failure["status"], "failed")
        self.assertIn("容量", failure["message"])
        self.assertTrue(failure["retryable"])
        r.room("retry", id=1, serial=serial)
        r.wait(2)
        r.pipe.finish(2, "短答")
        r.pipe.wait(lambda: not r.w.room._running)
        r.send(1)
        log = json.loads(r.wait(3).split("\n", 1)[1])["往来"]
        self.assertEqual(len(log), 16)
        self.assertEqual(log[-3:], [["用户", "问"], ["成员", "短答"], ["用户", "保留修订"]])
        r.pipe.finish(3, "完成")

    def test_a07_document_revoke_keeps_only_standalone_text(self):
        r = self.r
        r.room("join", docs=["SHARED"])
        r.send(1, replyTo=0, text="独立记录")
        r.send(1, text="根据资料回答")
        self.assertIn("DOC_SHARED", r.finish(1, "资料衍生"))
        r.cmd("context", documents=[test_room08.doc("SHARED", "private")])
        r.room("resume", id=1)
        self.assertEqual(self.history(2), [["用户", "独立记录"]])

    def test_a07_practice_boundary_drops_indirect_audio_dependency(self):
        r = self.r
        r.room("join", channels=["mic"])
        r.send(1, text="独立提问")
        r.finish(1, "独立答复")
        r.time = 110.
        r.spoken("现场第一句", 101, 104)
        r.send(1, text="依据现场")
        r.finish(2, "首次衍生")
        # 旧句已退出最近 32 句，后续回答仍可从历史读到其衍生信息。
        r.time = 200.
        for i in range(32):
            r.spoken(f"新句{i}", 111 + i * 2, 112 + i * 2)
        r.send(1, text="继续")
        prompt = r.finish(3, "二次衍生")
        self.assertNotIn("现场第一句", prompt)
        self.assertIn("首次衍生", prompt)
        r.room("join", practice=True)
        self.assertEqual(self.history(4), [["用户", "独立提问"], ["成员", "独立答复"]])

    def test_a02_repeated_queued_cancel_releases_frozen_prompts(self):
        r = self.r
        r.room("join")
        r.room("join")
        r.send(1)
        r.wait(1)
        for i in range(8):
            serial = r.send(2, text=str(i) * 12000)["serial"]
            r.room("cancel", id=2, serial=serial)
        self.assertEqual(len(r.w.room._queue), 0)
        r.finish(1)
        self.assertEqual(self.history(2, member=2), [])

    def test_a07_record_cannot_consume_last_possible_exchange(self):
        from engine.limits import MAX_TOTAL_CHARS
        r = self.r
        r.room("join")
        r.room("join")
        # 同名、同职责。由实际 SDK 正文测出静态开销，构造刚好只能容纳记录的边界。
        r.send(1, text="问")
        remaining = MAX_TOTAL_CHARS - len(r.finish(1))
        overhead = len(json.dumps(["用户", ""], ensure_ascii=False, separators=(",", ":"))) + 1
        while remaining > 12000 + overhead:
            r.send(2, replyTo=0, text="文" * 12000)
            remaining -= 12000 + overhead
        r.send(2, replyTo=0, text="补" * (remaining - overhead), ok=False)
        r.send(2, text="问")
        r.finish(2, "答")


class PracticeRC3(unittest.TestCase):
    """RC3 练习。SDK 写入使用合成管道，含私人提示和主持并发。"""

    def setUp(self):
        self.r = test_room08.Rooms()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()

    def begin(self, *, docs=()):
        r = self.r
        if docs:
            r.cmd("context", documents=list(docs))
        r.room("join", practice=True, docs=[d["id"] for d in docs])
        r.room("begin", id=1, step=0)
        r.finish(1, "第一题")

    def complete(self, turn, answer):
        r = self.r
        body = r.wait(turn)
        r.pipe.finish(turn, answer)
        r.pipe.wait(lambda: not r.w.room._running)
        return json.loads(body.split("\n", 1)[1])

    def help_and_review(self, state):
        r = self.r
        r.cmd("start", source="text")
        self.begin()
        r.time = 108.
        r.spoken("未交的口述", 101, 103)
        if state == "paused":
            r.room("pause", id=1)
        if state == "busy":
            serial = r.room("submit", id=1, step=1, text="撤销的初稿")["serial"]
            r.wait(2)
        r.cmd("ask", id=1)
        r.pipe.wait(lambda: "live" in r.pipe.agent.active)
        live = 3 if state == "busy" else 2
        recorded = r.rows("roomState")[-1]["members"][0]["helped"]
        if state == "paused":
            r.room("resume", id=1)
        if state == "busy":
            r.room("cancel", id=1, serial=serial)
            r.pipe.finish(2, "已取消的追问")
            r.pipe.wait(lambda: not r.w.room._running)
        r.room("submit", id=1, step=1, text="改交答案")
        self.complete(live + 1, "第二题")
        # 私人回复迟到，不能把求助记在新题。
        r.pipe.finish(live, "私人提示")
        r.pipe.wait(lambda: r.rows("result"))
        r.room("review", id=1, step=2)
        review = self.complete(live + 2, "复盘")
        self.assertEqual(review["往来"], [[1, "第一题", "改交答案"]])
        for word in ("未交的口述", "私人提示", "曾求助"):
            self.assertNotIn(word, str(review))
        self.assertEqual(recorded, [1])
        self.assertEqual(r.rows("roomState")[-1]["members"][0]["helped"], [1])
        self.assertIn("第 1 题曾求助", r.rows("roomReply")[-1]["text"])

    def test_a06_control_help_during_question(self):
        self.help_and_review("answering")

    def test_a06_help_during_pause_resume(self):
        self.help_and_review("paused")

    def test_a06_help_during_generation_cancel_resubmit(self):
        self.help_and_review("busy")

    def test_a07_exact_limit_rejects_before_post_then_shorter_answer_can_review(self):
        from engine.limits import MAX_TOTAL_CHARS
        r = self.r
        docs = [dict(id=str(i), name=str(i), kind="project", text="文" * n)
                for i, n in enumerate((60000, 60000, 36000))]
        self.begin(docs=docs)
        m = r.w.room.members[1]
        size = MAX_TOTAL_CHARS - len(m.prompt("submit", "", {}))
        self.assertTrue(0 < size < 12000)
        self.assertEqual(len(m.prompt("submit", "答" * size, {})), MAX_TOTAL_CHARS)
        ack = r.room("submit", id=1, step=1, text="答" * size, ok=False)
        self.assertIn("复盘", ack["message"])
        self.assertEqual((m.step, m.question, m.log), (1, "第一题", []))
        self.assertEqual(len(r.rows("roomPost")), 1)
        r.room("submit", id=1, step=1, text="短答")
        self.complete(2, "第二题")
        r.room("review", id=1, step=2)
        review = self.complete(3, "复盘")
        self.assertEqual(review["往来"], [[1, "第一题", "短答"]])
        self.assertEqual([row[1] for row in review["资料"]], [d["text"] for d in docs])
        self.assertEqual(m.phase, "ended")

    def test_a07_generated_question_too_long_preserves_previous_step(self):
        from engine.limits import MAX_TOTAL_CHARS
        r = self.r
        self.begin()
        m = r.w.room.members[1]
        r.room("submit", id=1, step=1, text="初稿")
        self.complete(2, '"' * (MAX_TOTAL_CHARS // 2))
        self.assertEqual(r.rows("roomReply")[-1]["status"], "failed")
        self.assertIn("复盘", r.rows("roomReply")[-1]["message"])
        self.assertEqual((m.step, m.question, m.log), (1, "第一题", []))
        r.room("submit", id=1, step=1, text="改交")
        self.complete(3, "短题")
        r.room("review", id=1, step=2)
        self.assertEqual(self.complete(4, "复盘")["往来"], [[1, "第一题", "改交"]])

    def test_a06_explicit_help_is_local_only_current_step_once(self):
        r = self.r
        self.begin()
        r.room("pause", id=1)
        r.room("help", id=1, step=2, ok=False)
        r.room("help", id=1, step=1, text="仅私聊")
        r.room("resume", id=1)
        r.room("skip", id=1, step=1)
        r.wait(2)
        r.room("help", id=1, step=1, text="仅私聊")
        before = len(r.rows("roomState"))
        with r.w.lock:
            r.w.room.mark_help()
        self.assertEqual(len(r.rows("roomState")), before)
        self.complete(2, "第二题")
        r.room("help", id=1, step=1, ok=False)
        r.room("review", id=1, step=2)
        review = self.complete(3, "复盘")
        self.assertNotIn("仅私聊", str(review))
        self.assertEqual(r.w.room.members[1].helped, {1})
        r.room("help", id=1, step=2, ok=False)

    def test_a07_begin_refused_then_revoke_and_resume(self):
        r = self.r
        docs = [dict(id=str(i), name=str(i), kind="project", text="文" * n)
                for i, n in enumerate((60000, 60000, 40000))]
        r.cmd("context", documents=docs)
        r.room("join", practice=True, docs=["0", "1", "2"])
        ack = r.room("begin", id=1, step=0, ok=False)
        self.assertIn("撤回", ack["message"])
        self.assertFalse(r.rows("roomPost"))
        self.assertFalse(r.pipe.rpc("turn/start"))
        r.cmd("context", documents=docs[:1])
        r.room("resume", id=1)
        r.room("begin", id=1, step=0)
        self.complete(1, "第一题")
        r.room("review", id=1, step=1)
        review = self.complete(2, "复盘")
        self.assertEqual(review["资料"], [["0", "文" * 60000]])

    def test_a07_at_review_limit_skip_refused_review_still_works(self):
        from unittest.mock import patch
        r = self.r
        self.begin()
        m = r.w.room.members[1]
        limit = len(m.prompt("review", "", {}))
        with patch("engine.room.MAX_TOTAL_CHARS", limit):
            r.room("skip", id=1, step=1, ok=False)
            r.room("submit", id=1, step=1, text="一", ok=False)
            self.assertEqual((m.step, m.log), (1, []))
            r.room("review", id=1, step=1)
            self.assertEqual(len(r.wait(2)), limit)
            self.complete(2, "复盘")
            self.assertEqual(m.phase, "ended")

    def test_a07_oversized_followup_retry_commits_once(self):
        from unittest.mock import patch
        r = self.r
        self.begin()
        m = r.w.room.members[1]
        with patch("engine.room.MAX_TOTAL_CHARS", len(m.prompt("review", "", {})) + 64):
            serial = r.room("submit", id=1, step=1, text="答")["serial"]
            self.complete(2, "题" * 80)
            self.assertEqual(r.rows("roomReply")[-1]["status"], "failed")
            r.room("retry", id=1, serial=serial)
            self.complete(3, "第二题")
            r.room("review", id=1, step=2)
            review = self.complete(4, "复盘")
            self.assertEqual(review["往来"], [[1, "第一题", "答"]])
