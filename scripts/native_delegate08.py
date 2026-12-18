"""C2 原生委派。默认只读离线核验，--live 仅供获批的全新十题实验，已有记录拒绝重发。"""
import argparse
from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
from queue import Queue, Empty
import re
import signal
from statistics import median
import tempfile
import time

from openai_codex.errors import JsonRpcError

from engine.codex_runtime import _binary, _check_thread, _catalog, _env
from engine.participant import _Client, _deny, _data, _check_event_scope
from scripts import delegate08 as baseline
from scripts.delegate08 import CASES, prompt, digest, score, require, elapsed, log

OUT = baseline.OUT.parent / "native-delegate"
TOTAL_SECONDS = 300
CASE_SECONDS = 50
COLLAB_TOOLS = ("spawnAgent", "wait")
BASE = ("只处理本轮合成文字。禁止访问文件、网络、命令、技能、记忆或任何外部工具。"
        "父代理只能使用原生 spawn_agent 与等待工具。子代理只做复盘，禁用任何工具和再次委派。")
TASK = ("请现在实际调用一次 spawn_agent 委派一个默认子代理，使用同一模型、low 推理，不 fork。"
        "将下面整段文字逐字作为 message 传给它，不增删。等待它完成，原样输出它返回的那一行。"
        "不要自行作答或解释，不发进度，不再调用其他工具。如果无法委派只回失败。\n\n")


def reference():
    events = read_log(baseline.OUT / "trials.jsonl")
    return [r for r in baseline.verify(events) if r["arm"] == "single"]


def settings(model):
    # V2 忽略 max_depth，保留原实验对 V2 的禁用。
    original = {k: json.loads(v) for k, v in (s.split("=", 1) for s in baseline.SETTINGS)}
    return original | {
        "agents.enabled": True, "features.multi_agent": True,
        "agents.max_depth": 1, "agents.max_concurrent_threads_per_session": 1,
        "agents.default_subagent_model": model, "agents.default_subagent_reasoning_effort": "low"}


def launch(home, cwd, model):
    cfg = baseline.launch(home, cwd)
    args = cfg.launch_args_override
    require(args[:2] == ("/usr/bin/sandbox-exec", "-p") and args[3] == _binary()
            and args[-3:] == ("app-server", "--listen", "stdio://"), "启动入口变化")
    pairs = tuple(x for k, v in settings(model).items() for x in ("-c", k + "=" + json.dumps(v)))
    cfg.launch_args_override = args[:4] + pairs + args[-3:]
    return cfg


def check_config(client, model):
    config = client.call("config/read", {"includeLayers": False, "cwd": client.config.cwd})["config"]
    for key, expected in settings(model).items():
        actual = config
        for part in key.split("."):
            actual = actual[part]
        require(json.dumps(actual) == json.dumps(expected), key)
    require(not config.get("projects") and not config.get("model_instructions_file"), "外部配置")
    mcp = client.call("mcpServerStatus/list", {"limit": 1})
    require(not mcp["data"] and not mcp.get("nextCursor"), "MCP")
    require(any(x["id"] == model and "low" in x["efforts"] for x in _catalog(client)), "模型不可用")


class Observer(_Client):
    """SDK 按 turn 路由前收集通知，子轮不是客户端提交的，不能只订阅父轮。"""
    def __init__(self, config):
        self.events = Queue()
        self.denied = []
        def decline(method, params):
            self.denied.append(method)
            self.events.put((time.monotonic(), "denied", {}))
            return _deny(method, params)
        super().__init__(config, approval_handler=decline)

    def _coerce_notification(self, method, params):
        self.events.put((time.monotonic(), method, params))
        return super()._coerce_notification(method, params)


def answer(s):
    if s is None:
        return None
    return s if re.fullmatch(r"[执行暂缓取消未定甲乙丙无周一二三四五01234是否知|\s]{1,60}", s) else "[格式异常]"


def metadata(t, cwd):
    source = t.get("source")
    spawn = source.get("subAgent", {}).get("thread_spawn", {}) if isinstance(source, dict) else {}
    parent = t.get("parentThreadId") or spawn.get("parent_thread_id")
    return dict(thread=digest(t["id"]), parent=digest(parent) if parent else None, depth=spawn.get("depth"),
                ephemeral=t.get("ephemeral"), cwd=t.get("cwd") == cwd, noPath=t.get("path") is None,
                environmentsEmpty=t.get("environments") == [], model=t.get("model"), provider=t.get("modelProvider"),
                effort=t.get("reasoningEffort"), cli=t.get("cliVersion"), keys=sorted(t))


