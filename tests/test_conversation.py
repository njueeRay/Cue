"""桌面生产协调器的端到端状态检查。所有模型和设备均可离线替换。"""
import time
import threading
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from engine.conversation import Conversation
from engine.history import History


def doc(label="项目甲", kind="project"):
    return dict(name=label+".md", id=label, kind=kind, text=label+"首批交付包括订单查询。")


def result(headline="可读回答"):
    return dict(provider="local", headline=headline, source="", warning="", points=[])


class ConversationTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.events, self.chat_calls = [], []
        self.c = Conversation(self.events.append, delay=0, warm=False, history=History(tmp.name),
                              respond=self.respond)
        self.addCleanup(self.c.reset)
        self.c.authenticated = True
        self.c.model_list = [dict(id="demo", name="demo", efforts=["low"], default=True)]

    def respond(self, **kw):
        self.chat_calls.append(kw)
        kw["on_preview"]("回")
        return dict(text="回复 " + kw["text"], goal="", provider="local", warning="")

    def do(self, cmd, **data):
        data.setdefault("sid", self.c.sid)
        self.c.handle(dict(data, cmd=cmd))

    def turn(self, text, speaker="other"):
        self.do("turn", speaker=speaker, text=text)

    def chat(self, text):
        self.do("chat", text=text)
        self.c.chat_thread.join(2)
        self.assertFalse(self.c.chat_busy)
        return self.chat_calls[-1]

    def ask(self, **data):
        self.do("ask", **data)
        self.c.timer.join(2)
        self.assertFalse(self.c.cue_busy)
        self.assertIsNotNone(self.c.last_cue)
        return self.c.last_cue

    def all(self, event):
        return [m for m in self.events if m["event"] == event]

    def test_demo_does_not_take_over_conversation_or_enable_online(self):
        from tests.test_dropout import Speech
        self.c.recognizer = Speech
        self.do("context", goal="我的事情")
        self.do("start", demo=True)
        self.assertFalse(self.c.active)
        self.do("reset")
        self.do("start", demo=True, keep=True, online=True)
        self.assertTrue(self.c.demo and self.c.auto and self.c.active)
        self.do("options", online=True, auto_codex=True, keep=True)
        self.do("chat", text="真人对话")
        self.turn("试探性补录")
        self.assertFalse(self.c.keep or self.c.online or self.c.auto_codex or self.c.chat_busy or self.c.turns)
        self.do("stop")
        self.do("start", source="both")
        self.assertFalse(self.c.active)
        self.do("reset")
        self.assertFalse(self.c.demo or self.c.messages or self.c.context.documents)
        self.do("start", source="text")
        self.assertTrue(self.c.active)

    def test_three_stages_one_context(self):
        self.do("context", documents=[doc(), doc("查阅", "private")], goal="核对交付")
        first = self.chat("首批交付包括什么？")
        self.assertEqual([d["name"] for d in first["documents"]], ["项目甲.md"])
        cid = self.c.conversation_id
        self.do("start", source="text")
        self.turn("首批交付包括什么？")
        self.assertEqual(self.ask()["document"], "项目甲.md")
        live = self.chat("把这句说短一点")
        self.assertTrue(live["live"])
        self.assertIn("现场备选", live["messages"][-1]["text"])
        self.assertEqual(len(live["turns"]), 1)
        self.do("stop")
        self.assertFalse(self.chat("复盘")["live"])
        follow = self.chat("把上一条私聊回答再缩短一点")
        self.assertEqual(follow["messages"][-1]["text"], "回复 复盘")
        self.assertIn("现场备选", self.chat("把现场提示改写一下")["messages"][-1]["text"])
        self.do("start", source="text")
        self.assertEqual(self.c.conversation_id, cid)
        self.assertEqual(self.c.goal, "核对交付")
        self.assertFalse(self.c.last_cue)
        self.assertEqual(self.c.count, 1)
        self.do("stop")
        self.do("reset")
        self.assertNotEqual(self.c.conversation_id, cid)
        self.assertFalse(self.c.context.documents or self.c.turns or self.c.messages or self.c.goal)
        self.assertFalse(self.c.online or self.c.keep or self.c.auto)

    def test_interview_references_personal_only_and_switches_topic(self):
        job = dict(doc("岗位","job"), text="主导订单查询并提升吞吐50%。")
        personal = dict(doc("经历","personal"), text="我排查了订单查询慢的原因，补了联合索引。")
        self.do("context", goal="面试，讲清个人贡献", documents=[job, personal, doc()])
        self.do("start", source="text")
        self.turn("介绍一下你在订单查询项目里负责的工作？")
        self.assertEqual(self.ask()["document"], "经历.md")
        self.turn("吞吐提升了多少？")
        self.do("unpin")
        reply = self.ask()
        self.assertNotIn("50", str(reply))
        self.assertIn("核对", reply["headline"])
        self.turn("首批交付包括哪些功能？")
        self.do("unpin")
        self.assertEqual(self.ask()["document"], "项目甲.md")
        self.assertEqual(self.c.mode, "meeting")

    def test_date_retraction_and_shortening(self):
        self.do("start", source="text")
        self.turn("甲项目确定周一上线。", "me")
        self.turn("甲项目什么时候上线？")
        self.assertIn("周一", self.ask()["headline"])
        self.turn("乙项目最终确定周四上线。", "me")
        self.turn("甲项目可能改到周三吗？", "me")
        self.assertIn("周一", self.c.last_cue["headline"])
        self.turn("甲项目最终确定周二上线。", "me")
        self.assertIsNone(self.c.last_cue)
        self.assertIn("更正", self.all("cleared")[-1]["reason"])
        self.assertIn("周二", self.ask(action="shorten")["headline"])
        self.assertNotIn("周一", self.ask(action="shorten")["headline"])

    def test_revision_while_worker_blocked(self):
        ready, release = threading.Event(), threading.Event()
        def stale(**kw):
            ready.set()
            release.wait(2)
            kw["on_preview"](result("周一"))
            return result("周一")
        self.c.generate = stale
        self.do("start", source="text")
        self.turn("甲项目什么时候上线？")
        self.do("ask")
        self.assertTrue(ready.wait(1))
        worker = self.c.timer
        self.turn("甲项目最终确定周二上线。", "me")
        release.set()
        worker.join(2)
        self.assertFalse(self.all("result") or self.all("preview"))
        self.assertTrue(self.all("cancelled"))

    def test_no_retroactive_auto_even_when_queued(self):
        self.do("start", source="text")
        self.turn("首批有哪些功能？")
        self.ask()
        self.turn("成本如何控制？")
        self.assertEqual(self.c.queued, 2)
        self.do("options", online=True, auto=True, auto_codex=True)
        self.do("unpin")
        self.assertEqual(self.c.focus_id, 2)
        self.assertEqual(len(self.all("pending")), 1)
        self.c.append("other", "验收的条件是什么？", "system",
                      span=(self.c.auto_since-3, self.c.auto_since-.01))
        self.assertEqual(len(self.all("pending")), 1)

    def test_online_cannot_reclassify_local_queue(self):
        self.c.generate = lambda **k: result()
        self.do("start", source="text", auto=True)
        self.turn("已经收到。")
        self.do("select", id=1)
        self.turn("你会如何协调各部门？")
        self.do("options", online=True, auto=True, auto_codex=True)
        self.do("unpin")
        self.c.timer.join(2)
        self.assertFalse(self.all("pending")[-1]["online"])
        self.turn("下一个目标是什么？")
        self.c.timer.join(2)
        self.assertTrue(self.all("pending")[-1]["online"])

    def test_no_cross_channel_and_no_manual_interruption(self):
        ready, release = threading.Event(), threading.Event()
        def slow(**kw):
            ready.set()
            release.wait(2)
            return result()
        self.c.generate = slow
        self.do("start", source="text", auto=True)
        self.turn("今天开会。")
        self.do("ask")
        self.assertTrue(ready.wait(1))
        self.turn("这个项目怎么验收？")
        self.chat("第二版不在合同里。")
        self.do("options", auto=False)
        self.assertTrue(self.c.cue_busy)
        release.set()
        self.c.timer.join(2)
        self.assertEqual(self.all("result")[-1]["focus"], 1)
        self.assertEqual(self.c.queued, 2)
        self.assertEqual(len(self.c.turns), 2)
        self.do("unpin")
        self.assertFalse(self.c.last_cue)

    def test_revoke_document_cancels_chat_and_history(self):
        self.do("context", documents=[doc()])
        self.chat("首批资料")
        ready, release = threading.Event(), threading.Event()
        def slow(**kw):
            ready.set()
            release.wait(2)
            kw["on_preview"]("撤销")
            return dict(text="撤销")
        self.c.respond = slow
        self.do("chat", text="请复述资料")
        self.assertTrue(ready.wait(1))
        self.do("context", documents=[doc(kind="private")])
        release.set()
        self.c.chat_thread.join(2)
        self.assertTrue(self.all("chatCancelled"))
        self.assertEqual(len(self.all("chatResult")), 1)
        self.assertEqual(len(self.all("chatPreview")), 1)
        self.c.respond = self.respond
        req = self.chat("首批资料")
        self.assertFalse(req["documents"] or req["messages"])

    def test_pause_resume_retention_and_old_sid(self):
        self.do("context", documents=[doc()], goal="准备")
        self.chat("私聊不进记录")
        self.do("start", source="text", keep=True)
        self.turn("甲项目确定周一上线。")
        self.ask()
        sid = self.c.sid
        self.do("pause")
        self.assertTrue(self.c.paused)
        self.assertFalse(self.c.history.list_sessions())
        self.do("resume")
        self.do("turn", sid=sid, text="过期消息")
        self.do("reset", sid=sid)
        self.turn("我负责验收。", "me")
        self.do("stop")
        saved = self.all("stopped")[-1]["saved"]
        record = self.c.history.read(saved)
        self.assertEqual([t["speaker"] for t in record["turns"]], ["other","me"])
        self.assertFalse(record["answers"])
        self.assertNotIn("资料", str(record))
        self.assertNotIn("私聊", str(record))
        self.do("start", source="text", keep=True)
        self.turn("下一场。")
        self.do("stop")
        self.assertEqual(len(self.c.history.list_sessions()), 2)
        self.assertEqual(self.all("stopped")[-1]["count"], 1)

    def test_pause_then_stop_save_retry(self):
        self.do("start", source="text", keep=True)
        self.turn("原话")
        self.do("pause")
        with patch.object(self.c.history, "save", side_effect=OSError):
            self.do("stop")
        self.assertTrue(self.c.save_failed)
        self.do("reset")
        self.do("start", source="text")
        self.assertFalse(self.c.active)
        self.assertEqual(self.c.count, 1)
        self.do("retrySave")
        self.assertTrue(self.all("saveResult")[-1]["saved"])
        self.assertFalse(self.c.save_failed)

    def test_authorization_and_snapshot_atomicity(self):
        self.do("context", goal="已选")
        self.do("context", goal="无效", documents=[doc(), doc()])
        self.do("context", goal="噪" * 501)
        self.assertEqual(self.c.goal, "已选")
        self.assertFalse(self.c.context.documents)
        self.do("options", online=True, model="missing", auto=True, auto_codex=True)
        self.assertFalse(self.c.online or self.c.auto_codex)
        self.do("options", online=True, model="demo", auto=False, auto_codex=True)
        self.assertTrue(self.c.online)
        self.assertFalse(self.c.auto_codex)
        self.assertEqual(self.c.effort, "low")
