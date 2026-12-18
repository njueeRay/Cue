"""单次文字桥。保留原入口和请求边界，生成与登录检查由正式 SDK 适配层负责。"""
import json
import os
from pathlib import Path
import sys
import threading

# 兼容仍通过文字桥定位 Codex 的旧离线回放。环境过滤由运行时统一维护。
if __package__:
    from .codex_runtime import _binary, _env
else:
    from codex_runtime import _binary, _env

_SINGLE = threading.Lock()
_TIMEOUT = 35
_LIMIT = 16384


def _entrypoint():
    """旧客户端可从任意工作目录按文件路径启动，依赖只取项目现有环境。"""
    root = Path(__file__).resolve().parents[1]
    venv = root / ".venv"
    python = venv / "bin" / "python"
    if Path(sys.prefix).resolve() != venv.resolve():
        if not python.is_file() or not os.access(python, os.X_OK) or not (venv / "pyvenv.cfg").is_file():
            raise SystemExit("缺少可用的 Cue 项目 .venv，请先准备项目依赖。")
        if Path(sys.executable).absolute() == python:
            raise SystemExit("Cue 项目 .venv 无法启用。")
        os.execv(str(python), [str(python), "-B", str(Path(sys.argv[0]).resolve()), *sys.argv[1:]])
    if not sys.path or sys.path[0] != str(root):
        sys.path.insert(0, str(root))


def _sdk():
    # 旧脚本按路径启动时，先进入项目虚拟环境再加载 SDK 依赖。
    try:
        from engine import sdk_text
    except ImportError:
        raise RuntimeError("无法加载 Cue 文字 SDK，请检查项目依赖。") from None
    return sdk_text


def available():
    try:
        return _sdk().available()
    except (RuntimeError, OSError):
        return False


def complete(prompt, *, schema=None, cancel=None, on_delta=None):
    """外部入口只传文字。schema 和增量回调仅供程序内部使用。"""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 24000:
        raise RuntimeError("输入为空或超过 24000 字符")
    cancel = cancel or threading.Event()
    if cancel.is_set():
        raise RuntimeError("已取消")
    if not _SINGLE.acquire(timeout=1):
        raise RuntimeError("上一条请求还未结束")
    expired = threading.Event()

    def timeout():
        expired.set()
        cancel.set()

    timer = threading.Timer(_TIMEOUT, timeout)
    timer.daemon = True
    try:
        if cancel.is_set():
            raise RuntimeError("已取消")
        timer.start()
        try:
            result = _sdk().complete(prompt, schema=schema, cancel=cancel, on_delta=on_delta)
        finally:
            timer.cancel()
            if expired.is_set():
                raise RuntimeError("Codex 等待超时") from None
            if cancel.is_set():
                raise RuntimeError("已取消") from None
        if schema is None:
            if not isinstance(result, str) or not result.strip() or len(result) > _LIMIT:
                raise RuntimeError("未收到完整回答")
        elif (not isinstance(result, dict) or
              len(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False)) > _LIMIT):
            raise RuntimeError("Codex 返回的结构化回答无效")
        return result
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("Codex 运行失败或格式异常") from None
    finally:
        _SINGLE.release()


def main():
    # A single, bounded JSON request on stdin. Never expose a listener.
    try:
        raw = sys.stdin.buffer.read(98305)
        if len(raw) > 98304:
            raise ValueError
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"prompt"}:
            raise ValueError
        print(json.dumps({"ok": True, "text": complete(request["prompt"])}, ensure_ascii=False))
        return 0
    except RuntimeError as exc:
        message = str(exc)
    except (ValueError, TypeError, RecursionError):
        message = "仅接受包含 prompt 字符串的一个 JSON 对象"
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
    return 1


if __name__ == "__main__":
    _entrypoint()
    raise SystemExit(main())