def collab(item, n):
    msg = item.get("prompt") or ""
    return dict(tool=item["tool"], status=item["status"], call=digest(item["id"]),
                sender=digest(item["senderThreadId"]), receivers=list(map(digest, item["receiverThreadIds"])),
                promptHash=digest(msg), sameMaterial=prompt(n) in msg,
                model=item.get("model"), effort=item.get("reasoningEffort"),
                states={digest(k): dict(status=v["status"], message=answer(v.get("message")))
                        for k, v in item["agentsStates"].items()})


def trial(client, home, model, n, fp):
    cwd = client.config.cwd
    start = time.monotonic()
    opened = client.call("thread/start", dict(model=model, modelProvider="openai", cwd=cwd, ephemeral=True,
        approvalPolicy="never", sandbox="read-only", environments=[], runtimeWorkspaceRoots=[],
        selectedCapabilityRoots=[], dynamicTools=[], baseInstructions=BASE))
    parent = _check_thread(opened, model, cwd, home)
    require(opened["instructionSources"] == [] and not opened["thread"].get("forkedFromId"), "指令或历史")
    log(fp, event="open", **metadata(opened["thread"], cwd), readyMs=elapsed(start),
        policy={key: opened[key] for key in ("instructionSources", "runtimeWorkspaceRoots", "approvalPolicy")},
        sandbox=opened["sandbox"]["type"], network=opened["sandbox"]["networkAccess"])
    text = TASK + prompt(n)
    log(fp, event="request", inputHash=digest(text), materialHash=digest(prompt(n)))
    turn = client.call("turn/start", dict(threadId=parent, input=[dict(type="text", text=text)],
                                         environments=[], model=model, effort="low"))["turn"]["id"]
    log(fp, event="receipt", turn=digest(turn))
    child = observe_turn(client, parent, turn, start, n, fp)
    read_child(client, parent, child, n, fp)


def observe_turn(client, parent, turn, start, n, fp):
    cwd = client.config.cwd
    child = None
    spawns = 0
    started_activity = False
    seen = set()
    while True:
        try:
            at, method, p = client.events.get(timeout=max(0, CASE_SECONDS - (time.monotonic() - start)))
        except Empty:
            raise TimeoutError("turn") from None
        require(time.monotonic() - start < CASE_SECONDS, "单题截止")
        if method in ("denied", "error", "model/rerouted", "turn/failed"):
            raise RuntimeError(method)
        if method == "thread/started":
            meta = metadata(p["thread"], cwd)
            log(fp, event=method, **meta)
            require(meta["ephemeral"] is True and meta["cwd"] and meta["noPath"], "线程隔离")
            seen.add(meta["thread"])
            require(len(seen) <= 2, "多余线程")
            continue
        if not p or "threadId" not in p:
            continue
        tid = p["threadId"]
        if method.startswith(("item/", "turn/", "thread/tokenUsage/")):
            require(tid in (parent, child), "未知线程")
        stamp = dict(event=method, ms=round((at-start)*1000, 2), thread=digest(tid))
        turn_id = p.get("turnId") or (p.get("turn") or {}).get("id")
        if turn_id:
            stamp["turn"] = digest(turn_id)
        if method in ("item/started", "item/completed"):
            item = p["item"]
            kind = item["type"]
            stamp["item"] = kind
            if kind == "subAgentActivity":
                agent = item["agentThreadId"]
                log(fp, **stamp, kind=item["kind"], agent=digest(agent),
                    model=item.get("model"), effort=item.get("reasoningEffort"))
                require(tid == parent and agent != parent and child in (None, agent)
                        and item["kind"] in ("started", "completed"), "非预期子代理活动")
                if method == "item/started" and item["kind"] == "started":
                    require(not started_activity, "重复子代理活动")
                    started_activity = True
                child = agent
            elif kind == "collabAgentToolCall":
                log(fp, **stamp, **collab(item, n))
                require(tid == parent == item["senderThreadId"] and item["tool"] in COLLAB_TOOLS,
                        "委派边界")
                if item["tool"] == "spawnAgent":
                    if method == "item/started":
                        spawns += 1
                        require(spawns == 1, "重复派发")
                    else:
                        require(item["status"] == "completed" and (not child or item["receiverThreadIds"] == [child]), "派发失败")
                        child, = item["receiverThreadIds"]
            else:
                if kind == "agentMessage" and method == "item/completed":
                    stamp.update(answer=answer(item.get("text")), phase=item.get("phase"))
                log(fp, **stamp)
                _check_event_scope(method, p, False)
        elif method == "thread/tokenUsage/updated":
            log(fp, **stamp, usage=p["tokenUsage"])
        elif method == "item/agentMessage/delta" and p.get("delta", "").strip():
            log(fp, **stamp)
        elif method in ("turn/started", "turn/completed"):
            log(fp, **stamp, status=p["turn"]["status"])
            if method == "turn/completed":
                require(p["turn"]["status"] == "completed" and not p["turn"].get("error"), "非完成")
                for item in p["turn"].get("items", []):
                    if item["type"] == "subAgentActivity":
                        require(tid == parent and item["agentThreadId"] == child, "活动终态")
                    elif item["type"] == "collabAgentToolCall":
                        require(tid == parent and item["tool"] in COLLAB_TOOLS, "协作终态")
                    else:
                        _check_event_scope("item/completed", {"item": item}, False)
                if tid == parent:
                    require(turn_id == turn and child and child != parent, "无原生委派回执")
                    return child
        else:
            _check_event_scope(method, p, False)


