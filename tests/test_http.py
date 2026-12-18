import http.client
import json
import threading
import unittest
from unittest.mock import patch
from engine.codex_http import Adapter, MODEL, PORT


class HTTPTests(unittest.TestCase):
    def setUp(self):
        sdk = self.enterContext(patch("engine.codex_bridge._sdk")).return_value
        self.complete = sdk.complete
        self.complete.return_value = "测试回答"
        self.server = Adapter(0)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.03,), daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.data = {"model":MODEL, "messages":[{"role":"user","content":"你好"}]}

    def request(self, data=None, auth=True, **headers):
        c = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        self.addCleanup(c.close)
        if auth:
            headers["Authorization"] = "Bearer " + self.server.token
        headers["Content-Type"] = "application/json"
        if data is None:
            c.request("GET", "/v1/models", headers=headers)
        else:
            c.request("POST", "/v1/chat/completions", json.dumps(data),headers=headers)
        r = c.getresponse()
        self.addCleanup(r.close)
        return r

    def call(self, data=None, auth=True, **headers):
        r = self.request(data, auth, **headers)
        return r.status, r.read().decode()

    def test_access(self):
        self.assertEqual((MODEL, PORT), ("codex-local", 39417))
        self.assertEqual(self.server.server_address[0],"127.0.0.1")
        self.assertEqual(self.call(auth=False)[0],401)
        self.assertEqual(self.call(self.data, auth=False, Authorization="Bearer incorrect")[0],401)
        self.assertEqual(self.call(self.data,Origin="https://example.org")[0],403)
        self.assertEqual(self.call(self.data,Origin="")[0],403)
        self.assertEqual(self.call(self.data, **{"Sec-Fetch-Site":"same-origin"})[0],403)
        self.assertEqual(self.call(self.data,Host="example.org")[0],403)
        self.assertEqual(json.loads(self.call()[1])["data"][0]["id"],MODEL)
        self.complete.assert_not_called()

    def test_text_and_sse(self):
        code, body = self.call(self.data)
        self.assertEqual(code,200)
        self.assertEqual(json.loads(body)["choices"][0]["message"]["content"],"测试回答")
        code, body = self.call(self.data | {"stream":True})
        self.assertEqual(code,200)
        self.assertIn("测试回答", body)
        self.assertTrue(body.endswith("data: [DONE]\n\n"))

    def test_reject_unsupported(self):
        for change in ({"messages":[]},{"tools":[{}]},{"model":"unknown"}, {"n":True},
                       {"stream":"true"}, {"response_format":{"type":"json_object"}},
                       {"messages":[{"role":"user","content":"x"*24000}]}, {"messages":[
                {"role":"user","content":[{"type":"image_url"}]}]}):
            self.assertEqual(self.call(self.data | change)[0],400)
        self.complete.assert_not_called()

    def test_ambiguous_headers_rejected(self):
        for key, value, code in [("Content-Length", "2", 400), ("Transfer-Encoding", "chunked", 400),
                                 ("Content-Type", "application/json", 400), ("Host", "invalid", 403),
                                 ("Authorization", "other", 401)]:
            c = http.client.HTTPConnection(*self.server.server_address, timeout=2)
            with self.subTest(header=key):
                try:
                    c.putrequest("POST", "/v1/chat/completions")
                    c.putheader("Authorization", "Bearer " + self.server.token)
                    c.putheader("Content-Type", "application/json")
                    c.putheader("Content-Length", "2")
                    c.putheader(key, value)
                    c.endheaders(b"{}")
                    with c.getresponse() as r:
                        self.assertEqual(r.status, code)
                finally:
                    c.close()
        self.complete.assert_not_called()

    def frame(self, response):
        line = response.readline()
        self.assertTrue(line.startswith(b"data: "), line)
        self.assertEqual(response.readline(), b"\n")
        return json.loads(line[6:])

    def test_first_delta_precedes_completion_and_slot_stays_busy(self):
        release = threading.Event()
        def generate(prompt, *, on_delta, **kwargs):
            on_delta("第一\n段")
            if not release.wait(2):
                raise RuntimeError("未能实时交付")
            on_delta("二")
            return "第一\n段二。"
        self.complete.side_effect = generate
        try:
            response = self.request(self.data | {"stream": True})
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            self.assertIsNone(response.headers.get("Content-Length"))
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            role = self.frame(response)
            self.assertEqual(role["choices"][0]["delta"], {"role": "assistant"})
            first = self.frame(response)
            self.assertEqual(first["choices"][0]["delta"], {"content": "第一\n段"})
            self.assertEqual(self.call(self.data)[0], 429)
        finally:
            release.set()
        second, suffix, stop = [self.frame(response) for _ in range(3)]
        for chunk in (first, second, suffix, stop):
            self.assertEqual(chunk["id"], role["id"])
            self.assertEqual(chunk["model"], MODEL)
        self.assertEqual(second["choices"][0]["delta"], {"content": "二"})
        self.assertEqual(suffix["choices"][0]["delta"], {"content": "。"})
        self.assertEqual(stop["choices"][0]["finish_reason"], "stop")
        self.assertEqual(response.read(), b"data: [DONE]\n\n")
        self.complete.assert_called_once()

    def test_stream_error_never_claims_success_or_replays(self):
        for mode in ("failed", "mismatch", "oversize", "cancel", "unicode"):
            def generate(prompt, *, on_delta, cancel, **kwargs):
                on_delta("已见片段")
                if mode == "failed":
                    raise RuntimeError("流中断")
                if mode == "cancel":
                    cancel.set()
                if mode == "oversize":
                    on_delta("x" * 16385)
                if mode == "unicode":
                    raise ValueError("SECRET")
                return "其他回答"
            with self.subTest(mode=mode):
                self.complete.side_effect = generate
                response = self.request(self.data | {"stream": True})
                self.frame(response)
                self.assertEqual(self.frame(response)["choices"][0]["delta"], {"content": "已见片段"})
                error = self.frame(response)
                self.assertEqual(error["error"]["code"], 503)
                self.assertNotIn("SECRET", error["error"]["message"])
                self.assertNotIn("choices", error)
                self.assertEqual(response.read(), b"data: [DONE]\n\n")
        self.assertEqual(self.complete.call_count, 5)

    def test_error_before_output_and_non_stream_error(self):
        self.complete.side_effect = RuntimeError("流中断")
        self.assertEqual(self.call(self.data)[0], 503)
        r = self.request(self.data | {"stream": True})
        self.frame(r)
        self.assertEqual(self.frame(r)["error"]["message"], "流中断")
        self.assertEqual(r.read(), b"data: [DONE]\n\n")

    def test_disconnect_while_waiting_for_first_delta_only_cancels_one(self):
        waiting, stopped = threading.Event(), threading.Event()
        def wait_for_cancel(prompt, *, cancel, **kwargs):
            waiting.set()
            if cancel.wait(2):
                stopped.set()
            return "迟到"
        self.complete.side_effect = wait_for_cancel
        response = self.request(self.data | {"stream": True})
        self.frame(response)
        self.assertTrue(waiting.wait(1))
        response.close()
        self.assertTrue(stopped.wait(1))
        self.assertTrue(self.server.slot.acquire(timeout=1))
        self.server.slot.release()
        self.assertFalse(self.server.cancel.is_set())
        self.complete.side_effect = None
        self.assertEqual(self.call(self.data)[0], 200)

    def test_shutdown_cancels_even_during_silence(self):
        waiting = threading.Event()
        def blocked(prompt, *, cancel, **kwargs):
            waiting.set()
            cancel.wait(2)
            return "迟到"
        self.complete.side_effect = blocked
        response = self.request(self.data | {"stream": True})
        self.frame(response)
        self.assertTrue(waiting.wait(1))
        self.server.cancel.set()
        self.assertIn("取消", self.frame(response)["error"]["message"])
        self.assertEqual(response.read(), b"data: [DONE]\n\n")
