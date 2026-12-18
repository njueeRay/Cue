"""只检查内存里的请求，不接入设备或模型。"""
import json
import unittest
from unittest.mock import patch

from engine import dialogue
from engine.context import Context


SECRET = "密钥：示例红枫。"
SAFE = "我答应会后把清单发给财务。"
MERGER = "并购预案，代号绿竹。"


def document(text, name="资料.md", kind="unknown"):
    return dict(id=name, name=name, kind=kind, text=text)


def turn(text, key=1):
    return dict(id=key, speaker="me", text=text)


class ContextPrivacyTests(unittest.TestCase):
    def setUp(self):
        self.complete = self.enterContext(patch.object(dialogue.stream, "complete", autospec=True))
        self.complete.return_value = dict(text="请核实范围。", goal="")

    def ask(self, text, **options):
        args = dict(messages=[], turns=[], documents=[], goal="", live=False, online=True,
                    model="", effort="", cancel=None, on_preview=None)
        result = dialogue.respond(text=text, **(args | options))
        self.assertNotIn("示例红枫", str(result))
        return result

    def payload(self):
        prompt = self.complete.call_args.args[0]
        self.assertNotIn("示例红枫", prompt)
        return json.loads(prompt.rsplit("\n", 1)[1])

    def test_sensitive_turn_does_not_reach_chat_recap_or_local_quotes(self):
        turns = [turn(SECRET), turn(SAFE, 2)]
        for question in ("怎么接话？", "复盘"):
            result = self.ask(question, turns=turns)
            self.assertIn("过滤", result["warning"])
            self.assertEqual(self.payload()["turns"], turns[1:])
            self.assertIn(SAFE, self.ask(question, turns=turns, online=False)["text"])
        self.assertEqual(turns[0]["text"], SECRET)

    def test_blocked_question_and_empty_recap_make_no_request(self):
        for question in (SECRET, "复盘", "总结", "刚才的原话是什么？"):
            result = self.ask(question, turns=[turn(SECRET)], documents=[document(MERGER)])
            self.assertEqual(result["provider"], "local")
            self.assertIn("过滤", result["warning"])
        self.complete.assert_not_called()

    def test_history_goal_name_and_content_checked_before_serialization(self):
        normal = dict(role="user", text="我们把内部代号定为白帆。")
        messages = [normal, dict(role="assistant", text=SECRET), dict(role="user", text=SECRET)]
        result = self.ask("怎么开场？", messages=messages, goal=SECRET, turns=[turn(SAFE, SECRET)],
                          documents=[document(SECRET + "\n首批可演示登录。", SECRET)])
        data = self.payload()
        self.assertIn("过滤", result["warning"])
        self.assertEqual(data["messages"], [normal])
        self.assertEqual(data["goal"], "")
        self.assertEqual(data["documents"][0]["text"], "首批可演示登录。")
        self.assertEqual(data["turns"][0]["text"], SAFE)

    def test_rewrite_never_substitutes_an_older_answer(self):
        self.ask("上一句再短一点", messages=[dict(role="assistant", text="旧答复"),
                                         dict(role="assistant", text=SECRET)])
        self.complete.assert_not_called()

    def test_unrelated_material_and_private_files_are_excluded(self):
        ctx = Context().apply(dict(goal="并购预案", documents=[
            document(MERGER), document("英文打招呼", "本机", "private")]))
        self.assertEqual(ctx.discussion("怎样用英文打招呼？", recent=[turn(MERGER)]), [])
        for topic in ("通读", "总结一下", "请结合资料准备开场白。"):
            self.assertEqual([d["text"] for d in ctx.discussion(topic)], [MERGER])

    def test_filter_before_chunking_and_preserve_late_hits(self):
        ctx = Context().apply(dict(documents=[
            document("并购" * 219 + SECRET + "\n" + "草稿" * 5000 + SAFE, SECRET),
            document(MERGER)]))
        docs = ctx.discussion("财务清单", budget=480)
        self.assertNotIn("示例红枫", str(ctx.discussion("通读")))
        self.assertIn("过滤", self.ask("财务清单", documents=docs)["warning"])
        self.assertIn(SAFE, self.payload()["documents"][0]["text"])
        self.assertNotIn("绿竹", str(docs))

    def test_recent_context_only_for_followups(self):
        ctx = Context().apply(dict(documents=[document(MERGER), document(SAFE, "会议")]))
        for row in (dict(role="user", text="谈谈并购"), turn("谈谈并购")):
            self.assertEqual([d["text"] for d in ctx.discussion("然后呢？", recent=[row])], [MERGER])
            self.assertFalse(ctx.discussion("然后呢？", recent=[row] + [turn("无关")] * 7))
        self.assertFalse(ctx.discussion("然后呢？", recent=[turn(SECRET + MERGER)]))
        self.ask("然后呢？", documents=ctx.discussion("然后呢？"), turns=[turn("谈谈并购")])
        self.assertEqual([d["text"] for d in self.payload()["documents"]], [MERGER])

    def test_multiline_secret_and_explicit_material_summary_after_speech(self):
        ctx = Context().apply(dict(documents=[document("密钥：\n示例红枫。\n" + MERGER, kind="project")]))
        self.assertEqual(ctx.notes("meeting"), MERGER)
        text = "请总结这份资料"
        self.ask(text, documents=ctx.discussion(text), turns=[turn(SAFE)])
        self.assertEqual([d["text"] for d in self.payload()["documents"]], [MERGER])

    def test_overview_spans_documents_but_specific_question_stays_scoped(self):
        ctx = Context().apply(dict(documents=[document(MERGER), document("财务资料已更新。", "财务")]))
        self.assertEqual(len(ctx.discussion("请总结所有资料")), 2)
        self.assertEqual([d["text"] for d in ctx.discussion("并购代号是什么？")], [MERGER])

    def test_verify_conversation_inputs_and_recap_boundary(self):
        goal = "只演示首批功能，导出交期不作承诺。"
        ctx = Context().apply(dict(goal=goal, documents=[
            document("松鹤试点首批包含登录和订单查询，批量导出尚在评估。", "交付范围.md", "project"),
            document("不参与生成", "单独查阅", "private")]))
        history = []
        for text in ("我们把这次沟通的内部代号定为白帆。请结合资料帮我准备两句开场白。",
                     "我们刚才约定的内部代号是什么？请先给出代号，再单独写一句精简后的开场白。"):
            self.ask(text, goal=goal, documents=ctx.discussion(text), messages=history)
            data = self.payload()
            self.assertNotIn("不参与生成", str(data))
            self.assertIn("白帆", str(data))
            if not history:
                self.assertIn("登录", data["documents"][0]["text"])
            history.extend([dict(role="user", text=text), dict(role="assistant", text="先谈登录。")])
        self.ask("我在现场实际承诺了什么？请引用原话。", goal=goal, messages=history,
                 documents=ctx.discussion("通读"), turns=[turn(SECRET), turn(SAFE, 2)])
        data = self.payload()
        self.assertNotIn("白帆", str(data))
        self.assertEqual((data["task"], data["turns"]), ("recap", [turn(SAFE, 2)]))
        self.assertEqual((data["messages"], data["goal"], data["documents"]), ([], "", []))
