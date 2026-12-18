"""Opt-in, loopback-only text compatibility adapter for the owner's desktop apps."""
import hmac
import json
import secrets
import select
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if __package__:
    from .codex_bridge import _LIMIT, _entrypoint, complete
else:
    from codex_bridge import _LIMIT, _entrypoint, complete

MODEL = "codex-local"
PORT = 39417


def to_prompt(data):
    if not isinstance(data, dict) or data.get("model") != MODEL:
        raise ValueError("请选择 codex-local")
    if not isinstance(data.get("stream", False), bool):
        raise ValueError("stream 应为布尔值")
    if (any(data.get(k) for k in ("tools", "functions", "response_format", "audio", "modalities"))
            or type(data.get("n", 1)) is not int or data.get("n", 1) != 1):
        raise ValueError("仅支持单条纯文本回答")
    messages = data.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 100:
        raise ValueError("messages 需包含 1 至 100 条消息")
    parts = []
    for m in messages:
        if (not isinstance(m, dict) or m.get("role") not in ("user", "assistant", "system", "developer")
                or set(m) - {"role","content","name"}):
            raise ValueError("仅支持常规文字消息")
        content = m.get("content")
        if isinstance(content, list) and all(isinstance(c,dict) and c.get("type") == "text"
                                            and isinstance(c.get("text"),str) for c in content):
            content = "\n".join(c["text"] for c in content)
        if not isinstance(content, str):
            raise ValueError("不支持图片、文件、音频和工具")
        parts.append({"role":m["role"],"content":content})
    if not any(m["role"] == "user" and m["content"].strip() for m in parts):
        raise ValueError("缺少用户文字")
    prompt = "下面是本地应用提交的对话，请只回应最后的用户请求。\n" + json.dumps(
        parts, ensure_ascii=False, separators=(",",":"))
    if len(prompt) > 24000:
        raise ValueError("本次对话过长，请缩短至 24000 字符以内")
    return prompt


