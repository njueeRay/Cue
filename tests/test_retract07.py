"""F04 只用内存中的旧协议替身，核对取消、失效和迟到终态。"""
import unittest

from engine.turn_policy import is_correction
from tests import test_workspace05 as replay


class Retraction(unittest.TestCase):
    def session(self):
        self.s = replay.WorkspaceTests()
        self.addCleanup(self.s.doCleanups)
        self.s.setUp()
        self.s.send("start", source="text")
        return self.s

    def pending(self, question):
        s = self.session()
        s.turn(question)
        entered, self.release = s.blocked("cue")
        s.send("ask", action="latest")
        self.assertTrue(entered.wait(1))
        self.worker = s.w.timer
        self.serial = s.all("pending")[-1]["serial"]

    def finish(self, *, revoked=False):
        s = self.s
        self.assertEqual(s.w.cancel.is_set(), revoked)
        self.release.set()
        self.worker.join(1)
        self.assertFalse(self.worker.is_alive())
        self.assertEqual([e["serial"] for e in s.all("cancelled")], [self.serial] if revoked else [])
        self.assertEqual([e["cueSerials"] for e in s.all("invalidated")], [[self.serial]] if revoked else [])
        for event in ("preview", "result"):
            self.assertEqual([e["serial"] for e in s.all(event)], [] if revoked else [self.serial])

    def test_unrelated_speech_keeps_pending_and_completed_answers(self):
        cases = (
            ("食堂几点开门", "我说错了，食堂是十一点开门"),
            ("食堂几点开门", "撤回上一个问题。"),
            ("食堂几点开门", "我不保证每次都有座位"),
            ("食堂几点开门", "这只是一个计划"),
            ("我们只负责前端开发。", "刚才说错了，撤回上一个问题。"),
            ("撤回上次的请假申请需要经理审批",),
            ("我说错了，食堂是十一点开门",),
            ("午餐十二点只是一个计划",),
            ("撤回上一句吗？",),
            ("如果撤回上一句，怎么处理？",),
        )
        for turns in cases:
            for pending in (True, False):
                with self.subTest(turns=turns, pending=pending):
                    self.pending("编译选项确定了？")
                    if not pending:
                        self.finish()
                    for statement in turns:
                        self.s.turn(statement)
                    if pending:
                        self.finish()
                    self.assertFalse(self.s.all("invalidated") or self.s.all("cleared"))
                    self.assertEqual(self.s.w.last_cue["headline"], "现场建议 编译选项确定了？")

    def test_ordinary_statements_need_no_intervening_question(self):
        self.pending("如何确认编译成功？")
        for statement in ("我不保证每次都有座位", "这只是一个计划", "我们只负责前端开发"):
            self.assertFalse(is_correction(statement), statement)
            self.s.turn(statement)
        self.s.turn("这不是承诺。")
        self.finish()

    def test_unrelated_qualification_does_not_revoke_finished_answer_or_private_chat(self):
        s = self.session()
        s.turn("图优化有什么限制？")
        s.ask()
        answer = s.w.last_cue
        s.chat("我不保证每次都有座位")
        for statement in ("周五只是目标。", "Friday is a target, not a commitment.", "我们不能承诺。"):
            s.turn(statement)
            self.assertIs(s.w.last_cue, answer)
        self.assertFalse(s.all("invalidated"))
        self.assertEqual(len(s.w.messages), 3)

    def test_new_question_breaks_inferred_reference_even_with_repeated_subject(self):
        self.pending("Is Friday confirmed?")
        self.s.turn("When does the cafeteria open?")
        self.s.turn("Friday is a target, not a commitment.")
        self.finish()

    def test_common_article_does_not_identify_a_subject(self):
        self.pending("How does the compiler work?")
        self.s.turn("The deadline is a target, not a commitment.")
        self.finish()

    def test_uncertain_or_private_interruption_is_not_a_target(self):
        self.pending("编译选项确定了？")
        self.s.chat("撤回上一句。")
        self.s.turn("我来问个别的问题。", speaker="me")
        self.s.turn("撤回上一句。")
        self.finish()

    def test_adjacent_withdrawal_matches_captured_range_not_just_last_id(self):
        s = self.session()
        s.w.append("other", "怎么做？", "system", span=(3, 4))
        s.w.append("other", "想问编译优化，", "system", span=(1, 2))
        s.ask("cue", startId=1, id=1)
        first = s.all("result")[-1]["serial"]
        s.ask("cue", startId=2, id=1, sourceIds=[2, 1])
        serial = s.all("result")[-1]["serial"]
        s.ask("translate", id=1, sourceSerial=serial)
        derived = s.all("result")[-1]["serial"]
        s.w.append("other", "撤回上一个问题。", "system", span=(4.2, 5))
        self.assertEqual(s.all("invalidated")[-1]["cueSerials"], [serial, derived])
        self.assertEqual([m.attempt.serial for m in s.w.messages], [first])

    def test_adjacent_explicit_retraction_stops_late_output(self):
        self.pending("编译器怎么优化？")
        self.s.turn("刚才说错了，撤回上一个问题。")
        self.finish(revoked=True)

    def test_adjacent_downgrade_of_named_subject_cannot_stop_answer(self):
        self.pending("Is Friday confirmed?")
        self.s.turn("Friday is a target, not a commitment.")
        self.finish()

    def test_direct_reply_to_confirmation_needs_explicit_withdrawal(self):
        s = self.session()
        s.turn("交付日确定了？")
        s.ask()
        s.turn("周五只是目标。")
        self.assertFalse(s.all("invalidated"))
        self.assertEqual(len(s.w.messages), 1)

    def test_explicit_stop_by_operation_still_works_after_topic_change(self):
        self.pending("编译器怎么优化？")
        s = self.s
        operation = s.all("pending")[-1]["operationId"]
        s.turn("食堂几点开门")
        s.send("cancel", operationId=operation, serial=self.serial)
        self.release.set()
        self.worker.join(1)
        self.assertEqual([e["operationId"] for e in s.all("cancelled")], [operation])
        self.assertFalse(s.all("result") or s.all("invalidated"))

    def test_other_speaker_cannot_retract_adjacent_question(self):
        self.pending("编译器怎么优化？")
        self.s.turn("撤回上一句。", speaker="me")
        self.finish()

    def test_capture_boundary_breaks_adjacency(self):
        self.pending("编译器怎么优化？")
        self.s.send("pause")
        self.s.send("resume")
        self.s.turn("撤回上一句。")
        self.finish()

    def test_overlapping_audio_does_not_identify_an_earlier_question(self):
        s = self.session()
        s.w.append("other", "编译器怎么优化？", "system", span=(1, 3))
        s.ask()
        s.w.append("other", "撤回上一句。", "system", span=(2, 4))
        self.assertTrue(s.w.last_cue)
        self.assertFalse(s.all("invalidated"))
