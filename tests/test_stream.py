"""离线运行真实 SDK 客户端，唯一允许的子进程是测试内置的合成协议对端。"""
from pathlib import Path
import json
import os
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

from engine import codex_runtime as runtime, sdk_text, stream

_SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}},
           "additionalProperties": False, "required": ["n"]}
_PEER = r'''
import json, os, sys
case = sys.argv[1]
assert "CUE_TEST_SECRET" not in os.environ
assert os.environ["HOME"] == "/nonexistent"
def emit(**kwargs):
    print(json.dumps(kwargs, ensure_ascii=False), flush=True)

def notify(method, **kwargs):
    emit(method=method, params={"threadId":"th", "turnId":"tu", **kwargs})

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    p = msg.get("params", {})
    if method == "initialized" or method is None:
        continue
    if method == "initialize":
        result = {"userAgent":"offline/0.178.0"}
    elif method == "account/read":
        assert not p.get("refreshToken")
        result = {"requiresOpenaiAuth":True, "account": {"type":"apiKey"} if case=="other" else
                  {"type":"chatgpt","email":None,"planType":"plus"}}
    elif method == "model/list":
        result = {"data":[{"model":"catalog-default","inputModalities":["text"],"isDefault":True,
                           "supportedReasoningEfforts":[{"reasoningEffort":"low"}]}]}
    elif method == "thread/start":
        if case == "mcp":
            emit(method="mcpServer/status/updated", params={"status":"starting"})
        if case == "global":
            assert p["config"]["mcp_servers"] == {"demo":{"enabled":False}}
        assert p["ephemeral"] and p["environments"] == p["dynamicTools"] == []
        assert "Cue" not in p["baseInstructions"] and "不得调用工具" in p["baseInstructions"]
        assert p["config"]["web_search"] == "disabled"
        assert not p["config"]["skills"]["include_instructions"]
        assert not p["config"]["skills"]["bundled"]["enabled"]
        assert p["sandbox"] == "read-only" and p["approvalPolicy"] == "never"
        assert os.path.samefile(os.getcwd(), p["cwd"]) and not os.listdir(".")
        result = {"thread":{"id":"th","ephemeral":True,"cwd":p["cwd"],"modelProvider":"openai",
                            "environments":[]},"approvalPolicy":"never","runtimeWorkspaceRoots":[],
                  "model":p["model"],"modelProvider":"openai","cwd":p["cwd"],
                  "sandbox":{"type":"readOnly","networkAccess":False},
                  "instructionSources":["unexpected"] if case=="context" else []}
        if case == "global":
            result["instructionSources"] = ["/nonexistent/AGENTS.md"]
        if case == "root":
            result["runtimeWorkspaceRoots"] = ["unexpected"]
        if case == "model":
            result["model"] = "different"
    elif method == "turn/start":
        assert p["effort"] == "low" and p["model"] == "catalog-default" and p["environments"] == []
        assert p["input"] == [{"type":"text","text":"synthetic"}]
        plain = case.startswith("plain") or case in ("rewrite","oversize")
        assert ("outputSchema" not in p) if plain else p["outputSchema"]["required"] == ["n"]
        if case == "error":
            emit(id=msg["id"], error={"code":-32603, "message":"DO_NOT_LEAK"})
            continue
        if case == "approval":
            emit(id=msg["id"],method="item/commandExecution/requestApproval",params={})
        item = dict(type="agentMessage", id="a", phase="final_answer", text="")
        first, last = ("甲","乙") if plain else ('{"n":','2}')
        notify("item/agentMessage/delta",itemId="a",threadId="other",delta="ignored")
        if case.endswith("_draft"):
            draft = dict(type="agentMessage", text="")
            ids = {}
            if "anonymous" not in case:
                draft["id"] = ids["itemId"] = "draft"
            notify("item/started", item=draft, startedAtMs=0)
            notify("item/agentMessage/delta", delta="{", **ids)
            notify("item/agentMessage/delta", delta="草稿", **ids)
            notify("item/completed", item=dict(draft, phase="commentary", text="{草稿"), completedAtMs=1)
        if case in ("incomplete", "ambiguous"):
            notify("item/completed",item=dict(type="agentMessage",id="old",text=first+last),completedAtMs=1)
        if case == "schema_legacy_invalid":
            first, last = "{", "}"
        if case == "ambiguous" or "_legacy" in case:
            item.pop("phase")
        if case.startswith("plain_anonymous_") and not case.endswith("_draft"):
            item.pop("id")
        ids = {"itemId": "a"} if "id" in item else {}
        notify("item/started",item=item, startedAtMs=0)
        notify("item/agentMessage/delta",delta=first, **ids)
        turn = dict(id="tu", status="inProgress", items=[], itemsView="full")
        emit(id=msg["id"],result={"turn":turn})
        if case == "eof":
            break
        if case in ("timeout", "plain_wait"):
            continue
        if case == "interleaved":
            notify("item/agentMessage/delta",itemId="a",threadId="other",delta="ignored")
        if case in ("mcpToolCall", "webSearch", "commandExecution", "dynamicToolCall", "fileChange"):
            notify("item/started",item={"type":case, "id":"tool"},startedAtMs=1)
        notify("item/reasoning/textDelta",delta="ignored")
        notify("item/agentMessage/delta",itemId="a",turnId="other",delta="ignored")
        notify("item/agentMessage/delta",delta=last, **ids)
        text = {"schema":"{}", "rewrite":"新稿", "oversize":"x"*16385}.get(case, first+last)
        if case != "incomplete":
            notify("item/completed",item=dict(item, text=text),completedAtMs=1)
        notify("turn/completed",turn=dict(turn,status="failed" if case.endswith("failed") else "completed"))
        continue
    elif method in ("turn/interrupt", "thread/unsubscribe"):
        result = {}
    else:
        raise AssertionError(method)
    emit(id=msg["id"],result=result)
'''


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.case = "ok"
        self.procs, self.sent = [], []
        self.binary = self.enterContext(patch.object(runtime, "_binary", return_value="/fake-codex"))
        env = {"HOME": "/nonexistent", "CODEX_HOME": "/nonexistent", "CUE_TEST_SECRET": "NEVER_IN_ARGS"}
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        self.enterContext(patch.dict(os.environ, env, clear=True))
        popen = subprocess.Popen

        def spawn(argv, **kwargs):
            self.assertEqual(argv[0], "/usr/bin/env")
            self.assertIn("features.plugins=false", argv)
            if self.case == "global":
                self.assertIn("mcp_servers.demo.enabled=false", argv)
            self.assertIn("mcp_servers={}", argv)
            self.assertIn('web_search="disabled"', argv)
            self.assertIn("features.shell_tool=false", argv)
            self.assertIn("features.skip_host_skill_discovery=true", argv)
            self.assertIn("features.skill_search=false", argv)
            self.assertIn("features.tool_search=false", argv)
            self.assertEqual(tuple(argv[-3:]), ("app-server", "--listen", "stdio://"))
            self.assertNotIn("synthetic", str(argv))
            self.assertNotIn("NEVER_IN_ARGS", str(argv))
            idx = argv.index("/fake-codex")
            proc = popen([*argv[:idx], sys.executable, "-IBS", "-c", _PEER, self.case], **kwargs)
            self.procs.append((proc, kwargs["cwd"]))
            write = proc.stdin.write

            def capture(line):
                self.sent.append(json.loads(line))
                return write(line)

            self.enterContext(patch.object(proc.stdin, "write", capture))
            return proc

        self.enterContext(patch.object(subprocess, "Popen", spawn))

    def tearDown(self):
        for proc, cwd in self.procs:
            self.assertIsNotNone(proc.poll())
            self.assertTrue(proc.stdin.closed)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            self.assertFalse(Path(cwd).exists())

    def requests(self, method):
        return [m for m in self.sent if m.get("method") == method]

    def run_case(self, **params):
        return stream.complete("synthetic", schema=_SCHEMA, **params)

    def test_visible_catalog_and_pagination(self):
        rpc = Mock()
        base = {"id":"one", "displayName":"One", "isDefault":True, "inputModalities":["text"],
                "supportedReasoningEfforts":[{"reasoningEffort":"high"}, {"reasoningEffort":"medium"}]}
        rpc.call.side_effect = [
            {"data":[base, dict(base, id="image", inputModalities=["image"])], "nextCursor":"x"},
            {"data":[dict(base, id="hidden", hidden=True), base]}]
        rows = stream._catalog(rpc)
        self.assertEqual(rows, [dict(id="one", name="One", efforts=["high","medium"], default=True)])
        self.assertEqual(rpc.call.call_args.args[1]["cursor"], "x")
        self.assertEqual(stream._choose(rows, "", "minimal"), ("one", "medium"))
        self.assertEqual(stream.models()[0]["efforts"], ["low"])

    def test_warm_one_turn_only(self):
        slot = stream.Prepared("", "minimal")
        try:
            self.assertTrue(slot.ready.wait(2))
            self.assertIn("thread/start", [m.get("method") for m in self.sent])
            self.assertNotIn("turn/start", [m.get("method") for m in self.sent])
            self.assertNotIn("synthetic", str(self.sent))
            self.assertEqual(self.run_case(prepared=slot), {"n": 2})
            with self.assertRaisesRegex(RuntimeError, "已使用"):
                self.run_case(prepared=slot)
            self.assertEqual(len(self.procs), 1)
            self.assertEqual([m.get("method") for m in self.sent].count("turn/start"), 1)
        finally:
            slot.close()
            slot.worker.join(2)

    def test_catalog_cancellation_stops_before_first_or_next_page(self):
        cancel = threading.Event()
        cancel.set()
        rpc = Mock()
        with self.assertRaisesRegex(RuntimeError, "取消"):
            runtime._catalog(rpc, cancel=cancel)
        rpc.call.assert_not_called()

        def page(method, params):
            cancel.set()
            return {"data": [], "nextCursor": "second"}

        for entry in (sdk_text.models, lambda **kw: sdk_text.complete("synthetic", **kw)):
            cancel.clear()
            with self.subTest(entry=entry), patch.object(sdk_text._TextClient, "call", side_effect=page) as call:
                with self.assertRaisesRegex(RuntimeError, "取消"):
                    entry(cancel=cancel)
                call.assert_called_once()
                self.assertEqual(call.call_args.args[0], "model/list")
                self.assertIsNone(call.call_args.args[1]["cursor"])
        self.assertFalse(self.requests("thread/start"))

    def test_expired_warm_thread_reverts_to_cold(self):
        slot = stream.Prepared("", "minimal", idle=.01)
        slot.worker.join(2)
        self.assertTrue(slot.closed.is_set())
        self.assertNotIn("turn/start", [m.get("method") for m in self.sent])
        self.assertEqual(self.run_case(prepared=slot), {"n": 2})
        self.assertEqual(len(self.procs), 2)

    def test_selection(self):
        rows = [dict(id="big", efforts=["low"], default=True),
                dict(id="gpt-6-luna", efforts=["minimal","low"], default=False)]
        self.assertEqual(stream._choose(rows, "", "minimal"), ("big", "low"))
        self.assertEqual(stream._choose(rows, "big", "minimal"), ("big", "low"))
        for kwargs in (dict(effort="extreme"), dict(model="unknown")):
            with self.assertRaises(RuntimeError):
                self.run_case(**kwargs)
        self.assertFalse(any(m["method"] == "thread/start" for m in self.sent))

    def test_only_matching_deltas_including_early_frame(self):
        pieces = []
        with patch.object(stream, "_choose", wraps=stream._choose) as diagnostic:
            self.assertEqual(self.run_case(on_delta=pieces.append), {"n":2})
        diagnostic.assert_called_once()
        self.assertEqual(pieces, ['{"n":', '2}'])
        self.assertEqual(self.requests("turn/start")[0]["params"]["outputSchema"], _SCHEMA)

    def test_foreign_thread_with_same_turn_id_cannot_splice_deltas(self):
        self.case = "interleaved"
        pieces = []
        self.assertEqual(self.run_case(on_delta=pieces.append), {"n": 2})
        self.assertEqual("".join(pieces), '{"n":2}')

    def test_schema_requires_one_completed_answer_even_without_preview(self):
        for self.case in ("incomplete", "ambiguous"):
            with self.subTest(case=self.case), self.assertRaisesRegex(RuntimeError, "唯一且完整"):
                self.run_case()

    def test_sdk_schema_returns_dict_and_appendable_fragments(self):
        pieces = []
        result = sdk_text.complete("synthetic", model="catalog-default", effort="low",
                                   schema=_SCHEMA, on_delta=pieces.append)
        self.assertEqual(result, {"n": 2})
        self.assertEqual(json.loads("".join(pieces)), result)

    def test_cancel_during_delta(self):
        event = threading.Event()
        pieces = []

        def stop(piece):
            pieces.append(piece)
            event.set()

        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.run_case(cancel=event, on_delta=stop)
        self.assertEqual(pieces, ['{"n":'])
        self.assertEqual(self.requests("turn/interrupt")[0]["params"], {"threadId":"th","turnId":"tu"})

    def test_cancel_waits_for_interrupt_before_disposing_sdk(self):
        cancel = threading.Event()
        original = sdk_text._TextClient.turn_interrupt

        def delayed(client, thread, turn):
            threading.Event().wait(.03)
            return original(client, thread, turn)

        with patch.object(sdk_text._TextClient, 'turn_interrupt', delayed), self.assertRaisesRegex(RuntimeError, "取消"):
            self.run_case(cancel=cancel, on_delta=lambda x: cancel.set())
        self.assertEqual([m['params'] for m in self.requests('turn/interrupt')],
                         [dict(threadId='th',turnId='tu')])

    def test_pre_cancel_and_login(self):
        event = threading.Event()
        event.set()
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.run_case(cancel=event)
        self.binary.assert_not_called()
        self.case = "other"
        with self.assertRaisesRegex(RuntimeError, "登录"):
            stream.models()
        self.assertFalse(self.requests("thread/start"))
        self.assertFalse(sdk_text.available())
        self.case = "ok"
        self.assertTrue(sdk_text.available())
        self.assertFalse(self.requests("turn/start"))

    def test_timeout(self):
        self.case = "timeout"
        with patch.object(sdk_text, "_TIMEOUT", .1), self.assertRaisesRegex(RuntimeError, "超时"):
            self.run_case()

    def test_no_prompt_if_auth_or_isolation_fails(self):
        for self.case in ("other", "context"):
            with self.assertRaises(RuntimeError):
                self.run_case()
        self.assertNotIn("turn/start", [m.get("method") for m in self.sent])

    def test_global_only_and_mcp_overrides(self):
        self.case = "global"
        with patch.object(runtime, "_mcp_names", return_value=["demo"]):
            self.assertEqual(self.run_case(), {"n": 2})

    def test_isolation_failures_are_distinct_and_stop_before_turn(self):
        for self.case, message in (("root", "工程工作区"), ("model", "所选模型"),
                                   ("mcp", "MCP 活动"), ("context", "指令来源")):
            with self.subTest(case=self.case), self.assertRaisesRegex(RuntimeError, message):
                self.run_case()
        self.assertNotIn("turn/start", [m.get("method") for m in self.sent])

    def test_server_request_rejected_even_if_id_collides(self):
        self.case = "approval"
        with self.assertRaisesRegex(RuntimeError, "拒绝"):
            self.run_case()
        request = self.requests("turn/start")[0]
        self.assertIn({"id":request["id"], "result":{"decision":"decline"}}, self.sent)

    def test_core_schema_without_mcp_extras(self):
        schema = dict(_SCHEMA, properties={"n": {"type": "array", "minItems": 1, "maxItems": 2,
                                                "items": {"type": "string"}}})
        with patch.dict(sys.modules, {"jsonschema": None}):
            stream._validate({"n": ["a"]}, schema)
            for invalid in ({}, {"n": []}, {"n": [1]}, {"n": ["a", "b", "c"]},
                            {"n": ["a"], "extra": 1}):
                with self.assertRaises(ValueError):
                    stream._validate(invalid, schema)

    def test_fail_closed(self):
        for self.case in ("mcpToolCall", "webSearch", "commandExecution", "fileChange",
                          "dynamicToolCall", "eof", "failed", "schema", "error"):
            with self.subTest(case=self.case):
                with self.assertRaises(RuntimeError) as caught:
                    self.run_case()
                self.assertNotIn("DO_NOT_LEAK", str(caught.exception))

    def test_text_bridge_append_only(self):
        self.case = "plain"
        pieces = []
        self.assertEqual(sdk_text.complete("synthetic", on_delta=pieces.append), "甲乙")
        self.assertEqual(pieces, ["甲", "乙"])
        self.assertFalse(self.requests("skills/list"))
        self.assertFalse(self.requests("modelProvider/capabilities/read"))
        self.case = "rewrite"
        pieces.clear()
        with self.assertRaisesRegex(RuntimeError, "替换"):
            sdk_text.complete("synthetic", on_delta=pieces.append)
        self.assertEqual(pieces, ["甲", "乙"])
        self.case = "oversize"
        with self.assertRaises(RuntimeError):
            sdk_text.complete("synthetic")

    def test_late_commentary_never_enters_text_or_schema_stream(self):
        for self.case in ("plain_draft", "plain_anonymous_draft", "schema_draft", "schema_anonymous_draft"):
            with self.subTest(case=self.case):
                pieces = []
                plain = self.case.startswith("plain")
                value = sdk_text.complete("synthetic", schema=None if plain else _SCHEMA, on_delta=pieces.append)
                self.assertEqual(pieces, ["甲", "乙"] if plain else ['{"n":', '2}'])
                self.assertEqual(value, "甲乙" if plain else {"n": 2})

    def test_unphased_text_requires_successful_turn_and_supports_anonymous_items(self):
        for self.case in ("plain_legacy", "plain_anonymous_legacy", "plain_anonymous_final"):
            with self.subTest(case=self.case):
                pieces = []
                self.assertEqual(sdk_text.complete("synthetic", on_delta=pieces.append), "甲乙")
                self.assertEqual("".join(pieces), "甲乙")

    def test_unverified_fragments_do_not_escape_on_failure(self):
        for self.case in ("plain_legacy_failed", "plain_anonymous_final_failed", "schema_legacy_invalid"):
            with self.subTest(case=self.case):
                pieces = []
                schema = _SCHEMA if self.case.startswith("schema") else None
                with self.assertRaises(RuntimeError):
                    sdk_text.complete("synthetic", schema=schema, on_delta=pieces.append)
                self.assertEqual(pieces, [])

    def test_unattributed_participant_snapshot_cannot_bypass_phase_checks(self):
        def run(lane, label, prompt, skill, cancel, on_text, on_progress):
            on_text("未确认的草稿")
            return "终稿"

        pieces = []
        with patch.object(sdk_text.Participant, "_run", side_effect=run):
            self.assertEqual(sdk_text.complete("synthetic", on_delta=pieces.append), "终稿")
        self.assertEqual(pieces, ["终稿"])

    def test_plain_first_delta_arrives_without_completion(self):
        self.case = "plain_wait"
        cancel, pieces = threading.Event(), []

        def stop(piece):
            pieces.append(piece)
            cancel.set()

        with patch.object(sdk_text, "_TIMEOUT", 1), self.assertRaisesRegex(RuntimeError, "取消"):
            sdk_text.complete("synthetic", cancel=cancel, on_delta=stop)
        self.assertEqual(pieces, ["甲"])

    def test_invalid_input_never_opens_session(self):
        for text in ("", " ", "x"*24001):
            with self.assertRaises(RuntimeError):
                sdk_text.complete(text)
        with self.assertRaises(RuntimeError):
            stream.complete("synthetic", schema=None)
        self.binary.assert_not_called()
