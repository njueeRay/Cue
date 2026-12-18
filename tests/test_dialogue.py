"""仅用合成快照和内存中的 Codex 协议事件，不调用登录、模型或设备。"""
import json
import threading
import unittest
from unittest.mock import patch

from engine import dialogue, stream
from tests.test_stream_messages import _delta, _DONE, _item, _replay


def turn(text, speaker="me", key=1):
    return dict(id=key, speaker=speaker, text=text)


def doc(text, kind="project"):
    return dict(name=kind + ".md", kind=kind, text=text)


class DialogueTests(unittest.TestCase):
    def setUp(self):
        self.complete = self.enterContext(patch.object(stream, "complete", autospec=True))
        self.cancel = threading.Event()
        self.seen = []

    def ask(self, text, **options):
        args = dict(messages=[], turns=[], documents=[], goal="", live=False, online=True,
                    model="chosen", effort="high", cancel=self.cancel, on_preview=self.seen.append)
        return dialogue.respond(text=text, **(args | options))

    def answer(self, text, goal="", *, ascii=False):
        def reply(prompt, *, on_delta, **kw):
            result = dict(text=text, goal=goal)
            for ch in json.dumps(result, ensure_ascii=ascii):
                on_delta(ch)
            return result
        self.complete.side_effect = reply

    def payload(self):
        prompt = self.complete.call_args.args[0]
        self.assertLessEqual(len(prompt), 24000)
        return json.loads(prompt.rsplit("\n", 1)[1])

    def test_three_rounds_include_history_and_selected_material_not_private_fields(self):
        history = []
        materials = [doc("登录可演示"), doc("岗位要求主导支付", "job"), doc("我负责压测", "personal"),
                     doc("来源待核对", "unknown"), doc("私下底线", "private")]
        for question, response in [("准备评审", "希望确认什么？"), ("范围", "导出还要评估吗？"),
                                   ("对", "可以先谈登录。")]:
            self.answer(response, "只谈登录")
            slot = object()
            out = self.ask(question, messages=history, documents=materials, prepared=slot)
            self.assertEqual(out, dict(text=response, goal="只谈登录", provider="codex", warning=""))
            payload = self.payload()
            self.assertEqual(payload["messages"], history)
            self.assertEqual(payload["documents"], materials[:-1])
            self.assertEqual(payload["text"], question)
            self.assertEqual(payload["stage"], "prepare")
            self.assertEqual(payload["goal"], "")
            opts = self.complete.call_args.kwargs
            self.assertEqual((opts["model"], opts["effort"]), ("chosen", "high"))
            self.assertIs(opts["prepared"], slot)
            self.assertIs(opts["cancel"], self.cancel)
            history += [dict(role="user", text=question), dict(role="assistant", text=response)]

    def test_rewrite_targets_last_assistant_even_in_live_chat(self):
        history = [dict(role="user", text="聊交付"), dict(role="assistant", text="先确认范围，再估期。")]
        speech = [turn("你有什么建议？", "other")]
        self.answer("先定范围。")
        out = self.ask("上一句再短一点", messages=history, turns=speech, goal="避免承诺", live=True)
        self.assertEqual(out["text"], "先定范围。")
        data = self.payload()
        self.assertEqual(data["task"], "rewrite")
        self.assertEqual(data["messages"], history)
        self.assertEqual(data["turns"], speech)
        self.assertEqual(data["goal"], "避免承诺")
        self.assertEqual(data["stage"], "live")

    def test_text_stream_never_exposes_json_or_goal_and_decodes_split_escapes(self):
        answer = '可以说“先评估”，\n再谈"验收"。'
        self.answer(answer, "待确认重点")
        self.assertEqual(self.ask("怎么说")["text"], answer)
        self.assertEqual(self.seen[0], "可以说“先评估”，")
        self.assertEqual(self.seen[-1], answer)
        self.assertTrue(all(answer.startswith(s) for s in self.seen))
        self.assertEqual(len(self.seen), len(set(self.seen)))
        self.seen.clear()
        self.answer("核对🔍，再确认。", ascii=True)
        self.assertEqual(self.ask("怎么说")["provider"], "codex")
        self.assertEqual(self.seen, ["核对🔍，", "核对🔍，再确认。"])

    def test_double_escaped_sentence_break_and_windows_path(self):
        self.answer(r"先核对。\n再答复。")
        self.assertEqual(self.ask("怎么说")["text"], "先核对。\n再答复。")
        self.assertEqual(self.seen[-1], "先核对。\n再答复。")
        self.assertEqual(dialogue._readable(r"C:\notes"), r"C:\notes")

    def test_goal_first_stays_hidden(self):
        self.assertEqual(dialogue._preview('{"goal":"隐藏内容，'), "")
        self.assertEqual(dialogue._preview('{"goal":"隐藏内容，","text":"先核实，再讨论'), "先核实，")

    def test_partial_phrase_in_same_delta_and_incomplete_escape(self):
        def reply(prompt, *, on_delta, **kw):
            on_delta('{"text":"先确认，接着')
            self.assertEqual(self.seen, ["先确认，"])
            on_delta('讨论。\\u')
            self.assertEqual(self.seen[-1], "先确认，接着讨论。")
            on_delta('597d","goal":""}')
            return dict(text="先确认，接着讨论。好", goal="")
        self.complete.side_effect = reply
        self.assertEqual(self.ask("讨论")["provider"], "codex")

    def test_recap_uses_only_speech_even_when_question_contains_a_number(self):
        turns = [turn("导出待定。", "room"), turn("我会确认范围。", key=2)]
        for q in ("我刚才承诺了什么", "帮我拟一封跟进邮件", "总结刚才的对话", "复盘，预算是88万吗"):
            with self.subTest(q=q):
                self.answer("我方会确认范围。", "假设重点")
                out = self.ask(q, messages=[dict(role="assistant", text="私聊建议")], turns=turns,
                               documents=[doc("项目内部材料")], goal="准备区重点")
                data = self.payload()
                self.assertEqual((data["task"], data["stage"]), ("recap", "after"))
                self.assertEqual(data["turns"], turns)
                self.assertEqual((data["documents"], data["messages"], data["goal"]), ([], [], ""))
                self.assertEqual((out["provider"], out["goal"]), ("codex", ""))

    def test_numbers_checked_before_preview_and_final(self):
        for fake in ("88万", "2%", "52", "52.8%", "百分之八", "周四", "５３％", "三天", "42", "5 %"):
            with self.subTest(fake=fake):
                self.seen.clear()
                self.answer(f"已经确定{fake}。")
                out = self.ask("复盘，预算88万对吗？", turns=[turn("结果是52%。", key=42)],
                               documents=[doc(fake)], messages=[dict(role="assistant", text=fake)])
                self.assertEqual(out["provider"], "local")
                self.assertIn("数字", out["warning"])
                self.assertEqual(self.seen, [])
                self.assertNotIn("已经确定", out["text"])
        for original in ("52%", "５２％", "52 %"):
            self.answer("结果是52%。")
            self.assertEqual(self.ask("复盘", turns=[turn(f"结果是{original}。")])["provider"], "codex")

    def test_synthetic_opening_and_followup_keep_codename_in_chat_only(self):
        goal = "只演示首批功能，导出交期不作承诺。"
        docs = [doc("松鹤试点首批包含登录和订单查询，批量导出尚在评估。")]
        question = "我们把这次沟通的内部代号定为白帆。请结合资料帮我准备两句开场白。"
        opening = "可以这样开场：\n-「今天先聚焦松鹤试点首批功能：登录和订单查询。」\n-「批量导出目前还在评估，今天先不承诺交期。」"
        self.answer(opening)
        out = self.ask(question, goal=goal, documents=docs)
        self.assertEqual((out["provider"], self.seen[-1]), ("codex", opening))
        self.assertIn("本次", self.complete.call_args.args[0])
        history = [dict(role="user", text=question), dict(role="assistant", text=opening)]
        self.answer("白帆。\n今天想跟您确认首批演示范围。")
        out = self.ask("我们刚才约定的内部代号是什么？请先给出代号，再单独写一句精简后的开场白。",
                       messages=history, goal=goal, documents=docs)
        self.assertIn("白帆", self.payload()["messages"][0]["text"])
        self.assertEqual(out["provider"], "codex")
        self.answer("你说过「我答应会后把清单发给财务。」")
        out = self.ask("我在现场实际承诺了什么？请引用原话。", messages=history, goal=goal,
                       documents=docs, turns=[turn("我答应会后把清单发给财务。")])
        self.assertNotIn("白帆", self.complete.call_args.args[0])
        self.assertEqual((out["provider"], self.seen[-1]), ("codex", out["text"]))

    def test_ordinary_words_and_numbered_paragraphs_are_not_metrics(self):
        for line in ("首批与第一批，第一步，其二，两个、统一、进一步、一起、三种、自我介绍",
                     "1. 统一时间\n2、一起看资料\n（3）自我介绍\n4) 提两个问题",
                     "其一、先确认。其二、进一步讨论三种选项。", "今天先聚焦范围。今天先不承诺交期。",
                     "今天想跟您聊聊第一批。"):
            with self.subTest(line=line):
                self.assertFalse(dialogue._numbers(line))
                self.answer(line)
                self.assertEqual(self.ask("帮我准备")["provider"], "codex")

    def test_opening_and_ordinals_do_not_authorize_dates_or_amounts(self):
        for line in ("今天交付", "今天先交付", "周一起上线", "今天先聚焦，今天交付", "周五", "下周五", "今天想跟您确认周五交付",
                     "三万元", "三折", "三天", "两个月", "第一个月", "百分之三", "3.5%", "12月15日", "1.5万元"):
            with self.subTest(line=line):
                self.assertTrue(dialogue._numbers(line))
                self.seen.clear()
                self.answer(line + "。")
                out = self.ask("今天先聚焦首批功能，进一步讨论三种方案。")
                self.assertEqual(out["provider"], "local")
                self.assertNotIn(line + "。", self.seen)

    def test_recap_continuation_and_fabricated_quote_are_isolated(self):
        history = [dict(role="user", text="复盘现场"), dict(role="assistant", text="仅私聊的猜测")]
        self.answer("对方说「已经签了，没问题。」")
        out = self.ask("那对方呢？", messages=history, turns=[turn("尚未签约。", "other")])
        self.assertEqual(self.payload()["messages"], [])
        self.assertEqual(out["provider"], "local")
        self.assertFalse(self.seen)

    def test_preparation_rejects_invented_metrics_and_suggested_dates(self):
        self.answer("我将性能提高了30%。")
        out = self.ask("准备面试", messages=[dict(role="assistant", text="假设提高了30%")])
        self.assertEqual(out["provider"], "local")
        self.assertEqual(self.seen, [])
        self.answer("先确认基线。", "承诺周三完成")
        out = self.ask("准备面试")
        self.assertEqual((out["provider"], out["goal"]), ("codex", ""))

    def test_no_speech_no_recap_or_network(self):
        out = self.ask("整理会议纪要", messages=[dict(role="user", text="不能写进纪要")],
                       turns=[turn("错误角色", "assistant")], documents=[doc("不能写进纪要")])
        self.complete.assert_not_called()
        self.assertEqual(out["provider"], "local")
        self.assertIn("还没有", out["text"])
        self.assertNotIn("不能写进纪要", str(out))

    def test_offline_extracts_quotes_keeps_attribution_and_does_not_infer_commitments(self):
        out = self.ask("复盘", turns=[turn("能周五上线吗？", "other"), turn("还不能定。", "room", 2)],
                       messages=[dict(role="assistant", text="假装已确认")], online=False)
        self.assertIn("对方「能周五上线吗？」", out["text"])
        self.assertIn("现场混合声「还不能定。」", out["text"])
        self.assertNotIn("假装已确认", str(out))
        self.assertTrue(out["warning"])
        self.complete.assert_not_called()

    def test_offline_shortening_and_job_role(self):
        history = [dict(role="assistant", text="先确认范围。可以再询问进度。")]
        out = self.ask("说短点", messages=history, online=False)
        self.assertEqual(out["text"], "先确认范围。")
        out = self.ask("帮我准备", online=False, documents=[doc("主导支付", "job")])
        self.assertNotIn("主导支付", str(out))
        self.assertIn("个人经历", out["text"])
        self.complete.assert_not_called()

    def test_timeout_validation_and_errors_do_not_leak_details(self):
        for exc, hint in [(RuntimeError("Codex 等待超时"), "超时"), (TimeoutError(), "超时"),
                          (RuntimeError("未登录 PRIVATE"), "登录"), (RuntimeError("PRIVATE"), "本地"),
                          (RuntimeError("所选模型不支持此推理强度"), "强度"), (ValueError("PRIVATE"), "格式")]:
            with self.subTest(exc=exc):
                self.complete.side_effect = exc
                out = self.ask("谈判")
                self.assertEqual(out["provider"], "local")
                self.assertIn(hint, out["warning"])
                self.assertNotIn("PRIVATE", str(out))

    def test_cancel_before_or_during_generation_suppresses_late_text_and_local_fallback(self):
        self.cancel.set()
        self.assertEqual(self.ask("你好")["text"], "")
        self.complete.assert_not_called()
        self.cancel.clear()
        self.answer("先谈范围，稍后核实。")
        def stop(line):
            self.seen.append(line)
            self.cancel.set()
        out = self.ask("你好", on_preview=stop)
        self.assertEqual(self.seen, ["先谈范围，"])
        self.assertEqual((out["text"], out["warning"]), ("", "已取消"))

    def test_context_limits_use_serialized_size_and_keep_latest_turns(self):
        turns = [turn('"\\\n' * 100 + str(i), key=i) for i in range(200)]
        self.answer("待确认。")
        out = self.ask("总结刚才的会议", turns=turns)
        selected = self.payload()["turns"]
        self.assertEqual(selected, turns[-len(selected):])
        self.assertLess(len(selected), len(turns))
        self.assertIn("覆盖", out["warning"])
        history = [dict(role="user", text="长消息" * 10000), dict(role="assistant", text="最后的回答。")]
        out = self.ask("精简一下", turns=turns, messages=history, documents=[doc("材料" * 30000)])
        self.assertEqual(self.payload()["messages"], history[-1:])
        self.assertIn("资料", out["warning"])


