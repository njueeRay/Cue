"""Verify the local stdio server using a real MCP client. --live makes one request."""
import argparse
import asyncio
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from engine.codex_runtime import _env

ROOT = Path(__file__).resolve().parents[1]


async def verify(live, minimal_env=False):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "engine/codex_mcp.py")],
                                   env=None if minimal_env else _env())
    async with stdio_client(params) as pipes, ClientSession(*pipes) as session:
        await session.initialize()
        tools = {t.name for t in (await session.list_tools()).tools}
        assert tools == {"codex_text", "codex_status"}, tools
        result = await session.call_tool("codex_status", {})
        assert not result.isError
        print(sorted(tools), result.content[0].text, flush=True)
        bad = await session.call_tool("codex_text", {"prompt": ""})
        assert bad.isError
        if live:
            answer = await session.call_tool("codex_text", {
                "prompt": "面试时对方问项目的最大挑战。请用中文给出一句不超过30字的回答思路，不虚构经历。"
            })
            assert not answer.isError and answer.content[0].text.strip(), answer.content
            print(answer.content[0].text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--minimal-env", action="store_true", help="仅继承 MCP SDK 默认环境，用来排查代理差异")
    args = parser.parse_args()
    asyncio.run(asyncio.wait_for(verify(args.live, args.minimal_env), timeout=70))
