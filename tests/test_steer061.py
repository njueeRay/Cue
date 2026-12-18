"""合成 SDK 收发。保留真实轮次路由、回执解析和取消逻辑，不启动服务或访问账号。"""
import json
import threading
import time
import unittest
from unittest.mock import Mock

from engine.participant import Participant, _Client, _Lane
from engine.research import Research, checked_plan, plan_inputs
from engine.workspace import Workspace


TASK = "查甲公司的官网招聘岗位"
FIX = "我指的是联发科"
OLD = "https://old.example/jobs"
NEW = "https://new.example/jobs"


def plan(*terms, question=""):
    action = "search" if terms else "clarify" if question else "discuss"
    return json.dumps(dict(action=action, terms=terms, question=question, authorized=bool(terms)),
                      ensure_ascii=False)


class Steering(unittest.TestCase):
    def setUp(self, **options):
        self.events, self.calls, self.starts = [], [], {}
        self.proposals_seen = 0
        self.agent = a = Participant()
        self.client = c = a.client = _Client()
        c._write_message = self.write
        c.call = Mock()  # 线程退订也不访问外部
        a._connect = Mock(return_value=c)
        a._capability = Mock(return_value=True)
        a._open = Mock(side_effect=lambda client, version, model, effort, live=False, **kw:
                       _Lane(client, f"thread-{a._open.call_count}", model, effort, version, **kw))
        a._disconnect = Mock()
        self.w = Workspace(self.events.append, agent=a, history=Mock(), **options)
        self.addCleanup(self.w.close)
        self.send("options", preference="STYLE_ONLY")
        self.send("context", documents=[dict(id="1", name="a", kind="prep", text="DOC_ONLY")])

    def write(self, msg):
        self.calls.append(msg)
        result = {}
        if msg["method"] == "turn/start":
            tid = str(len(self.starts) + 1)
            self.starts[tid] = msg["params"]
            result = {"turn": dict(id=tid, status="inProgress", items=[], itemsView="full")}
        elif msg["method"] == "turn/steer":
            return  # 由用例控制回执时序
        self.client._router.route_response(dict(id=msg["id"], result=result))

    def rpc(self, method):
        return [r for r in self.calls if r["method"] == method]

    def confirm(self, *, turn=None, error=None):
        req = self.rpc("turn/steer")[-1]
        reply = dict(error=error) if error else dict(result=dict(turnId=turn or req["params"]["expectedTurnId"]))
        self.client._router.route_response(dict(id=req["id"], **reply))

    def send(self, cmd, **kw):
        self.w.handle(dict(sid=self.w.sid, cmd=cmd, **kw))

    def rows(self, event):
        return [row for row in self.events if row["event"] == event]

    def wait(self, test):
        deadline = time.monotonic() + 2
        while not test():
            if time.monotonic() > deadline:
                self.fail((self.events, list(self.starts), self.agent.active))
            time.sleep(.002)

    def at(self, turn):
        self.wait(lambda: self.agent.active.get("chat", (None, None))[1] == str(turn))
        return self.starts[str(turn)]["input"][0]["text"]

    def event(self, number, method, **values):
        tid = str(number)
        fields = dict(threadId=self.starts[tid]["threadId"], turnId=tid, **values)
        self.client._router.route_notification(self.client._coerce_notification(method, fields))

    def finish(self, turn, text):
        item = dict(type="agentMessage", id="a", phase="final_answer", text=text)
        self.event(turn, "item/completed", item=item, completedAtMs=1)
        self.event(turn, "turn/completed", turn=dict(id=str(turn), status="completed", items=[], itemsView="full"))

    def web(self, turn, url):
        item = dict(type="webSearch", id="w", query="查询", results=[dict(url=url)])
        self.event(turn, "item/completed", item=item, completedAtMs=1)
        self.finish(turn, "公开证据 " + url)

    def proposal(self, query):
        self.wait(lambda: len(self.rows("chatSearch")) > self.proposals_seen or not self.w.chat_busy)
        self.proposals_seen += 1
        rows = self.rows("chatSearch")
        self.assertEqual(len(rows), self.proposals_seen)
        row = rows[-1]
        self.assertIs(type(row["serial"]), int)
        self.assertIs(type(row["planId"]), str)
        self.assertTrue(row["planId"].strip())
        self.assertEqual((row["sid"], row["serial"], row["query"]), (self.w.sid, self.w.chat_id, query))
        return row

    def decide(self, row, allow):
        self.send("searchDecision", serial=row["serial"], planId=row["planId"], allow=allow)

    def approve(self, query):
        self.decide(self.proposal(query), True)

    def public_count(self):
        return sum(bool(call.kwargs.get("public")) for call in self.agent._open.call_args_list)

    def start(self, *, search=True):
        self.send("chat", text=TASK, requestId="chat")
        self.at(1)
        self.finish(1, plan("甲公司", "招聘") if search else plan())
        if search:
            self.approve("甲公司 招聘")
        self.at(2)

    def steer(self, text=FIX, request="s"):
        self.send("steer", serial=self.w.chat_id, text=text, requestId=request)

    def ended(self):
        self.w.chat_thread.join(2)
        self.assertFalse(self.w.chat_thread.is_alive())
        self.assertFalse(self.w.chat_busy or self.agent.active or self.client._router._turn_notifications)

    def test_public_correction_interrupts_and_replans_before_synthesis(self):
        self.start()
        self.assertEqual(self.at(2), "甲公司 招聘")
        self.event(2, "item/started", startedAtMs=1, item=dict(type="webSearch", id="w", query="旧活动"))
        self.wait(lambda: self.rows("chatActivity"))
        serial = self.w.chat_id
        self.steer()
        revised = self.at(3)
        self.assertIn(TASK, revised)
        self.assertIn(FIX, revised)
        self.assertNotIn("DOC_ONLY", revised)
        self.assertNotIn("STYLE_ONLY", revised)
        self.assertFalse(self.rpc("turn/steer"))
        self.wait(lambda: self.rpc("turn/interrupt"))
        self.assertEqual(self.rpc("turn/interrupt")[0]["params"], dict(threadId="thread-2", turnId="2"))
        ack, = self.rows("steered")
        self.assertEqual(ack, dict(event="steered", sid=self.w.sid, serial=serial, requestId="s",
                                   text=FIX, resetActivity=True))
        after = self.events.index(ack) + 1
        self.assertEqual(self.events[after], dict(event="chatPreview", sid=self.w.sid, serial=serial, text=""))
        self.web(2, OLD)  # 旧轮退订后收到最后的来源、回答、完成
        self.finish(3, plan("联发科", "官网", "招聘"))
        self.approve("联发科 官网 招聘")
        self.assertEqual(self.at(4), "联发科 官网 招聘")
        self.web(4, NEW)
        prompt = self.at(5)
        for expected in (TASK, FIX, "DOC_ONLY", "STYLE_ONLY", NEW):
            self.assertIn(expected, prompt)
        self.assertNotIn(OLD, prompt)
        self.finish(5, "新答案 " + NEW)
        self.ended()
        self.assertNotIn(OLD, str(self.events[after:]))
        self.assertNotIn("旧活动", str(self.events[after:]))
        self.assertEqual(len(self.rows("chatPending")), 1)
        self.assertEqual([r["serial"] for r in self.rows("chatResult")], [serial])
        self.assertFalse(self.rows("notice") or self.rows("chatFailed"))
        self.assertEqual([m.text for m in self.w.messages], [TASK, FIX, "新答案 " + NEW])

    def test_planning_second_correction_and_ambiguity(self):
        self.send("chat", text=TASK)
        self.at(1)
        self.send("steer", text="请看另一家", requestId="a")  # 旧客户端省略 serial
        self.assertIn("请看另一家", self.at(2))
        self.steer("同名的那个", "b")
        self.assertIn('["请看另一家", "同名的那个"]', self.at(3))
        self.finish(3, plan(question="你要查哪家公司的官网？"))
        self.ended()
        self.assertEqual([r["requestId"] for r in self.rows("steered")], ["a", "b"])
        self.assertFalse(self.rpc("turn/steer"))
        self.assertTrue(all("outputSchema" in params for params in self.starts.values()))
        self.assertEqual(self.rows("chatResult")[0]["text"], "你要查哪家公司的官网？")

    def test_research_synthesis_discards_old_evidence_even_on_retry(self):
        self.start()
        self.web(2, OLD)
        self.assertIn(OLD, self.at(3))
        self.event(3, "item/started", startedAtMs=1, item=dict(type="agentMessage", id="a", phase="final_answer"))
        self.event(3, "item/agentMessage/delta", itemId="a", delta="旧稿")
        self.wait(lambda: self.rows("chatPreview"))
        self.steer("换成乙公司")
        self.assertIn("换成乙公司", self.at(4))
        self.assertFalse(self.rpc("turn/steer"))
        self.finish(4, plan("乙公司", "招聘"))
        self.approve("乙公司 招聘")
        self.assertEqual(self.at(5), "乙公司 招聘")
        self.web(5, NEW)
        self.assertNotIn(OLD, self.at(6))
        self.event(6, "error", willRetry=False, error=dict(message="synthetic", codexErrorInfo="serverOverloaded"))
        self.ended()
        self.send("chat", retry=self.rows("chatFailed")[0]["serial"])
        prompt = self.at(7)
        self.assertNotIn(OLD, prompt)
        self.assertIn(NEW, prompt)
        self.assertEqual(prompt.count("换成乙公司"), 1)
        self.finish(7, "正确答复")
        self.ended()
        self.assertIn(NEW, self.rows("chatResult")[0]["text"])
        self.assertNotIn(OLD, str(self.w.messages))

    def test_plain_turn_uses_sdk_and_does_not_classify_words(self):
        self.start(search=False)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        params = self.rpc("turn/steer")[0]["params"]
        self.assertEqual((params["threadId"], params["expectedTurnId"], params["input"][0]["text"]),
                         ("thread-2", "2", FIX))
        self.confirm()
        self.wait(lambda: self.rows("steered"))
        self.assertFalse(self.rows("steered")[0].get("resetActivity"))
        self.finish(2, "确认")
        self.ended()
        self.assertFalse(self.rpc("turn/interrupt"))
        self.assertEqual([m.text for m in self.w.messages], [TASK, FIX, "确认"])
        self.assertEqual([m["text"] for m in self.agent.work.history], [TASK, FIX, "确认"])

    def test_steer_freezes_outgoing_message_and_streams_shorter_revision(self):
        self.start(search=False)

        def stream(key, text, start=True):
            if start:
                self.event(2, "item/started", startedAtMs=1,
                           item=dict(type="agentMessage", id=key, phase="final_answer", text=""))
            self.event(2, "item/agentMessage/delta", itemId=key, delta=text)

        stream("old", "下面提供十步完整方案")
        self.wait(lambda: self.rows("chatPreview"))
        self.steer("只说第一步")
        self.wait(lambda: self.rpc("turn/steer"))
        self.confirm()
        self.wait(lambda: self.rows("steered"))
        stream("old", "继续输出旧稿", start=False)
        self.event(2, "item/completed", completedAtMs=1, item=dict(
            type="agentMessage", id="old", phase="final_answer", text="下面提供十步完整方案继续输出旧稿"))
        stream("a", "新")
        self.wait(lambda: len(self.rows("chatPreview")) >= 2)
        self.assertEqual([x["text"] for x in self.rows("chatPreview")], ["下面提供十步完整方案", "新"])
        self.finish(2, "新稿")
        self.ended()
        self.assertEqual([r["text"] for r in self.rows("chatResult")], ["新稿"])
        self.assertEqual(len(self.starts), 2)

    def test_completion_during_native_receipt_cannot_commit_old_answer(self):
        self.start(search=False)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.finish(2, "已过期的最终答复")
        self.wait(lambda: self.w._chat_run.finished)
        self.assertFalse(self.rows("chatResult") or self.w.messages)
        self.confirm()
        self.assertIn(FIX, self.at(3))
        self.assertTrue(self.rows("steered")[0]["resetActivity"])
        self.finish(3, plan())
        prompt = self.at(4)
        self.assertNotIn("已过期", prompt)
        self.assertIn(FIX, prompt)
        self.assertNotEqual(self.starts["2"]["threadId"], self.starts["4"]["threadId"])
        self.finish(4, "新稿")
        self.ended()
        self.assertEqual([r["text"] for r in self.rows("chatResult")], ["新稿"])
        self.assertEqual([m.text for m in self.w.messages], [TASK, FIX, "新稿"])

    def test_server_already_ended_before_notification(self):
        self.start(search=False)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.confirm(error=dict(code=-32602, message="no active turn to steer"))
        self.assertIn(FIX, self.at(3))
        self.finish(3, plan(question="具体指哪家？"))
        self.ended()
        self.assertEqual(len(self.rows("steered")), 1)
        self.assertFalse(self.rows("notice"))

    def test_terminal_before_unregister_does_not_accept_stale_turn(self):
        self.start(search=False)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        unregister = self.client.unregister_turn_notifications

        def intercept(tid):
            if tid == "2":
                entered.set()
                release.wait(2)
            unregister(tid)

        self.client.unregister_turn_notifications = intercept
        self.finish(2, "旧终态")
        self.assertTrue(entered.wait(1))
        self.steer()
        self.wait(lambda: self.rows("steered"))
        release.set()
        self.assertIn(FIX, self.at(3))
        self.assertFalse(self.rpc("turn/steer"))
        self.finish(3, plan(question="具体指哪家？"))
        self.ended()
        self.assertEqual([r["text"] for r in self.rows("chatResult")], ["具体指哪家？"])

    def test_next_plain_turn_can_steer_on_reused_research_thread(self):
        self.start()
        self.web(2, OLD)
        self.at(3)
        self.finish(3, "结果 " + OLD)
        self.ended()
        self.send("chat", text="整理一下刚才的回答")
        self.at(4)
        self.finish(4, plan())
        self.at(5)
        self.assertEqual(self.starts["3"]["threadId"], self.starts["5"]["threadId"])
        self.steer("压缩成一句话")
        self.wait(lambda: self.rpc("turn/steer"))
        self.confirm()
        self.wait(lambda: self.rows("steered"))
        self.finish(5, "一句话")
        self.ended()
        self.assertFalse(self.rows("steered")[0].get("resetActivity"))

    def test_refusal_and_wrong_turn_are_not_a_restart(self):
        self.start(search=False)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.steer("并行补充", "busy")
        self.confirm(error=dict(code=-32602, message="policy denied PRIVATE_RAW"))
        self.wait(lambda: len(self.rows("notice")) == 2)
        self.steer("错回执", "bad")
        self.wait(lambda: len(self.rpc("turn/steer")) == 2)
        self.confirm(turn="wrong")
        self.wait(lambda: len(self.rows("notice")) == 3)
        self.finish(2, "原要求答复")
        self.ended()
        self.assertEqual([(r["requestId"], r["serial"]) for r in self.rows("notice")],
                         [(r, self.w.chat_id) for r in ("busy", "s", "bad")])
        self.assertFalse(self.rows("steered") or self.rpc("turn/interrupt"))
        self.assertNotIn("PRIVATE_RAW", str(self.events))
        self.assertEqual([m.text for m in self.w.messages], [TASK, "原要求答复"])

    def test_cancel_during_rpc_releases_waiter_without_late_ack(self):
        self.start(search=False)
        serial = self.w.chat_id
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.send("cancel", lane="chat", serial=serial)
        self.w.steer_thread.join(1)
        self.assertFalse(self.w.steer_thread.is_alive())
        self.ended()
        self.send("chat", text="下一题")
        self.at(3)
        self.confirm()
        self.finish(2, "迟到")
        self.send("steer", text=FIX, serial=serial, requestId="expired")
        self.send("steer", text=FIX, serial=True, requestId="invalid")
        self.steer("", "blank")
        self.finish(3, plan(question="请再说明一下？"))
        self.ended()
        self.steer(request="ended")
        self.assertFalse(self.rows("steered"))
        self.assertEqual([r["serial"] for r in self.rows("chatCancelled")], [serial])
        self.assertEqual([r["requestId"] for r in self.rows("notice")], ["expired", "invalid", "blank", "ended"])
        self.assertEqual(self.rows("notice")[0]["serial"], serial)
        self.assertEqual([m.text for m in self.w.messages], ["下一题", "请再说明一下？"])

    def test_cancel_after_restart_and_revoke_context(self):
        self.start()
        self.steer()
        self.at(3)
        self.send("context", documents=[])
        self.ended()
        self.assertEqual(self.rows("invalidated")[0]["chatSerials"], [self.w.chat_id])
        self.assertEqual(len(self.rows("chatCancelled")), 1)
        self.assertFalse(self.w._retry or self.w.messages or self.rows("chatFailed") or self.rows("chatResult"))

    def test_sdk_timeout_releases_slot_even_without_receipt(self):
        self.start(search=False)
        self.client._rpc_timeout = .08
        slots = self.client._rpc_slots = threading.BoundedSemaphore(1)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.w.steer_thread.join(1)
        self.assertFalse(self.w.steer_thread.is_alive())
        self.assertEqual(self.rows("notice")[0]["requestId"], "s")
        self.assertTrue(slots.acquire(timeout=1))
        slots.release()
        self.assertFalse(self.client._router._response_waiters)
        self.confirm()
        self.finish(2, "原请求")
        self.ended()
        self.assertFalse(self.rows("steered"))
        self.assertEqual(len(self.starts), 2)

    def test_failure_while_waiting_has_bounded_receipt_and_no_silent_retry(self):
        self.start(search=False)
        self.w.STEER_TIMEOUT = .05
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.event(2, "error", willRetry=False, error=dict(message="error", codexErrorInfo="serverOverloaded"))
        self.ended()
        self.assertEqual(self.rows("notice")[0]["requestId"], "s")
        self.assertEqual(self.events[-1]["event"], "chatFailed")
        self.w.steer_thread.join(1)
        self.assertFalse(self.w.steer_thread.is_alive())
        self.confirm()
        self.assertFalse(self.rows("steered") or self.w._retry[2].supplements)

    def test_prior_privacy_survives_changed_target_and_new_message_boundaries(self):
        self.start()
        self.steer("内部代号 ORCHID，禁止外传")
        self.at(3)
        self.steer("查 ORCHID", "next")
        self.at(4)
        self.finish(4, plan("ORCHID", "招聘"))
        self.ended()
        self.assertEqual(self.rows("chatResult")[0]["text"], "可以公开查询的对象或主题是什么？")
        self.assertFalse(self.rpc("turn/steer"))
        self.assertTrue(all("outputSchema" in self.starts[str(t)] for t in (3, 4)))
        for restricted in ("材料\n兰花", "兰花" + "长" * 600, "兰花请保密"):
            state = Research(TASK, supplements=(restricted, "改查兰花"))
            _, scope = plan_inputs(state, [])
            self.assertFalse(checked_plan(plan("兰花"), scope)[0])
            # 未受保护的维度只能成为候选，仍需单独确认。
            self.assertEqual(checked_plan(plan("招聘"), scope), ("招聘", ""))
            self.assertEqual(checked_plan(plan("兰花", "招聘"), plan_inputs(
                Research(TASK, supplements=("改查兰花",)), [])[1]), ("兰花 招聘", ""))

    def test_late_writer_cannot_change_new_attempt_or_reuse_its_callbacks(self):
        started, entered, release = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        attempts = []

        def generate(**kw):
            attempts.append(kw)
            state = kw["research"]
            if len(attempts) == 1:
                state.searching = True
                started.set()
                kw["cancel"].wait(2)
                state.evidence, state.sources = "过期内容", (OLD,)
                raise RuntimeError("过期失败")
            entered.set()
            release.wait(2)
            return "新答复"

        self.agent.chat = generate
        self.send("chat", text=TASK, skill="原技能")
        self.assertTrue(started.wait(1))
        self.send("options", preference="下一轮才生效")
        self.steer()
        self.assertTrue(entered.wait(1))
        old, new = attempts
        self.assertTrue(old["cancel"].is_set())
        self.assertFalse(new["cancel"].is_set())
        self.assertEqual((new["preference"], new["skill"]), ("STYLE_ONLY", "原技能"))
        self.assertEqual(new["research"].supplements, (FIX,))
        self.assertFalse(new["research"].evidence or new["research"].sources)
        old["on_text"]("过期正文")
        old["on_progress"]("过期进度")
        old["on_progress"].activity(dict(itemId="w", kind="search", text="过期活动"))
        release.set()
        self.ended()
        self.assertNotIn("过期", str(self.events))
        self.assertEqual([m.text for m in self.w.messages], [TASK, FIX, "新答复"])

    def test_live_completion_race_never_enters_public_or_planning_lanes(self):
        self.w.active = True
        self.send("chat", text=TASK)
        self.assertNotIn("DOC_ONLY", self.at(1))
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.finish(1, "上次回答")
        self.wait(lambda: self.w._chat_run.finished)
        self.confirm()
        self.assertIn(FIX, self.at(2))
        self.assertNotIn("DOC_ONLY", self.at(2))
        self.assertFalse(any("outputSchema" in p for p in self.starts.values()))
        self.agent._capability.assert_not_called()
        self.finish(2, "现场答复")
        self.ended()

    def test_accepted_native_input_survives_failure_and_retry_once(self):
        self.start(search=False)
        self.steer()
        self.wait(lambda: self.rpc("turn/steer"))
        self.confirm()
        self.wait(lambda: self.rows("steered"))
        self.event(2, "error", willRetry=False, error=dict(message="failed", codexErrorInfo="serverOverloaded"))
        self.ended()
        self.send("chat", retry=self.rows("chatFailed")[0]["serial"])
        self.assertEqual(self.at(3).count(FIX), 1)
        self.finish(3, plan("联发科", "招聘"))
        self.approve("联发科 招聘")
        self.assertEqual(self.at(4), "联发科 招聘")
        self.web(4, NEW)
        self.assertEqual(self.at(5).count(FIX), 1)
        self.finish(5, "答复 " + NEW)
        self.ended()
        self.assertEqual([m.text for m in self.w.messages], [TASK, FIX, "答复 " + NEW])
