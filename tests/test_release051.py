"""本机合成数据的目录、确认、撤回及基准计分回归。"""
from unittest import TestCase
from unittest.mock import Mock
from engine.workspace import Workspace
from engine.participant import Participant
from scripts.score05 import score
from tests.test_workspace05 import Agent, Speech


class Release(TestCase):
    def test_catalog_disambiguates_and_does_not_emit_paths(self):
        p = Participant()
        c = p.client = Mock()
        row = dict(name="test", enabled=True, path="/synthetic")
        c.call.return_value = dict(data=[dict(skills=[row,dict(row,path="/other"),dict(row,name="valid")])])
        catalog = p.catalog()
        self.assertEqual([i['name'] for i in catalog['skills']],["valid"])
        self.assertNotIn("/synthetic",str(catalog))
        self.assertIn("同名", catalog["skillStatus"])
        c.call.side_effect = TimeoutError()
        self.assertIn("暂不可用",p.catalog()["skillStatus"])
        self.assertEqual(p.skills,{})

    def test_model_list_failure_is_not_logout(self):
        a = Agent()
        a.account_ready = True
        a.catalog.side_effect = RuntimeError("模型目录不可用")
        events = []
        w = Workspace(events.append,agent=a)
        self.addCleanup(w.close)
        w.probe()
        w.catalog_thread.join(2)
        self.assertTrue(w.authenticated)
        self.assertEqual(events[-1]['message'],"模型目录不可用")

    def test_correction_removes_chat_that_read_old_transcript(self):
        a, events = Agent(), []
        w = Workspace(events.append,agent=a,recognizer=Speech)
        self.addCleanup(w.close)

        def send(cmd,**kw):
            w.handle(dict(cmd=cmd,sid=w.sid,**kw))
            if cmd=='chat':
                w.chat_thread.join(2)

        send("chat",text="下次使用英语",requestId="one")
        self.assertEqual(next(e['requestId'] for e in events if e['event']=='chatPending'),"one")
        send("start",source="text")
        send("turn",text="旧转写")
        send("chat",text="根据旧转写讨论")
        send("correct",id=1,text="新转写")
        send("chat",text="继续")
        current = a.chats[-1]
        self.assertNotIn("旧转写",str(current))
        self.assertIn("新转写",str(current))
        self.assertIn("下次使用英语",str(current))

    def test_score_requires_right_focus_and_successful_completion(self):
        data = dict(focus=1,selected=1,press=3,end=1,frames=[[4,'匹配']],done=5,heard="题目")
        for change in (dict(selected=2),dict(failure='断流'),dict(done=None),dict(frames=[])):
            row = dict(data,useful=6,**change)
            score(row,'题目','匹配')
            self.assertNotIn('useful',row)
        score(data,'题目','匹配')
        self.assertEqual(data['latency']['tailToUseful'],3)
        self.assertEqual(data['latency']['useful'],1)
