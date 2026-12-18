"""不读账号、不启动 CLI。校验会话边界与真实 SDK 适配器的调度。"""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from engine.participant import Participant, _Lane, _Output, _deny, _page_evidence
from engine.turn_context import TurnProgress
from engine import research


class Boundary(unittest.TestCase):
    def test_attached_context_informs_planner_without_extending_authorized_terms(self):
        state = research.Research('请核实我和同事的具体分工。')
        before, scope = research.plan_inputs(state, [])
        marked, restricted = research.plan_inputs(state, [], has_context=True)
        self.assertNotEqual(before, marked)
        self.assertEqual(scope, restricted)
        self.assertEqual(research.checked_plan(
            '{"action":"search","authorized":true,"terms":["本场原话"]}', restricted)[0], '')

    def test_no_implicit_public_search(self):
        for text in ("不要对外搜索「海棠」", "只根据我的简历搜索相关经验", "把上次的答案更新到最新版本"):
            prompt, allowed = research.plan_inputs(research.Research(text), [])
            self.assertIn(text, prompt)
            self.assertEqual(research.checked_plan('{"action":"discuss","terms":[],"authorized":false}', allowed), ("",""))

    def test_only_scope_to_public_thread(self):
        state = research.Research("查询这个，内部代号 SAMPLE_ONLY，电话 +1 202-555-0143")
        prompt, allowed = research.plan_inputs(state, [
            dict(role='user',text='我们聊聊联发科'),dict(role='assistant',text='未经确认')])
        self.assertNotIn('未经确认',prompt)
        for term in ('未经确认','SAMPLE_ONLY','+1 202-555-0143','另一家公司','https://example.org/job?token=private'):
            raw = '{"action":"search","authorized":true,"terms":["'+term+'"]}'
            self.assertEqual(research.checked_plan(raw, allowed)[0], '')
        self.assertEqual(research.checked_plan('{"action":"search","authorized":true,"terms":["联发科"]}',allowed),("联发科",""))

    def test_page_selection_not_last_by_default(self):
        doc = dict(name='a.pdf',kind='unknown',text='【第 1 页】\nfirst\n【第 2 页】\nlast')
        ppt = dict(name='b.pptx',kind='prep',text='【幻灯片 1】\nintro\n【幻灯片 2】\nnotes')
        private = dict(doc,kind='private',text='【第 2 页】\nsecret')
        self.assertEqual(_page_evidence("概述", [doc]), "")
        self.assertEqual(_page_evidence("最后一页", [private]), "")
        self.assertIn("last",_page_evidence("末页", [doc]))
        excerpt=_page_evidence("第 2 页", [doc,ppt,private])
        self.assertIn("notes",excerpt)
        self.assertIn("last",excerpt)
        self.assertNotIn("intro",excerpt)
        self.assertNotIn("secret",excerpt)
        self.assertNotIn("first",excerpt)

    def test_retries_and_commentary(self):
        out, progress = [], []
        s = _Output(out.append, progress.append)
        s.feed("item/started",dict(item=dict(type="agentMessage",id="draft",phase="commentary")))
        s.feed("item/agentMessage/delta",dict(itemId="draft",delta="do not show"))
        self.assertFalse(out)
        s.feed("item/started",dict(item=dict(type="agentMessage",id="a",phase="final_answer")))
        s.feed("item/agentMessage/delta",dict(itemId="a",delta="old"))
        s.feed("error",dict(willRetry=True))
        s.feed("item/started",dict(item=dict(type="agentMessage",id="b",phase="final_answer")))
        s.feed("item/agentMessage/delta",dict(itemId="a",delta="late"))
        s.feed("item/completed",dict(item=dict(type="agentMessage",id="a",phase="final_answer",text="late")))
        s.feed("item/agentMessage/delta",dict(itemId="b",delta="ok"))
        s.feed("item/completed",dict(item=dict(type="agentMessage",id="b",phase="final_answer",text="ok")))
        self.assertEqual(out, ["old", "", "ok"])
        self.assertTrue(s.feed("turn/completed",dict(turn=dict(status="completed"))))

    def test_web_completion_distinct_from_progress(self):
        s = _Output(Mock(),Mock())
        item = dict(type="webSearch",action=dict(url="https://example.org"))
        s.feed("item/started",dict(item=item))
        self.assertFalse(s.searched)
        s.feed("item/completed",dict(item=item))
        self.assertTrue(s.searched)
        self.assertEqual(s.sources,["https://example.org"])

    def test_approvals_declined(self):
        self.assertEqual(_deny("item/commandExecution/requestApproval",{})["decision"],"decline")
        self.assertEqual(_deny("item/fileChange/requestApproval",{})["decision"],"decline")
        self.assertEqual(_deny("item/permissions/requestApproval",{})["permissions"],{})
        self.assertFalse(_deny("item/tool/call",{})["success"])