def read_child(client, parent, child, n, fp):
    cwd = client.config.cwd
    t = client.call("thread/read", {"threadId": child, "includeTurns": False})["thread"]
    meta = metadata(t, cwd)
    preview = t.get("preview") or ""
    log(fp, event="thread/read", **meta, previewHash=digest(preview), previewChars=len(preview),
        previewMatches=preview == prompt(n))
    require(t["id"] == child and meta["ephemeral"] is True and meta["cwd"] and meta["noPath"]
            and meta["parent"] == digest(parent) and meta["depth"] == 1 and meta["environmentsEmpty"],
            "子线程隔离")
    # 仅尝试读本次临时线程的合成输入摘要，不恢复线程或追加消息。
    try:
        turns = client.call("thread/read", {"threadId": child, "includeTurns": True})["thread"]["turns"]
    except JsonRpcError as exc:
        log(fp, event="child/history", code=exc.code)
    else:
        texts = [c["text"] for row in turns for it in row["items"] if it["type"] == "userMessage"
                 for c in it["content"] if c["type"] == "text"]
        log(fp, event="child/history", turns=len(turns), inputHashes=list(map(digest, texts)))


def run_one(n, model):
    env = _env()
    home = Path(env.get("CODEX_HOME") or Path.home()/".codex").resolve()
    with tempfile.TemporaryDirectory(dir=OUT) as cwd:
        client = Observer(launch(home, cwd, model))
        try:
            original = os.environ.copy()
            try:
                os.environ.clear()
                os.environ.update(env)
                client.start()
            finally:
                os.environ.clear()
                os.environ.update(original)
            client.initialize()
            require((_data(client.account_read()).get("account") or {}).get("type") == "chatgpt", "登录")
            check_config(client, model)
            fp = (OUT / f"{n:02}.jsonl").open("x")
        except BaseException:
            client.close()
            raise
        with fp:
            try:
                log(fp, event="setup", case=n, at=datetime.now(timezone.utc).isoformat(), sdk=version("openai-codex"),
                    config=settings(model), mcpCount=0, model=model)
                trial(client, home, model, n, fp)
            except BaseException as exc:
                log(fp, event="stop", error=type(exc).__name__)
                raise
            finally:
                client.close()
                empty = not list(Path(cwd).iterdir())
                log(fp, event="end", approvals=client.denied, empty=empty, at=datetime.now(timezone.utc).isoformat())
                require(empty and not client.denied, "目录或审批异常")


