"""从公开线程实际收到的请求复核用户纠正、附件回执和历史投影。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from engine.history import History
from tests import test_steer061 as sdk
from tests.test_workspace05 import Speech


class Scope(unittest.TestCase):
    def setUp(self):
        self.s = s = sdk.Steering()
        self.addCleanup(s.doCleanups)
        s.setUp()

    def test_wrong_search_after_correction_stays_private(self):
        s = self.s
        s.start()
        s.steer()
        self.assertIn(sdk.FIX, s.at(3))
        self.decline_plan(3, "甲公司", "招聘")

    def decline_plan(self, number, *terms):
        s = self.s
        s.at(number)
        before = s.public_count()
        s.finish(number, sdk.plan(*terms))
        proposal = s.proposal(" ".join(terms))
        self.assertEqual(len(s.starts), number)
        self.assertEqual(s.public_count(), before)
        s.decide(proposal, False)
        prompt = s.at(number + 1)
        self.assertIn("STYLE_ONLY", prompt)
        self.assertNotIn("outputSchema", s.starts[str(number + 1)])
        s.finish(number + 1, "仅结合已有资料")
        s.ended()
        self.assertEqual(s.rows("chatResult")[-1]["text"], "仅结合已有资料")
        self.assertEqual(s.public_count(), before)

    def test_during_planning_negated_target_is_not_sent_without_permission(self):
        s = self.s
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.steer("不是甲公司，是联发科")
        self.decline_plan(2, "甲公司", "招聘")

    def test_corrected_target_allowed_before_first_plan_finishes(self):
        s = self.s
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.steer("不是甲公司，是联发科")
        s.at(2)
        s.finish(2, sdk.plan("联发科", "官网", "招聘"))
        s.approve("联发科 官网 招聘")
        self.assertEqual(s.at(3), "联发科 官网 招聘")

    def test_same_company_same_task_accepts_more_specific_question(self):
        s = self.s
        s.start()
        s.steer("还是甲公司，补查实习岗位")
        s.at(3)
        s.finish(3, sdk.plan("甲公司", "实习岗位"))
        s.approve("甲公司 实习岗位")
        self.assertEqual(s.at(4), "甲公司 实习岗位")

    def test_dimension_alone_must_not_reauthorize_a_replaced_target(self):
        s = self.s
        s.start()
        s.steer("我指的是联发科的招聘")
        self.decline_plan(3, "甲公司", "招聘")

    def test_dimension_without_protected_target_still_needs_permission(self):
        s = self.s
        s.send("chat", text=sdk.TASK)
        s.at(1)
        s.steer("兰花请保密")
        s.at(2)
        s.steer("改查兰花", "next")
        self.decline_plan(3, "招聘")

    def test_correction_after_complete_cannot_reactivate_old_target(self):
        s = self.s
        s.start()
        s.web(2, sdk.OLD)
        s.at(3)
        s.finish(3, "已完成 " + sdk.OLD)
        s.ended()
        s.send("chat", text=sdk.FIX)
        self.decline_plan(4, "甲公司", "官网")

    def test_local_only_during_planning_declines_public_thread(self):
        self.s.send("chat", text="不要搜索甲公司，只用本地资料讨论")
        self.decline_plan(1, "甲公司")

    def test_mixed_targets_do_not_restore_withdrawn_search(self):
        s = self.s
        s.start()
        s.steer()
        self.assertIn(sdk.FIX, s.at(3))
        self.decline_plan(3, "联发科", "甲公司", "官网")

    def test_late_receipt_and_revision_guard_actual_dispatch(self):
        s = self.s
        for args in (dict(expectedLive=True),dict(expectedRevision=s.w.rev+1),
                     dict(expectedLive=0),dict(expectedRevision=True)):
            s.send("chat", text="仅在会上发", requestId="r", **args)
            self.assertEqual("r", s.rows("notice")[-1]["requestId"])
            self.assertFalse(s.w.chat_busy or s.starts)
        s.send("chat", text="准备好了", expectedLive=False, expectedRevision=s.w.rev)
        self.assertIn("准备好了",s.at(1))

    def test_no_online_permission_cannot_be_restored_by_planner(self):
        s = self.s
        s.start()
        s.steer("不要联网")
        self.assertIn("不要联网", s.at(3))
        self.decline_plan(3, "甲公司", "招聘")

    def test_corrected_terms_replace_raw_asr_in_actual_model_input(self):
        s = self.s
        s.w.recognizer = Speech
        s.agent.prime = Mock()
        s.send("start", source="system")
        raw = "连发科的 NTU 和 isof，刚才讲的项目经理。"
        revised = "联发科的 NPU 和 AI SoC，刚才讲的项目经历。"
        s.w.asr.heard("system", raw, (1, 2))
        s.send("correct", id=1, text=revised)
        self.assertEqual(s.rows("corrected")[-1]["turn"]["original"], raw)
        s.send("ask", action="cue", id=1, startId=1, sourceIds=[1], sourceRevisions=[0])
        self.assertFalse(s.starts)
        s.send("ask", action="cue", id=1, startId=1, sourceIds=[1], sourceRevisions=[1])
        s.wait(lambda: "1" in s.starts)
        request = s.starts["1"]["input"][0]["text"]
        self.assertIn(revised, request)
        for typo in ("连发科", "NTU", "isof", "项目经理"):
            self.assertNotIn(typo, request)
        s.finish(1, "修订后的回答")
        s.wait(lambda: bool(s.rows("result")))
        self.assertEqual(len(s.starts), 1)

    def test_history_keeps_only_source_and_confirmation(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h = History(root)
        t = dict(id=1,text="接下来",speaker="room",channel="mic",speakerConfirmed=False,
                 suspectedEcho=True)
        saved = h.save("meeting", [dict(t, original="旧识别", audio="PCM", start=10)], [])
        self.assertEqual(h.read(saved)["turns"], [t])
        h.delete(saved)
        self.assertEqual(h.list_sessions(), [])