class Lease(unittest.TestCase):
    def setUp(self):
        self.a = Participant()
        self.client = self.a.client = Mock()
        self.a._open = Mock(side_effect=self.open)
        self.a._quiet = lambda f,*args: f(*args)
        self.a._run = Mock(return_value="答")
        self.a._plan_search = Mock(return_value=('', ''))
        self.p = dict(messages=[], documents=[], turns=[], model="m", effort="low",
                      cancel=threading.Event(), on_text=Mock(), on_progress=Mock())

    def open(self,c,v,m,e,public=False,live=False):
        return _Lane(c,str(self.a._open.call_count),m,e,v,public)

    def test_late_steer(self):
        active = threading.Event()
        lane = _Lane(self.client,"t","m","low",0)
        self.a.active['chat'] = (lane, "current", active)
        self.assertFalse(self.a.steer("补充", self.p["cancel"]))
        self.client.turn_steer.assert_not_called()
        self.assertTrue(self.a.steer("补充",active))
        self.client.turn_steer.assert_called_once_with("t","current","补充")
        lane.public = True
        self.assertFalse(self.a.steer("文件",active))

    def test_overlap_cancel(self):
        a = self.a
        original = a._take("work",self.client,0,"m","low",[],[],[],self.p["cancel"])
        a._release("work",original,self.p["cancel"],[],[],[])
        first = a._take("work",self.client,0,"m","low",[],[],[],self.p["cancel"])
        self.assertIs(first,original)
        self.p["cancel"].set()
        b = threading.Event()
        second = a._take("work",self.client,0,"m","low",[],[],[],b)
        self.assertIsNot(first,second)
        a._release("work",second,b,[],[],[])
        a._release("work",first,self.p["cancel"],[],[],[])
        self.assertIs(a.work,second)
        self.client.call.assert_called_once_with("thread/unsubscribe",{"threadId":first.thread})

    def test_cancel_while_starting(self):
        lane = _Lane(self.client,"old","m","low",0)
        newer = (_Lane(self.client,"new","m","low",0),"new-id",threading.Event())
        def start(*_):
            self.p["cancel"].set()
            self.a.active['chat']=newer
            return SimpleNamespace(turn=SimpleNamespace(id="old-id"))
        self.client.turn_start.side_effect=start
        with self.assertRaisesRegex(RuntimeError,"已停止"):
            Participant._run(self.a,lane,'chat','A',None,self.p['cancel'],Mock(),Mock())
        self.assertIs(self.a.active['chat'],newer)
        self.client.turn_interrupt.assert_called_once_with("old","old-id")

    def test_document_with_public_research(self):
        self.p['documents']=[dict(id="doc",kind="project",name="内部.md",text="PRIVATE")]
        self.a._plan_search.return_value = ("公司招聘", "")
        self.a._capability = Mock(return_value=True)
        confirm = Mock(return_value=True)
        self.p["on_progress"] = TurnProgress(Mock(), Mock(), confirm_search=confirm)
        self.a.chat(text="找到公司招聘再对照我的经历",skill="",**self.p)
        confirm.assert_called_once_with("公司招聘")
        public, private = self.a._run.call_args_list
        self.assertTrue(public.args[0].public)
        self.assertEqual(public.args[2],"公司招聘")
        self.assertFalse(private.args[0].public)
        self.assertIn("PRIVATE",private.args[2])

    def test_public_research_requires_explicit_true(self):
        self.a._plan_search.return_value = ("公司招聘", "")
        self.a._capability = Mock(return_value=True)
        for progress in (Mock(), TurnProgress(Mock(), Mock()),
                         TurnProgress(Mock(), Mock(), lambda _: False),
                         TurnProgress(Mock(), Mock(), lambda _: 1)):
            with self.subTest(progress=progress):
                self.p["on_progress"] = progress
                self.a._run.reset_mock()
                self.a.chat(text="查公司招聘", skill="", **self.p)
                private, = self.a._run.call_args_list
                self.assertFalse(private.args[0].public)
                self.assertIn("查公司招聘", private.args[2])
                self.assertFalse(any(c.kwargs.get("public") for c in self.a._open.call_args_list))

    def test_thread_reuse_and_drop(self):
        self.a.chat(text="问",skill="",**self.p)
        lane=self.a.work
        self.p['messages']=[dict(role="user",text="问"),dict(role="assistant",text="答")]
        self.a.chat(text="追问",skill="",**self.p)
        self.assertIs(self.a.work,lane)
        self.assertNotIn("讨论记录",self.a._run.call_args.args[2])
        self.p['messages']=[]
        self.a.chat(text="换题",skill="",**self.p)
        self.assertIsNot(self.a.work,lane)

    def test_live_choice_only_when_unspecified(self):
        self.assertEqual(self.a.live_options("",""),("",""))
        self.a.items=[dict(id="gpt-6-luna",efforts=["high","low"])]
        self.assertEqual(self.a.live_options("",""),("",""))
        self.a.items.append(dict(id="dynamic", default=True,efforts=["low","medium"]))
        self.assertEqual(self.a.live_options("",""),("dynamic","low"))
        self.assertEqual(self.a.live_options("explicit",""),("explicit",""))
        self.assertEqual(self.a.live_options("gpt-6-luna","high"),("gpt-6-luna","high"))

    def test_live_facts_retracted(self):
        p = dict(self.p,action="cue",focus={"text":"谁负责"},previous="")
        p['documents']=[dict(id="a",kind="prep",name="不发送",text="PREP"),
                        dict(id="b",kind="project",name="参考",text="团队")]
        self.a.prime('m','low')
        lane=self.a.live
        self.a.cue(**p)
        self.assertIs(lane,self.a.live)
        self.assertNotIn("PREP",self.a._run.call_args.args[2])
        self.assertIn("团队",self.a._run.call_args.args[2])
        self.a.cue(**p)
        self.assertIs(lane,self.a.live)
        self.assertNotIn("团队",self.a._run.call_args.args[2])
        p['documents']=[]
        self.a.cue(**p)
        self.assertIsNot(lane,self.a.live)
        self.a.invalidate()
        self.assertIsNone(self.a.live)