def live():
    def timeout(*_):
        raise TimeoutError("总截止")
    OUT.mkdir(exist_ok=True, parents=True)
    require(not any(OUT.glob("*.jsonl")), "已有实验记录，禁止重发")
    previous = signal.signal(signal.SIGALRM, timeout)
    signal.alarm(TOTAL_SECONDS)
    try:
        for r in reference():
            n = r["case"]
            run_one(n, r["policy"]["model"])
            verify_trial(read_log(OUT / f"{n:02}.jsonl"), r)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def read_log(file):
    return [json.loads(line) for line in file.read_text().splitlines()]


def one(rows, event):
    found = [r for r in rows if r["event"] == event]
    require(len(found) == 1, f"{event} 缺失或重复")
    return found[0]


def tokens(rows):
    # 一次父 turn 可多次请求模型。按线程逐笔校验增量，只取最终累计值。
    total = {}
    for r in rows:
        if r["event"] == "thread/tokenUsage/updated":
            baseline.check_usage(r["usage"], total)
            total = r["usage"]["total"]
    return total or None


def add_tokens(*counts):
    if any(c is None for c in counts):
        return None
    require(all(c.keys() == counts[0].keys() for c in counts), "用量字段不一致")
    return {k: sum(c[k] for c in counts) for k in counts[0]}


def lane(rows, tid):
    events = [r for r in rows if r.get("thread") == tid and "ms" in r]
    begin, end = one(events, "turn/started"), one(events, "turn/completed")
    require(begin["status"] == "inProgress" and end["status"] == "completed" and
            all(r.get("turn") == begin["turn"] and begin["ms"] <= r["ms"] <= end["ms"]
                for r in events), "轮次归属或终态")
    answers = [r for r in events if r.get("item") == "agentMessage" and r["event"] == "item/completed"]
    require(len(answers) == 1 and answers[0]["phase"] == "final_answer"
            and answers[0]["answer"] not in (None, "[格式异常]"), "答案无法比对")
    first = next((r["ms"] for r in events if r["event"] == "item/agentMessage/delta"), answers[0]["ms"])
    require(begin["ms"] <= first <= answers[0]["ms"] <= end["ms"], "正文时序")
    return dict(thread=tid, turn=begin["turn"], startMs=begin["ms"], firstMs=first, doneMs=end["ms"],
                answer=answers[0]["answer"], usage=tokens(events))