class Handler(BaseHTTPRequestHandler):
    server_version = "Cue"
    sys_version = ""

    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def send_bytes(self, code, body, mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def reply(self, code, value):
        if code >= 400:
            value = {"error":{"message":value,"type":"local_bridge_error","code":code}}
        self.send_bytes(code, json.dumps(value, ensure_ascii=False).encode())

    def authorized(self):
        port = self.server.server_port
        auth = self.headers.get("Authorization","").encode()
        if (len(self.headers.get_all("Host", [])) != 1
                or self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or "Origin" in self.headers or "Sec-Fetch-Site" in self.headers):
            self.reply(403, "仅接受本机应用")
            return False
        if (len(self.headers.get_all("Authorization", [])) != 1
                or not hmac.compare_digest(auth, b"Bearer " + self.server.token.encode())):
            self.reply(401, "本地访问码无效")
            return False
        return True

    def do_GET(self):
        if not self.authorized():
            return
        if self.path != "/v1/models":
            return self.reply(404, "未知路径")
        self.reply(200, {"object":"list","data":[{"id":MODEL,"object":"model","created":0,"owned_by":"local"}]})

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/v1/chat/completions":
            return self.reply(404, "仅支持 /v1/chat/completions")
        if ("Transfer-Encoding" in self.headers or self.headers.get_content_type() != "application/json"
                or len(self.headers.get_all("Content-Type", [])) != 1
                or len(self.headers.get_all("Content-Length", [])) != 1):
            return self.reply(400, "请发送带长度的 JSON")
        try:
            length = self.headers["Content-Length"]
            if not length.isascii() or not length.isdecimal():
                raise ValueError
            n = int(length)
            if not 0 < n <= 98304:
                return self.reply(413, "请求过大或为空")
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValueError
            data = json.loads(raw)
        except (ValueError, TimeoutError, RecursionError):
            return self.reply(400, "无效的 JSON 请求")
        try:
            prompt = to_prompt(data)
        except ValueError as err:
            return self.reply(400, str(err))
        if not self.server.slot.acquire(blocking=False):
            return self.reply(429, "已有一条请求正在处理")
        # 断连只取消当前请求，服务停止标记由 Adapter 独占。
        cancel, finished = threading.Event(), threading.Event()
        try:
            if self.server.cancel.is_set():
                return self.reply(503, "文字桥正在停止")
            watcher = threading.Thread(target=self.watch_peer, args=(cancel, finished), daemon=True)
            watcher.start()
            self.generate(prompt, data.get("stream", False), cancel)
        except OSError:
            cancel.set()
        finally:
            finished.set()
            cancel.set()
            self.server.slot.release()

    def watch_peer(self, cancel, finished):
        # 无增量时也能发现断连，例如用户在等待首字时关闭窗口。
        while not finished.is_set() and not cancel.is_set():
            try:
                if self.server.cancel.is_set():
                    cancel.set()
                    return
                ready, _, _ = select.select([self.connection], [], [], .05)
                if ready and not finished.is_set():
                    if not self.connection.recv(1, socket.MSG_PEEK):
                        cancel.set()
                        return
                    finished.wait(.05)
            except (OSError, ValueError):
                cancel.set()
                return

    def event(self, value):
        payload = "[DONE]" if value == "[DONE]" else json.dumps(value, ensure_ascii=False)
        self.wfile.write(("data: " + payload + "\n\n").encode())
        self.wfile.flush()

    def generate(self, prompt, stream, cancel):
        base = {"id":"chatcmpl-"+secrets.token_hex(10),"created":int(time.time()),"model":MODEL}
        sent = ""

        def chunk(delta, reason=None):
            self.event({**base, "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]})

        def append(piece):
            nonlocal sent
            if cancel.is_set() or self.server.cancel.is_set():
                raise RuntimeError("已取消")
            if not isinstance(piece, str) or len(sent) + len(piece) > _LIMIT:
                raise RuntimeError("Codex 返回的文字无效或过长")
            if piece:
                try:
                    chunk({"content": piece})
                except OSError:
                    cancel.set()
                    raise
                sent += piece

        if stream:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            chunk({"role": "assistant"})
        try:
            answer = complete(prompt, cancel=cancel, on_delta=append if stream else None)
            if cancel.is_set() or self.server.cancel.is_set():
                raise RuntimeError("已取消")
            if stream:
                # SSE 无法撤回已发送的文字，只补齐定稿中尚未发送的后缀。
                if not answer.startswith(sent):
                    raise RuntimeError("Codex 定稿与已发送片段不一致，本次回答不完整")
                append(answer[len(sent):])
        except Exception as exc:
            message = str(exc) if isinstance(exc, RuntimeError) else "Codex 本次未完成"
            if not stream:
                return self.reply(503, message)
            self.event({"error": {"message": message, "type": "local_bridge_error", "code": 503}})
            self.event("[DONE]")
            return
        if stream:
            chunk({}, "stop")
            self.event("[DONE]")
        else:
            self.reply(200, {**base, "object": "chat.completion", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]})


class Adapter(ThreadingHTTPServer):
    def __init__(self, port=PORT):
        self.token = secrets.token_urlsafe(32)
        self.slot = threading.BoundedSemaphore(1)
        self.cancel = threading.Event()
        super().__init__(("127.0.0.1", port), Handler)

    def server_close(self):
        self.cancel.set()
        if self.slot.acquire(timeout=1):
            self.slot.release()
        super().server_close()

    def handle_error(self, request, client_address):
        pass  # Do not log requests or exception data.


def main():
    import sys
    if not sys.stdout.isatty():
        raise SystemExit("请在本机终端中启动，临时访问码仅在终端显示。")
    try:
        server = Adapter()
    except OSError:
        raise SystemExit(f"端口 {PORT} 不可用，请检查是否已启动。")
    print(f"Base URL   http://127.0.0.1:{PORT}/v1")
    print(f"API Key    {server.token}")
    print(f"Model      {MODEL}")
    print("仅供本人使用。请求会消耗本机 Codex 登录账户的用量。按 Ctrl+C 停止，重启后访问码将更换。")
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    _entrypoint()
    main()
