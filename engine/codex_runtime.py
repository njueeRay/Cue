"""Cue 与独立文本任务共用的运行环境、模型目录和原始线程隔离校验。"""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

_ENV = {"HOME", "TMPDIR", "PATH", "LANG", "CODEX_HOME", "HTTPS_PROXY", "https_proxy",
        "HTTP_PROXY", "http_proxy", "NO_PROXY", "SSL_CERT_FILE"}


def _env():
    env = {k: v for k, v in os.environ.items() if k in _ENV}
    # Finder normally has a much shorter PATH than an interactive shell.
    dirs = [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
            "/usr/bin", "/bin", env.get("PATH", "")]
    env["PATH"] = os.pathsep.join(dirs)
    return env


def _binary():
    return shutil.which("codex", path=_env()["PATH"])


def _mcp_names(home):
    # 空表会与用户配置合并。grep 仅返回可安全覆盖的表头前缀或未识别声明的标记。
    # CLI 用点分隔 -c 键，带点、转义等特殊名称不能当成普通名字拼接。
    config = home / "config.toml"
    failure = "无法确认 MCP 隔离"
    try:
        mode = config.stat().st_mode
    except FileNotFoundError:
        return []
    except OSError:
        raise RuntimeError(failure) from None
    if not stat.S_ISREG(mode):
        raise RuntimeError(failure)
    ws = "[ \t]*"
    root = r"""(mcp_servers|"mcp_servers"|'mcp_servers')"""
    key = r"[a-zA-Z0-9_-]+"
    name = f"""({key}|"{key}"|'{key}')"""
    # 未支持的父表、数组表、内联表或点键只匹配到根键分隔符，不取赋值内容。
    prefix = f"^(\ufeff)?{ws}"
    header = rf"{prefix}\[{ws}{root}{ws}\.{ws}{name}{ws}(\.|\])"
    # TOML 双引号键还允许用 Unicode 转义拼出根键，不能将其当作无 MCP 配置。
    escaped = "".join(rf"({c}|\\(u00|U000000)({ord(c):02x}|{ord(c):02X}))" for c in "mcp_servers")
    marker = rf'{prefix}(\[\[?{ws})?({root}|"{escaped}"){ws}(\.|\]|=|$)'
    try:
        scan = subprocess.run(["/usr/bin/grep", "-aEo", "-e", header, "-e", marker, str(config.absolute())],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=1, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(failure) from None
    if scan.returncode not in (0, 1):
        raise RuntimeError(failure)
    names = set()
    for line in scan.stdout.splitlines():
        match = re.fullmatch(header, line.decode("utf-8", errors="replace"))
        if not match:
            raise RuntimeError(failure)
        names.add(match.group(3).strip("'\""))
    return sorted(names)


def _catalog(rpc, cancel=None):
    result, seen = {}, set()
    cursor = None
    while True:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("已取消")
        page = rpc.call("model/list", {"modelProvider": "openai", "includeHidden": False,
                                       "cursor": cursor})
        if cancel is not None and cancel.is_set():
            raise RuntimeError("已取消")
        for row in page["data"]:
            if row.get("hidden") or "text" not in row.get("inputModalities", ["text"]):
                continue
            key = row.get("model") or row["id"]
            efforts = [e["reasoningEffort"] for e in row["supportedReasoningEfforts"]]
            name = row.get("displayName") or key
            if not all(isinstance(v, str) and v for v in (key, name, *efforts)):
                raise ValueError
            result[key] = dict(id=key, name=name, efforts=efforts, default=row.get("isDefault") is True)
            if row.get("defaultReasoningEffort") in efforts:
                result[key]["defaultEffort"] = row["defaultReasoningEffort"]
        cursor = page.get("nextCursor")
        if not cursor:
            return list(result.values())
        if cursor in seen or len(seen) >= 32:
            raise ValueError
        seen.add(cursor)


def _check_thread(start, model, cwd, home):
    """Check the effective session, reporting only the failing field, never its value."""
    if (not isinstance(start, dict) or not isinstance(model, str)
            or not model.strip() or start.get("model") != model):
        raise RuntimeError("Codex 返回的模型与所选模型不一致")
    thread = start.get("thread")
    if not isinstance(thread, dict) or thread.get("ephemeral") is not True:
        raise RuntimeError("Codex 未确认临时线程")
    if not isinstance(thread.get("id"), str) or not thread["id"].strip():
        raise RuntimeError("Codex 未提供有效线程标识")
    if thread.get("model") not in (None, model):
        raise RuntimeError("Codex 返回的模型与所选模型不一致")
    if start.get("modelProvider") != "openai" or thread.get("modelProvider") != "openai":
        raise RuntimeError("Codex 未确认 OpenAI 模型提供方")
    if start.get("approvalPolicy") != "never":
        raise RuntimeError("Codex 未确认禁用审批")
    sandbox = start.get("sandbox")
    if (not isinstance(sandbox, dict) or sandbox.get("type") != "readOnly"
            or sandbox.get("networkAccess") is not False):
        raise RuntimeError("Codex 未确认只读且无网络的工具沙箱")
    # 检查原始回包，不能用 SDK 反序列化时填入的默认值证明隔离。
    if start.get("runtimeWorkspaceRoots") != []:
        raise RuntimeError("Codex 未确认工程工作区根目录为空")
    if thread.get("environments", []) != []:
        raise RuntimeError("Codex 检测到未授权的线程环境")
    try:
        same = all(isinstance(path, str) and os.path.isabs(path) and os.path.samefile(path, cwd)
                   for path in (start.get("cwd"), thread.get("cwd")))
    except (OSError, ValueError):
        same = False
    if not same:
        raise RuntimeError("Codex 工作目录与临时目录不一致")

    # 0.177.4 still loads user-level instructions with a zero project budget.
    # Compare parent directories to handle macOS aliases without opening any files.
    sources = start.get("instructionSources")
    if not isinstance(sources, list):
        raise RuntimeError("Codex 未提供指令来源")
    for source in sources:
        if not isinstance(source, str):
            raise RuntimeError("Codex 未提供有效指令来源")
        path = Path(source)
        try:
            allowed = (path.is_absolute() and path.name in ("AGENTS.md", "AGENTS.override.md")
                       and path.parent.resolve() == home and path.resolve().parent == home)
        except (OSError, ValueError, RuntimeError):
            allowed = False
        if not allowed:
            raise RuntimeError("Codex 检测到全局配置目录以外的指令来源")
    return thread["id"]
