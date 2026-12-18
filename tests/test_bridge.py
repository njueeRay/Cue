"""使用内存 SDK 和 MCP 替身，不访问真实账号、网络或子进程。"""
import asyncio
import io
import json
from pathlib import Path
import runpy
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from engine import codex_bridge as bridge, codex_runtime


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.sdk = Mock(spec=["available", "complete"])
        self.enterContext(patch.object(bridge, "_sdk", return_value=self.sdk))

    def test_auth_rejects_api_key_and_strips_secret_environment(self):
        self.sdk.available.return_value = False
        self.assertFalse(bridge.available())
        self.sdk.available.assert_called_once_with()
        self.sdk.complete.assert_not_called()
        self.assertIs(bridge._binary, codex_runtime._binary)
        with patch.object(codex_runtime, "os", SimpleNamespace(pathsep=":", environ={
                "CODEX_API_KEY": "dummy", "OPENAI_API_KEY": "dummy", "PATH": "/bin"})), \
                patch.object(Path, "home", return_value=Path("/example")):
            self.assertEqual(set(bridge._env()), {"PATH"})

    def stdin(self, raw):
        output = io.StringIO()
        with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))), \
                patch.object(sys, "stdout", output):
            code = bridge.main()
        return code, json.loads(output.getvalue())

    def test_request_only_stdin(self):
        self.sdk.complete.return_value = "答"
        self.assertEqual(self.stdin(b'{"prompt":"example"}'), (0, {"ok": True, "text": "答"}))
        args, kwargs = self.sdk.complete.call_args
        self.assertEqual(args, ("example",))
        self.assertIsNone(kwargs["schema"])
        self.assertIsNone(kwargs["on_delta"])
        for raw in (b'{"prompt":"x","schema":{}}', b'{"prompt":"x","model":"y"}',
                    b'{"prompt":1}', b'{}', b'not json', b' ' * 98305):
            code, result = self.stdin(raw)
            self.assertEqual(code, 1)
            self.assertFalse(result["ok"])
        self.sdk.complete.assert_called_once()

    def test_sdk_schema_and_incremental_callback(self):
        schema = {"type": "object"}
        cancel = threading.Event()
        emit = Mock()
        self.sdk.complete.return_value = {"quote": "ok"}
        self.assertEqual(bridge.complete("x", schema=schema, cancel=cancel, on_delta=emit), {"quote": "ok"})
        self.sdk.complete.assert_called_once_with("x", schema=schema, cancel=cancel, on_delta=emit)
        self.sdk.available.assert_not_called()

    def test_fail_closed(self):
        for prompt in ("", "  ", None, "x" * 24001):
            with self.assertRaises(RuntimeError):
                bridge.complete(prompt)
        self.sdk.complete.assert_not_called()
        for result in (None, " ", {}, "x" * 16385):
            self.sdk.complete.return_value = result
            with self.assertRaisesRegex(RuntimeError, "完整回答"):
                bridge.complete("x")
        self.sdk.complete.return_value = '{"quote":"bad"}'
        with self.assertRaisesRegex(RuntimeError, "结构化"):
            bridge.complete("x", schema={"type": "object"})
        self.sdk.complete.side_effect = ValueError("SECRET")
        self.assertNotIn("SECRET", self.stdin(b'{"prompt":"x"}')[1]["error"])

    def test_no_process_after_cancel(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(RuntimeError):
            bridge.complete("x", cancel=cancel)
        self.sdk.complete.assert_not_called()

    def test_cancel_inflight(self):
        cancel = threading.Event()
        def finish(*args, **kwargs):
            kwargs["cancel"].set()
            return "late"
        self.sdk.complete.side_effect = finish
        with self.assertRaisesRegex(RuntimeError, "取消"):
            bridge.complete("x", cancel=cancel)
        self.assertTrue(cancel.is_set())

    def test_timeout_cancels_sdk_and_releases_single_slot(self):
        def block(*args, cancel, **kwargs):
            self.assertTrue(cancel.wait(1))
            raise RuntimeError("已取消")
        self.sdk.complete.side_effect = block
        with patch.object(bridge, "_TIMEOUT", .03), self.assertRaisesRegex(RuntimeError, "超时"):
            bridge.complete("x")
        self.sdk.complete.side_effect = None
        self.sdk.complete.return_value = "ok"
        self.assertEqual(bridge.complete("next"), "ok")

    def test_direct_script_selects_project_python_without_install(self):
        root = Path(bridge.__file__).resolve().parents[1]
        script = str(root / "engine/codex_mcp.py")
        with patch.object(bridge, "sys", SimpleNamespace(prefix="/example", executable="/example/python",
                                                        argv=[script])), \
                patch.object(bridge.os, "execv", side_effect=SystemExit) as launch, \
                self.assertRaises(SystemExit):
            bridge._entrypoint()
        python = str(root / ".venv/bin/python")
        launch.assert_called_once_with(python, [python, "-B", script])


class MCPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 用装饰器替身验证旧工具签名。真实 MCP 服务和传输均不实例化。
        self.app = Mock()
        self.tools = {}
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn
        self.app.tool.return_value = register
        fake = SimpleNamespace(FastMCP=Mock(return_value=self.app))
        self.sdk = Mock()
        self.enterContext(patch.object(bridge, "_sdk", return_value=self.sdk))
        with patch.dict(sys.modules, {"mcp.server.fastmcp": fake}):
            runpy.run_module("engine.codex_mcp")
        self.app.run.assert_not_called()

    async def test_status_text_and_error(self):
        self.assertEqual(set(self.tools), {"codex_status", "codex_text"})
        self.sdk.available.return_value = True
        self.assertEqual(await self.tools["codex_status"](), "ChatGPT login detected")
        self.sdk.complete.assert_not_called()
        self.sdk.complete.return_value = "ok"
        self.assertEqual(await self.tools["codex_text"]("x"), "ok")
        with self.assertRaisesRegex(ValueError, "输入"):
            await self.tools["codex_text"]("")
        self.sdk.complete.assert_called_once()

    async def test_task_cancellation_signals_sdk(self):
        entered, stopped = threading.Event(), threading.Event()
        def block(*args, cancel, **kwargs):
            entered.set()
            if cancel.wait(1):
                stopped.set()
            return "late"
        self.sdk.complete.side_effect = block
        task = asyncio.create_task(self.tools["codex_text"]("x"))
        self.assertTrue(await asyncio.to_thread(entered.wait, 1))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(await asyncio.to_thread(stopped.wait, 1))