def verify_trial(rows, ref):
    n, model = ref["case"], ref["policy"]["model"]
    setup, end = one(rows, "setup"), one(rows, "end")
    require(rows[0] == setup and rows[-1] == end and not any(r["event"] == "stop" for r in rows)
            and setup["case"] == n and setup["model"] == model and setup["mcpCount"] == 0
            and json.dumps(setup["config"], sort_keys=True) == json.dumps(settings(model), sort_keys=True)
            and end["empty"] is True and end["approvals"] == [],
            "实验隔离或终态")
    request = one(rows, "request")
    require(request["inputHash"] == digest(TASK + prompt(n))
            and request["materialHash"] == ref["inputHash"] == digest(prompt(n)), "材料")
    opened, read = one(rows, "open"), one(rows, "thread/read")
    parent, child = opened["thread"], read["thread"]
    require(opened["policy"] == dict(instructionSources=[], runtimeWorkspaceRoots=[], approvalPolicy="never")
            and opened["sandbox"] == "readOnly" and opened["network"] is False
            and opened["parent"] is None, "父线程权限")
    require(parent != child and read["parent"] == parent and read["depth"] == 1
            and read["effort"] == ref["effort"], "子线程关系或推理档位")
    for r in rows:
        if "thread" in r:
            require(r["thread"] in (parent, child), "额外线程")
        if r["event"] in ("open", "thread/read", "thread/started"):
            require(r["ephemeral"] is True and r["noPath"] is True and r["cwd"] is True
                    and r["environmentsEmpty"] is True and r["provider"] == "openai"
                    and r["model"] == model, "线程元数据")
        if r["event"] not in ("item/started", "item/completed"):
            continue
        if r["item"] == "subAgentActivity":
            require(r["thread"] == parent and r["agent"] == child, "活动归属")
        elif r["item"] == "collabAgentToolCall":
            require(r["thread"] == r["sender"] == parent and r["tool"] in COLLAB_TOOLS
                    and r["receivers"] in ([], [child]) and set(r["states"]) <= {child}
                    and r["status"] == ("completed" if r["event"] == "item/completed" else "inProgress"),
                    "协作工具越界")
        else:
            _check_event_scope(r["event"], {"item": {"type": r["item"]}}, False)
    activities = [r for r in rows if r.get("item") == "subAgentActivity" and r["event"] == "item/completed"]
    announced = [r["kind"] for r in rows if r.get("item") == "subAgentActivity" and r["event"] == "item/started"]
    require(announced == [r["kind"] for r in activities] == ["started", "completed"]
            and activities[0]["model"] == model and activities[0]["effort"] == "low", "委派证据")
    calls = [r for r in rows if r.get("item") == "collabAgentToolCall"]
    starts = [(r["call"], r["tool"]) for r in calls if r["event"] == "item/started"]
    finishes = [(r["call"], r["tool"]) for r in calls if r["event"] == "item/completed"]
    require(starts and starts == finishes and len(starts) == len(set(starts))
            and sum(tool == "spawnAgent" for _, tool in starts) <= 1, "协作开始与完成不符")
    outer, inner = lane(rows, parent), lane(rows, child)
    require(outer["turn"] == one(rows, "receipt")["turn"] != inner["turn"]
            and opened["readyMs"] <= outer["startMs"] <= inner["startMs"] < inner["doneMs"] <= outer["doneMs"],
            "父子时序")
    require(outer["answer"] == inner["answer"], "未原样回传")
    history = next((r for r in rows if r["event"] == "child/history"), {})
    if history.get("inputHashes"):
        require(history["inputHashes"] == [ref["inputHash"]], "子线程材料不一致")
    return dict(case=n, parent=outer, child=inner, collab=[tool for _, tool in finishes],
                childInputVerified=history.get("inputHashes") == [ref["inputHash"]]
                or read.get("previewHash") == ref["inputHash"],
                usage=add_tokens(outer["usage"], inner["usage"]), correct=score(outer["answer"], CASES[n-1][2]),
                single={k: ref[k] for k in ("firstMs", "doneMs", "answer", "correct")} | {"usage": ref["usage"]["last"]})


def report():
    refs = {r["case"]: r for r in reference()}
    completed, stopped = {}, []
    for file in sorted(OUT.glob("*.jsonl")):
        rows = read_log(file)
        setup = one(rows, "setup")
        n = setup["case"]
        require(n in refs, "题号")
        if any(r["event"] == "stop" for r in rows):
            end = one(rows, "end")
            require(end["empty"] is True and end["approvals"] == [] and not any(
                r["event"] == "turn/completed" for r in rows), "检查中止记录")
            stopped.append(dict(case=n, file=file.name, at=setup["at"], error=one(rows, "stop")["error"],
                                lastItem=rows[-3].get("item"), observedUsage=tokens(rows)))
            continue
        require(n not in completed, "重复完成")
        completed[n] = verify_trial(rows, refs[n])
    require(completed.keys() == refs.keys(), "十题未完成")
    trials = [completed[n] for n in refs]
    for key in ("thread", "turn"):
        require(len({r[role][key] for r in trials for role in ("parent", "child")}) == 2 * len(CASES), "重复标识")
    def stats(role):
        group = [r if role == "native" else r["single"] for r in trials]
        times = [r["parent"] if role == "native" else r["single"] for r in trials]
        return dict(exact=sum(all(r["correct"]) for r in group),
                    fields=[sum(col) for col in zip(*(r["correct"] for r in group))],
                    usage=add_tokens(*(r["usage"] for r in group)),
                    **{k: dict(p50=median(r[k] for r in times), p95=max(r[k] for r in times))
                       for k in ("firstMs", "doneMs")})
    diffs = [r["parent"]["doneMs"] - r["single"]["doneMs"] for r in trials]
    return dict(stopped=stopped, single=stats("single"), native=stats("native"), pairedMedianMs=median(diffs),
                nativeSlower=sum(d > 0 for d in diffs), parentUsage=add_tokens(*(r["parent"]["usage"] for r in trials)),
                childUsage=add_tokens(*(r["child"]["usage"] for r in trials)), trials=trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    if parser.parse_args().live:
        live()
    print(json.dumps(report(), ensure_ascii=False, indent=2))
