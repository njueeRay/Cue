"""Offline agentMessage notifications, including frames queued before turn/start returns."""
import json
from itertools import chain
import threading
import unittest
from unittest.mock import patch

from engine import coach, stream


def _event(method, **params):
    return {"method": method, "params": {"threadId": "th", "turnId": "tu", **params}}


def _item(event, key, phase=None, text=""):
    item = {"type": "agentMessage", "text": text}
    if key is not None:
        item["id"] = key
    if phase is not None:
        item["phase"] = phase
    return _event("item/" + event, item=item)


def _delta(key, piece, **kwargs):
    if key is not None:
        kwargs["itemId"] = key
    return _event("item/agentMessage/delta", delta=piece, **kwargs)


_DONE = _event("turn/completed", turn={"id": "tu", "status": "completed"})


def _replay(events, early=()):
    """将已按单轮归属的旧事件送入诊断解析器，不模拟第二套 RPC。"""
    def complete(prompt, *, on_delta, cancel, schema, **options):
        result = json.loads(stream._answer(chain(early, events), on_delta, cancel=cancel))
        stream._validate(result, schema)
        return result
    return patch.object(stream, "complete", side_effect=complete)


class StreamMessageTests(unittest.TestCase):
    def test_only_final_phrases_reach_coach_before_completion(self):
        draft = '{"headline":"合同已经签好了。","points":["等待归档"],"source":""}'
        first = '{"headline":"还需确认签署进度，'
        last = '再安排归档。","points":["联系签署人"],"source":""}'
        seen, checkpoints = [], []

        def events():
            yield _item("completed", "c", "commentary", draft)
            yield _item("started", "f", "final_answer")
            yield _delta("f", first)
            checkpoints.append(seen.copy())
            yield _delta("f", last)
            checkpoints.append(seen.copy())
            yield _item("completed", "f", "final_answer", first + last)
            yield _DONE

        with _replay(events(), [_item("started", "c", "commentary"), _delta("c", draft)]):
            result = coach.suggest(mode="meeting", action="cue", focus="合同签了吗？",
                                   goal="", notes="", turns=[], online=True,
                                   cancel=threading.Event(), on_preview=seen.append)
        self.assertEqual(result["provider"], "codex")
        self.assertEqual(result["headline"], "还需确认签署进度，再安排归档。")
        self.assertEqual(checkpoints[0], [{"headline": "还需确认签署进度，", "points": []}])
        self.assertEqual(checkpoints[1][-1]["points"], ["联系签署人"])
        self.assertNotIn("合同已经签好了", str(seen))

    def answer(self, *events):
        self.pieces = []
        return stream._answer([*events, _DONE], self.pieces.append)

    def test_interleaved_late_and_unrelated_items_cannot_splice_or_replace(self):
        text = self.answer(
            _item("started", "c", "commentary"), _item("started", "f", "final_answer"),
            _delta("f", '{"n":'), _delta("c", "draft"), _delta("unknown", "other"),
            _delta(None, "unattributed"), _delta("f", "2}"),
            _item("completed", "f", text='{"n":2}'), _delta("f", "late"),
            _item("completed", "c", text='{"n":1}'),
            _item("completed", "unknown", text='{"n":3}'))
        self.assertEqual(self.pieces, ['{"n":', '2}'])
        self.assertEqual(text, '{"n":2}')

    def test_nonfinal_never_supplies_an_answer(self):
        for phase in ("commentary", "unknown"):
            for key in ("a", None):
                with self.subTest(key=key, phase=phase):
                    with self.assertRaisesRegex(RuntimeError, "未返回完整回答"):
                        self.answer(_item("started", key, phase), _delta(key, "{}"),
                                    _item("completed", key, text="{}"))
                    self.assertEqual(self.pieces, [])

    def test_anonymous_phases_and_delta_phase(self):
        for key in (None, "a"):
            with self.subTest(key=key):
                final = "f" if key else None
                text = self.answer(
                    _delta(key, "draft", phase="commentary"), _delta(key, "more"),
                    _item("completed", key, text="draft"),
                    _item("started", final, "final_answer"), _delta(final, "{}"),
                    _item("completed", final, text="{}"))
                self.assertEqual((text, self.pieces), ("{}", ["{}"]))

    def test_early_tagged_deltas_wait_for_matching_metadata(self):
        text = self.answer(
            _delta("c", "draft"), _delta("f", "{"),
            _item("completed", "c", "commentary", "draft"),
            _item("started", "f", "final_answer"), _delta("f", "}"),
            _item("completed", "f", text="{}"))
        self.assertEqual((text, self.pieces), ("{}", ["{", "}"]))

    def test_legacy_unphased_start_waits_even_for_opening_brace(self):
        for key in (None, "a"):
            with self.subTest(key=key):
                pieces = []

                def events():
                    yield _item("started", key)
                    yield _delta(key, "{")
                    self.assertEqual(pieces, [])
                    yield _delta(key, "}")
                    yield _item("completed", key, text="{}")
                    self.assertEqual(pieces, [])
                    yield _DONE

                self.assertEqual(stream._answer(events(), pieces.append), "{}")
                self.assertEqual(pieces, ["{", "}"])

    def test_mismatched_completion_cannot_finish_selected_item(self):
        with self.assertRaisesRegex(RuntimeError, "未返回完整回答"):
            self.answer(_item("started", "f", "final_answer"), _delta("f", "{}"),
                        _item("completed", "other", text="{}"))

    def test_new_anonymous_message_cannot_change_completed_final(self):
        text = self.answer(
            _item("started", None, "final_answer"), _delta(None, "{}"),
            _item("completed", None, text="{}"),
            _item("started", None, "commentary"), _delta(None, "late"),
            _item("completed", None, text="late"))
        self.assertEqual((text, self.pieces), ("{}", ["{}"]))

    def test_no_start_tagged_completion_resolves_only_its_own_deltas(self):
        for phase in ("final_answer", None):
            with self.subTest(phase=phase):
                text = self.answer(_delta("c", "draft"), _delta("f", "{"), _delta("f", "}"),
                                   _item("completed", "c", "commentary", "draft"),
                                   _item("completed", "f", phase, "{}"))
                self.assertEqual((text, self.pieces), ("{}", ["{", "}"]))

    def test_incomplete_final_cannot_fall_back_to_unphased_text(self):
        with self.assertRaisesRegex(RuntimeError, "未返回完整回答"):
            self.answer(_item("completed", "old", text="{}"),
                        _item("started", "f", "final_answer"), _delta("f", "{"))
        self.assertEqual(self.pieces, ["{"])

    def test_retry_discards_unconfirmed_draft_and_tools_abort_replay(self):
        text = self.answer(_delta("a", "draft"), _event("error", willRetry=True),
                           _item("started", "a", "final_answer"), _delta("a", "{}"),
                           _item("completed", "a", "final_answer", "{}"))
        self.assertEqual((text, self.pieces), ("{}", ["{}"]))
        with self.assertRaisesRegex(RuntimeError, "非文字"):
            self.answer(_event("item/started", item={"type": "webSearch"}))

    def test_filtered_and_buffered_deltas_still_count_toward_turn_limit(self):
        with patch.object(stream, "_LIMIT", 5), self.assertRaisesRegex(RuntimeError, "输出过长"):
            self.answer(_item("started", "c", "commentary"), _delta("c", "123"),
                        _delta("f", "45"), _item("started", "f", "final_answer"),
                        _delta("f", "6"))
        self.assertEqual(self.pieces, ["45"])

    def test_cancel_while_releasing_early_deltas(self):
        events = [_delta("f", "{"), _delta("f", "}"), _item("started", "f", "final_answer")]
        cancel = threading.Event()
        pieces = []

        def stop(piece):
            pieces.append(piece)
            cancel.set()

        with self.assertRaisesRegex(RuntimeError, "取消"):
            stream._answer(events, stop, cancel=cancel)
        self.assertEqual(pieces, ["{"])