class PhaseTests(unittest.TestCase):
    def test_public_preference_does_not_override_explicit_choice(self):
        rows = [dict(id="large", default=True, efforts=["high", "low"]),
                dict(id="gpt-6-luna", efforts=["low", "medium"])]
        self.assertEqual(stream.preferred([]), ("", ""))
        self.assertEqual(stream.preferred(rows), ("large", "low"))
        self.assertEqual(stream.preferred([dict(id="auto", efforts=[])]), ("auto", ""))
        self.assertEqual(stream._choose(rows, "large", "high"), ("large", "high"))

    def test_late_commentary_never_reaches_dialogue_preview(self):
        for key in ("draft", None):
            with self.subTest(key=key):
                final = "answer" if key else None
                draft = '{"text":"合同已签。","goal":""}'
                answer = '{"text":"合同未签。","goal":""}'
                seen = []
                def events():
                    yield _item("started", key)
                    yield _delta(key, draft)
                    self.assertEqual(seen, [])
                    yield _item("completed", key, "commentary", draft)
                    yield _item("started", final, "final_answer")
                    yield _delta(final, answer)
                    self.assertEqual(seen, ["合同未签。"])
                    yield _item("completed", final, "final_answer", answer)
                    yield _DONE
                with _replay(events()):
                    out = dialogue.respond(text="准备合同讨论", messages=[], turns=[], documents=[], goal="",
                                           live=False, online=True, model="", effort="", cancel=threading.Event(),
                                           on_preview=seen.append)
                self.assertEqual(out["text"], "合同未签。")

    def test_legacy_content_waits_until_unique_completed_turn(self):
        pieces = []
        def events():
            yield _item("started", "a")
            yield _delta("a", '{"a":true}')
            yield _item("completed", "a", text='{"a":true}')
            self.assertEqual(pieces, [])
            yield _DONE
        self.assertEqual(stream._answer(events(), pieces.append), '{"a":true}')
        self.assertEqual(pieces, ['{"a":true}'])

    def test_two_unphased_answers_are_ambiguous_or_superseded_by_explicit_final(self):
        for final in (True, False):
            events = [_delta("a", "wrong"), _item("completed", "a", text="wrong"),
                      _delta("b", "wrong too"), _item("completed", "b", text="wrong too")]
            pieces = []
            if final:
                events += [_item("started", "f", "final_answer"), _delta("f", "{}"),
                           _item("completed", "f", text="{}")]
                self.assertEqual(stream._answer(events + [_DONE], pieces.append), "{}")
                self.assertEqual(pieces, ["{}"])
            else:
                with self.assertRaisesRegex(RuntimeError, "完整回答"):
                    stream._answer(events + [_DONE], pieces.append)
                self.assertEqual(pieces, [])
