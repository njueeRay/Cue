"""Opt-in stdio companion for a single local MCP client."""
import asyncio
import sys
import threading

if __package__:
    from .codex_bridge import _entrypoint, available, complete
else:
    from codex_bridge import _entrypoint, available, complete

if __name__ == "__main__":
    if len(sys.argv) != 1:
        raise SystemExit("Only local stdio is supported")
    _entrypoint()

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    raise SystemExit("缺少 Cue 的 MCP 依赖，请检查项目 .venv。") from None

app = FastMCP("Cue Codex", log_level="ERROR")


@app.tool()
async def codex_status() -> str:
    """通过文字 SDK 检查本机 ChatGPT 登录方式，不发起生成。"""
    ready = await asyncio.to_thread(available)
    return "ChatGPT login detected" if ready else "Codex CLI with ChatGPT login required"


@app.tool()
async def codex_text(prompt: str) -> str:
    """用当前用户的本机 Codex 处理一项文字任务。内容会发送至 Codex 并消耗账户用量。仅供本人主动调用。"""
    cancel = threading.Event()
    try:
        return await asyncio.to_thread(complete, prompt, cancel=cancel)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from None
    finally:
        cancel.set()


if __name__ == "__main__":
    app.run(transport="stdio")
