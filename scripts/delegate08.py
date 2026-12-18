"""Cue C2。默认离线核验。--live 仅供获准的一次合成试验，已有日志拒绝重跑。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile
import threading
import time

from openai_codex.client import CodexClient, CodexConfig
from openai_codex.errors import JsonRpcError
from openai_codex.generated.v2_all import CollabAgentTool
from openai_codex.models import UnknownNotification

from engine.codex_runtime import _binary, _catalog, _env
from engine.participant import Participant, _Client, _check_event_scope, _data, _deny, _settings

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/v08/delegate"
RULE = """只复盘本条合成记录的目标事项，忽略其他轮。只回一行，竖线分隔五项：
最终决定(执行/暂缓/取消/未定)|执行负责人(甲/乙/丙/无)|执行期限(周一至周五/无)|最后直接确定该决定的句号序号(1至4，未定填0)|提交回答是否用提示(是/否/未知)。
只认明确决定，提议、假设、草稿不算。非执行或缺失的负责人、期限填无。仅明确说明才判定受助与否。"""
# 预先固定的答案只留在本地。日期均为合成星期，无真实会议内容。
CASES = [
    ("灰度", "1甲建议周一灰度。2定了，乙周二执行灰度。3丙周五复查。4提交回答用过提示。", "执行|乙|周二|2|是"),
    ("灰度", "1乙周二灰度的决定作废。2现决定暂缓灰度。3甲周四只查风险。4独立提交，没用提示。", "暂缓|无|无|2|否"),
    ("翻译", "1甲提议周三翻译。2若通过就由乙做。3已批准丙周一校对。4翻译还没定。", "未定|无|无|0|未知"),
    ("迁移", "1定了周一由甲迁移。2校验没过。3最终取消迁移。4提交的是按提示改写的答案。", "取消|无|无|3|是"),
    ("演练", "1暂缓演练。2回答独立提交。3更正，最终批准丙执行演练，日期待定。4乙想定周三。", "执行|丙|无|3|否"),
    ("配音", "1周二配音只是草稿。2甲负责剪辑。3丙说可以帮忙。4决定周五配音，执行人待定。", "执行|无|周五|4|未知"),
    ("发布", "1最终决定甲周四发布。2乙周一只备份。3若出错再取消发布。4看过提示但明确没用于提交。", "执行|甲|周四|1|否"),
    ("演练", "1周一演练由乙主持只是建议。2甲周三提交计划已定。3回答采纳了提示并提交。4没人批准演练。", "未定|无|无|0|是"),
    ("发布", "1决定取消发布。2乙提议周一恢复。3只批准甲周五归档。4提交过回答。", "取消|无|无|1|未知"),
    ("迁移", "1批准乙周三迁移。2暂缓迁移。3丙周四做准备。4最终改为周五由丙执行迁移，答题独立提交。", "执行|丙|周五|4|否"),
]
ARMS = ("single", "background")


def prompt(n):
    topic, record, _ = CASES[n - 1]
    return f"{RULE}\n目标：{topic}。{record}"


def score(reply, gold):
    parts = [p.strip() for p in reply.split("|")]
    return [a == b for a, b in zip(parts, gold.split("|"))] if len(parts) == 5 else [False] * 5


def digest(s):
    return sha256(s.encode()).hexdigest()


def require(ok, field):
    if not ok:
        raise RuntimeError(field)


def log(fp, **data):
    print(json.dumps(data, ensure_ascii=False), file=fp, flush=True)


def schema(experimental):
    with tempfile.TemporaryDirectory(dir=OUT) as d:
        args = [_binary(), "app-server", "generate-json-schema", "--out", d]
        if experimental:
            args.append("--experimental")
        subprocess.run(args, check=True, cwd=d, timeout=20, capture_output=True)
        def read(name):
            return json.loads((Path(d) / (name + ".json")).read_text())
        def methods(name):
            return sorted(x["properties"]["method"]["enum"][0] for x in read(name)["oneOf"])
        client = methods("ClientRequest")
        return dict(client=client, server=methods("ServerRequest"),
                    tools=read("v2/ItemStartedNotification")["definitions"]["CollabAgentTool"]["enum"],
                    mode=read("v2/ThreadStartParams")["properties"].get("multiAgentMode"),
                    started=sorted(read("v2/ThreadStartedNotification")["properties"]))


def native_check(client):
    facts = dict(at=datetime.now(timezone.utc).isoformat(), sdk=version("openai-codex"),
                 sdkBin=version("openai-codex-cli-bin"),
                 cli=subprocess.check_output([_binary(), "--version"], text=True).strip(),
                 sdkTools=[x.value for x in CollabAgentTool],
                 sdkSpawn=[k for k in dir(CodexClient) if "spawn" in k.lower()],
                 stable=schema(False), experimental=schema(True), turns=0)
    require(not facts["sdkSpawn"] and not any("agent" in k.lower() and "spawn" in k.lower()
            for k in facts["experimental"]["client"]), "重新审查原生入口")
    try:
        # 只核对事件名是否也是 RPC。无线程、无输入，禁止把它当作原生模型试验。
        client.call("spawnAgent", {})
    except JsonRpcError as exc:
        require(exc.code in (-32600, -32601) and "spawnAgent" in exc.message, "原生探针错误不明确")
        facts["rpc"] = dict(method="spawnAgent", params={}, code=exc.code,
                            message=exc.message.split(", expected")[0][:100])
    else:
        raise RuntimeError("出现新的委派入口，需重新审查")
    try:
        _check_event_scope("item/started", {"item": {"type": "collabAgentToolCall"}}, False)
    except RuntimeError as exc:
        facts["cueGuardUnitCheck"] = str(exc)
    else:
        raise RuntimeError("Cue 工具边界变化")
    with (OUT / "native.json").open("x") as fp:
        json.dump(facts, fp, ensure_ascii=False, indent=2)


EXTRA = ("skills.include_instructions=false", "skills.bundled.enabled=false",
         "features.skip_host_skill_discovery=true", "features.browser_use_external=false",
         "features.tool_suggest=false", 'developer_instructions=""', 'instructions=""', "notify=[]")
SETTINGS = (*_settings([]), *EXTRA)


def launch(home, cwd):
    # 仅对子进程隐藏用户配置和指令。登录仍由官方 CLI 自己读取。SDK 默认继承整个环境。
    hidden = [home / name for name in ("AGENTS.md", "AGENTS.override.md", "agents", "config.toml",
                                        "skills", "memories", "plugins")]
    hidden.append(Path.home() / ".agents")
    for parent in Path(cwd).parents:
        hidden.extend(parent / name for name in (".agents", "AGENTS.md", "AGENTS.override.md", ".git", ".codex"))
    hidden = [p for p in hidden if p != home]
    rules = " ".join(f"(subpath {json.dumps(str(p))})" for p in hidden)
    profile = f"(version 1)(allow default)(deny file-read* (with no-report) (with errno ENOENT) {rules})"
    args = ("/usr/bin/sandbox-exec", "-p", profile, _binary(),
            *(arg for s in SETTINGS for arg in ("-c", s)), "app-server", "--listen", "stdio://")
    return CodexConfig(cwd=cwd, launch_args_override=args, client_name="cue_compare")


def verify_config(client):
    cfg = client.call("config/read", {"includeLayers": False, "cwd": client.config.cwd})["config"]
    checks = {}
    for arg in SETTINGS:
        key, value = arg.split("=", 1)
        actual = cfg
        for part in key.split("."):
            actual = actual[part]
        require(json.dumps(actual) == json.dumps(json.loads(value)), key)
        checks[key] = actual
    require(not cfg.get("projects") and not cfg.get("model_instructions_file"), "用户配置")
    mcp = client.call("mcpServerStatus/list", {"limit": 1})
    require(mcp["data"] == [] and not mcp.get("nextCursor"), "MCP 状态")
    return checks


class TraceClient(_Client):
    """在 SDK 的请求和通知处取证，沿用产品的原始回执检查、事件过滤、截止与取消。"""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.policies = {}

    def call(self, method, params):
        result = super().call(method, params)
        if method == "thread/start":
            require(result["instructionSources"] == [] and not result["thread"].get("forkedFromId"),
                    "不允许外来指令或历史")
            policy = {k: result[k] for k in ("model", "modelProvider", "approvalPolicy",
                                              "instructionSources", "runtimeWorkspaceRoots")}
            policy.update(sandbox=result["sandbox"]["type"], network=result["sandbox"]["networkAccess"],
                          ephemeral=result["thread"]["ephemeral"], environments=result["thread"]["environments"])
            self.policies[result["thread"]["id"]] = policy
        return result

    def request(self, method, params, *, response_model):
        if method == "turn/start":
            row = self.row
            require(params["input"] == [{"type": "text", "text": prompt(row["case"])}]
                    and set(params) == {"threadId", "input", "environments", "model", "effort"}
                    and params["environments"] == [] and params["model"] == row["policy"]["model"]
                    and params["effort"] == row["effort"] and digest(params["threadId"]) == row["thread"],
                    "出站不符")
            require("inputHash" not in row, "禁止重发")
            row["inputHash"] = digest(params["input"][0]["text"])
        return super().request(method, params, response_model=response_model)

    def next_turn_notification(self, turn_id):
        event = super().next_turn_notification(turn_id)
        p = event.payload.params if isinstance(event.payload, UnknownNotification) else _data(event.payload)
        if "threadId" not in p and "params" in p:
            p = p["params"]
        row = self.row
        require(digest(p["threadId"]) == row["thread"]
                and p.get("turnId", (p.get("turn") or {}).get("id")) == turn_id, "通知归属")
        row["turn"] = digest(turn_id)
        if event.method in ("item/started", "item/completed"):
            row["items"].append([event.method, p["item"]["type"]])
        elif event.method == "turn/completed":
            row["status"] = p["turn"]["status"]
        elif event.method in ("model/rerouted", "error"):
            raise RuntimeError(event.method)
        return event


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 2)


def compare(client, home, approvals, fp):
    agent = Participant()
    agent.home, agent.servers, agent.client = home, [], client
    agent.items = _catalog(client)
    model, effort = agent.live_options("", "")
    require(model and effort == "low" and len(CASES) == 10, "固定模型和轮数")
    shared = None

    def once(arm, n, start):
        nonlocal shared
        fresh = arm == "background" or shared is None
        lane = agent._open(client, agent.version, model, effort, text_only=True) if fresh else shared
        if arm == "single":
            shared = lane
        lane.timeout = 35
        lane.usage = None
        client.row = row = dict(case=n, arm=arm, thread=digest(lane.thread), effort=effort,
                                fresh=fresh, policy=client.policies[lane.thread], items=[], readyMs=elapsed(start))
        log(fp, event="begin", case=n, arm=arm, at=datetime.now(timezone.utc).isoformat())
        def preview(text):
            if text:
                row.setdefault("firstMs", elapsed(start))
        try:
            answer = agent._run(lane, "text", prompt(n), None, threading.Event(), preview, lambda _: None)
            row.update(doneMs=elapsed(start), usage=lane.usage)
            require(not approvals and row.get("status") == "completed", "未确认完成")
            require(not list(Path(client.config.cwd).iterdir()), "工作目录非空")
            row["answer"] = answer if re.fullmatch(r"[执行暂缓取消未定甲乙丙无周一二三四五01234是否知|\s]{1,60}", answer) else "[格式异常]"
            row["correct"] = score(row["answer"], CASES[n - 1][2])
        except BaseException as exc:
            row.update(error=type(exc).__name__, doneMs=elapsed(start))
            raise
        finally:
            log(fp, event="result", **row)
        if arm == "background" or n == len(CASES):
            receipt = client.call("thread/unsubscribe", {"threadId": lane.thread})
            log(fp, event="release", thread=row["thread"], status=receipt["status"])
            require(receipt["status"] == "unsubscribed", "线程未回收")

    with ThreadPoolExecutor(max_workers=1) as pool:
        for n in range(1, len(CASES) + 1):
            for arm in (ARMS if n % 2 else ARMS[::-1]):
                start = time.monotonic()
                if arm == "background":
                    pool.submit(once, arm, n, start).result()
                else:
                    once(arm, n, start)


def live():
    OUT.mkdir(parents=True, exist_ok=True)
    require(not any((OUT / name).exists() for name in ("native.json", "trials.jsonl")), "已运行，禁止重发")
    env = _env()
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").resolve()
    approvals = []
    def deny(method, params):
        approvals.append(method)
        return _deny(method, params)

    with ExitStack() as stack:
        cwd = stack.enter_context(tempfile.TemporaryDirectory(dir=OUT))
        client = TraceClient(launch(home, cwd), approval_handler=deny)
        stack.callback(client.close)
        original = os.environ.copy()
        try:
            os.environ.clear()
            os.environ.update(env)
            client.start()
        finally:
            os.environ.clear()
            os.environ.update(original)
        client.initialize()
        require((_data(client.account_read()).get("account") or {}).get("type") == "chatgpt", "未登录")
        settings = verify_config(client)
        native_check(client)
        with (OUT / "trials.jsonl").open("x") as fp:
            log(fp, event="setup", at=datetime.now(timezone.utc).isoformat(), config=settings,
                account="chatgpt", mcpCount=0, prompts=[prompt(i) for i in range(1, 11)],
                gold=[case[2] for case in CASES])
            try:
                compare(client, home, approvals, fp)
            finally:
                log(fp, event="end", approvals=approvals, empty=not list(Path(cwd).iterdir()),
                    at=datetime.now(timezone.utc).isoformat())


def check_usage(usage, previous):
    # 单线程的 total 逐轮累加。不能把各轮的 total 再相加。
    last, total = usage["last"], usage["total"]
    require(last["inputTokens"] + last["outputTokens"] == last["totalTokens"]
            and 0 <= last["cachedInputTokens"] <= last["inputTokens"]
            and 0 <= last["reasoningOutputTokens"] <= last["outputTokens"], "用量组成")
    require(last == {k: v - previous.get(k, 0) for k, v in total.items()}, "用量差分")


def verify(events):
    setup, end = events[0], events[-1]
    settings = {k: json.loads(v) for k, v in (s.split("=", 1) for s in SETTINGS)}
    require(setup["event"] == "setup" and setup["account"] == "chatgpt" and setup["mcpCount"] == 0
            and setup["config"] == settings and end["event"] == "end" and end["approvals"] == []
            and end["empty"] is True, "隔离未确认")
    require(setup["prompts"] == [prompt(i) for i in range(1, 11)] and
            setup["gold"] == [c[2] for c in CASES], "题库变化")
    order = [(n, a) for n in range(1, 11) for a in (ARMS if n % 2 else ARMS[::-1])]
    for event in ("begin", "result"):
        require([(r["case"], r["arm"]) for r in events if r["event"] == event] == order, "轮次不全或重复")
    rows = [r for r in events if r["event"] == "result"]
    totals = {}
    policy = dict(model=rows[0]["policy"]["model"], modelProvider="openai", approvalPolicy="never",
                  instructionSources=[], runtimeWorkspaceRoots=[], sandbox="readOnly",
                  network=False, ephemeral=True, environments=[])
    require(len({r["turn"] for r in rows}) == len(rows), "重复轮次")
    for r in rows:
        n, thread = r["case"], r["thread"]
        require(r["policy"] == policy and r["effort"] == "low" and r["status"] == "completed"
                and "error" not in r and 0 <= r["readyMs"] <= r["firstMs"] <= r["doneMs"], "终态或权限")
        require(r["inputHash"] == digest(prompt(n)) and r["correct"] == score(r["answer"], CASES[n-1][2]),
                "入参或评分")
        require(["item/completed", "agentMessage"] in r["items"], "无最终正文")
        for kind, item in r["items"]:
            require(kind in ("item/started", "item/completed"), "非预期事件")
            _check_event_scope(kind, {"item": {"type": item}}, False)
        require((thread not in totals) == r["fresh"] == (r["arm"] == "background" or n == 1), "线程复用")
        check_usage(r["usage"], totals.get(thread, {}))
        totals[thread] = r["usage"]["total"]
    require(len({r["thread"] for r in rows if r["arm"] == "single"}) == 1, "单线程串线")
    releases = [r for r in events if r["event"] == "release"]
    require(len(releases) == len(totals) == 11
            and {r["thread"] for r in releases if r["status"] == "unsubscribed"} == set(totals), "退订")
    return rows


def metrics(rows):
    result = {}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        tokens = {key: sum(r["usage"]["last"][key] for r in group) for key in group[0]["usage"]["last"]}
        times = {k: dict(median=median(r[k] for r in group), maximum=max(r[k] for r in group))
                 for k in ("firstMs", "doneMs")}
        result[arm] = dict(completed=len(group), exact=sum(all(r["correct"]) for r in group),
                           fields=[sum(col) for col in zip(*(r["correct"] for r in group))],
                           uncached=tokens["inputTokens"] - tokens["cachedInputTokens"], **tokens, **times)
    pairs = {(r["case"], r["arm"]): r for r in rows}
    diffs = [pairs[n, "background"]["doneMs"] - pairs[n, "single"]["doneMs"] for n in range(1, 11)]
    result.update(backgroundSlower=sum(d > 0 for d in diffs), pairedMedianMs=median(diffs))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="真实推理，每臂十轮，禁止重复")
    if parser.parse_args().live:
        live()
    records = [json.loads(line) for line in (OUT / "trials.jsonl").read_text().splitlines()]
    print(json.dumps(metrics(verify(records)), indent=2))
