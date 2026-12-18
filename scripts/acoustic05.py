"""Cue 0.5 离线声学回放。项目根目录执行 .venv/bin/python -B -m scripts.acoustic05。"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unicodedata
import wave

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build/acoustic052"
OUT = ROOT / "output/v052"
NATIVE = ROOT / "build/audio-test"
SOURCE = ROOT / "scripts/scenarios05.py"
FRAME = 3200  # 100 ms，16 kHz mono PCM16LE
FIELDS = ("group", "id", "context", "question", "heard", "pcm", "tailMs")


def corpus():
    # 只读两张题表，避免启动现场编排及其依赖。
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    tables = {s.targets[0].id: ast.literal_eval(s.value) for s in tree.body
              if isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name)
              and s.targets[0].id in ("MEETING", "INTERVIEW")}
    for key, label in (("MEETING", "会议"), ("INTERVIEW", "面试")):
        rows = tables[key]
        if len(rows) != 20 or len({r[0] for r in rows}) != 20:
            raise ValueError(f"{key} 应为 20 个不同话题")
        for i, (topic, lead, first, follow, correction) in enumerate(rows, 1):
            yield dict(group=label, id=f"{key.lower()}-{i:02}", topic=topic,
                       context=lead, question=first, follow=follow, correction=correction)


def publish(path, data):
    temp = path.with_name(path.name + f".{os.getpid()}.tmp")
    temp.write_bytes(data)
    temp.replace(path)


def save(name, obj):
    publish(OUT / name, (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode())


def elapsed(start):
    return round((monotonic() - start) * 1000, 3)


def audio(text, channel):
    import numpy as np

    start = monotonic()
    with TemporaryDirectory(dir=BUILD) as work:
        subprocess.run(["/usr/bin/say", "-v", "Tingting", "-o", "voice.aiff", text],
                       cwd=work, check=True, timeout=20)
        subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@48000",
                        "-c", "1", "voice.aiff", "voice.wav"], cwd=work, check=True, timeout=20)
        with wave.open(str(Path(work) / "voice.wav")) as f:
            if f.getparams()[:3] != (1, 2, 48000):
                raise ValueError("合成源格式异常")
            signal = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype("<f4") / 32768
    tts_ms = elapsed(start)
    start = monotonic()
    # 避免转换器舍弃最后不足一帧的语音。只走 tests/audio.m 的文件回放分支。
    src = np.pad(signal, (0, 48000))
    raw = subprocess.run([str(NATIVE), "--" + channel], input=src.tobytes(),
                         stdout=subprocess.PIPE, check=True, timeout=15).stdout
    if len(raw) % FRAME or abs(len(raw) / 32000 - len(src) / 48000) > .11:
        raise ValueError("原生转换后分帧或时长异常")
    windows = np.frombuffer(raw, dtype="<i2").reshape(-1, 320)
    voiced = np.flatnonzero(windows.std(axis=1) >= 150)
    if not voiced.size:
        raise ValueError("转换后无有声窗")
    end = (int(voiced[-1]) + 1) * 640
    # 只在句首补 0–80 ms，使 WK 能整帧回放，尾音之后恰为 1 秒全零。
    pad = -end % FRAME
    pcm = bytes(pad) + raw[:end] + bytes(32000)
    return pcm, dict(tts_ms=tts_ms, convert_ms=elapsed(start), prefix_ms=pad // 32,
                     tailMs=(pad + end) // 32, duration_ms=len(pcm) // 32)


def recognize(pcm, channel, tail_ms):
    from engine.asr import WhisperASR

    ready, done = Event(), Event()
    errors, segments = [], []

    def status(state, message):
        if state in ("warning", "error"):
            errors.append(message)
        if state in ("ready", "error"):
            ready.set()
        if state == "finished":
            done.set()

    def text(lane, value, interval):
        segments.append(dict(channel=lane, text=value, at_ms=elapsed(start_feed)))

    start = monotonic()
    asr = WhisperASR(text, status, language="zh", timed=True)
    try:
        if not ready.wait(45) or errors:
            raise RuntimeError(errors or "ASR 加载超时")
        ready_ms = elapsed(start)
        start_feed = monotonic()
        for offset in range(0, len(pcm), FRAME):
            asr.feed(channel, pcm[offset:offset+FRAME])
            if offset + FRAME == tail_ms * 32:
                tail_sent = elapsed(start_feed)
        asr.finish()
        if not done.wait(30) or errors:
            raise RuntimeError(errors or "ASR 排空超时")
        drain_ms = elapsed(start_feed)
    finally:
        asr.close()
    if any(s["channel"] != channel for s in segments):
        raise ValueError("识别来源不符")
    final_ms = segments[-1]["at_ms"] if segments else None
    return dict(heard="".join(s["text"] for s in segments), segments=segments, ready_ms=ready_ms,
                tail_sent_ms=tail_sent, final_ms=final_ms, drain_ms=drain_ms,
                tail_to_final_proxy_ms=round(final_ms - tail_sent, 3) if segments else None)


def evaluate(item, channel="system"):
    pcm, timing = audio(item["question"], channel)
    path = BUILD / (item["id"] + ".pcm")
    publish(path, pcm)
    result = recognize(path.read_bytes(), channel, timing["tailMs"])
    row = dict(**item, **timing, **result, channel=channel, pcm=str(path.relative_to(ROOT)),
               sha256=hashlib.sha256(pcm).hexdigest())
    print(row["id"], row["question"], "→", repr(row["heard"]), row["final_ms"], flush=True)
    return row


def prepare():
    BUILD.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    os.environ.update(HOME=str(BUILD), TMPDIR=str(BUILD), HF_HUB_OFFLINE="1",
                      OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", VECLIB_MAXIMUM_THREADS="1")
    os.environ.pop("CUE_MODEL_DIR", None)
    sys.path.insert(0, str(ROOT))


def extra_phrases(cases):
    quant = next(c for c in cases if c["topic"] == "模型量化")
    return [
        ("quant-follow", "system", quant["follow"]),
        ("quant-colleague", "mic", "量化是同事做的。"),
        ("quant-self", "mic", "量化是我做的。"),
        ("quant-correction", "mic", quant["correction"]),
        ("quant-withdraw", "mic", "刚才关于量化分工的说法我收回。"),
        ("number-correction", "system", next(c["correction"] for c in cases if c["topic"] == "性能指标")),
        ("date-correction", "system", "刚才说的周五交货我收回，以周一为准。"),
        ("no-guarantee", "system", next(c["correction"] for c in cases if c["topic"] == "客服")),
    ]


def run():
    if not NATIVE.is_file():
        raise FileNotFoundError(NATIVE)
    cases = list(corpus())
    rows = [evaluate({k: c[k] for k in ("group", "id", "topic", "context", "question")})
            for c in cases]
    if list(corpus()) != cases:
        raise RuntimeError("运行中题表变化，停止发布")
    verify(rows, cases)
    save("acoustic-prompts.json", prompts(rows))
    print("acoustic-prompts.json ready", flush=True)
    checks = [evaluate(dict(id=key, group="关键话术", question=phrase), lane)
              for key, lane, phrase in extra_phrases(cases)]
    return rows, checks


def prompts(rows):
    return [{k: r[k] for k in FIELDS} for r in rows]


def verify(rows, cases, checks=None):
    import numpy as np

    for row, case in zip(rows, cases, strict=True):
        if any(row[k] != case[k] for k in ("group", "id", "topic", "context", "question")):
            raise ValueError(f"题表已变更 {case['id']}")
        if row["channel"] != "system":
            raise ValueError("第一问应使用系统音轨")
    if checks is not None:
        keys = [(r["id"], r["channel"], r["question"]) for r in checks]
        if keys != extra_phrases(cases):
            raise ValueError("追加话术与原文不一致")
    for r in rows + (checks or []):
        path = BUILD / (r["id"] + ".pcm")
        pcm = path.read_bytes()
        tail = r["tailMs"]
        if (str(path.relative_to(ROOT)) != r["pcm"] or hashlib.sha256(pcm).hexdigest() != r["sha256"]
                or type(tail) is not int or tail <= 0 or tail % 100
                or len(pcm) != r["duration_ms"] * 32 or r["duration_ms"] != tail + 1000
                or pcm[-32000:] != bytes(32000)
                or np.frombuffer(pcm[-32640:-32000], dtype="<i2").std() < 150
                or r["heard"] != "".join(s["text"] for s in r["segments"])):
            raise ValueError(f"PCM、尾音或转写校验失败 {r['id']}")


def normalize(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def distance(ref, heard):
    prev = list(range(len(heard) + 1))
    for i, a in enumerate(ref, 1):
        row = [i]
        for j, b in enumerate(heard, 1):
            row.append(min(row[-1] + 1, prev[j] + 1, prev[j-1] + (a != b)))
        prev = row
    return prev[-1]


def percentiles(rows, key):
    values = sorted(r[key] for r in rows if r[key] is not None)
    return dict(n=len(values), **{f"p{p}": values[math.ceil(len(values)*p/100)-1]
                                 for p in (50, 95) if values})


def stats(rows):
    refs = [normalize(r["question"]) for r in rows]
    edits = [distance(ref, normalize(r["heard"])) for ref, r in zip(refs, rows)]
    chars = sum(map(len, refs))
    return dict(n=len(rows), nonempty=sum(bool(r["heard"]) for r in rows),
                raw_exact=sum(r["heard"] == r["question"] for r in rows),
                normalized_exact=edits.count(0), edits=sum(edits), ref_chars=chars,
                cer=round(sum(edits)/chars, 6),
                mismatches=[r["id"] for r, d in zip(rows, edits) if d],
                final_ms=percentiles(rows, "final_ms"),
                tail_to_final_proxy_ms=percentiles(rows, "tail_to_final_proxy_ms"))


def report(rows, checks):
    verify(rows, list(corpus()), checks)
    if json.loads((OUT / "acoustic-prompts.json").read_bytes()) != prompts(rows):
        raise ValueError("供 WK 读取的数组与实测记录不一致")
    groups = {label: stats([r for r in rows if r["group"] == label]) for label in ("会议", "面试")}
    groups["首问合计"] = stats(rows)
    groups["关键话术"] = stats(checks)
    summary = dict(
        reported_at=datetime.now(timezone.utc).isoformat(),
        scope="非实时，逐条独立合成，按 100 ms 帧连续送入本地 ASR。铺垫只作原文，未混入首问。"
              "未开启设备、WK 或 Codex。文本匹配与耗时均为代理指标，不能判定现场延迟或回答质量。",
        pipeline="say Tingting → afconvert 48 kHz → Float32 → build/audio-test --system / --mic"
                 " → MCPCMConverter → engine.asr.WhisperASR(zh, timed=True)，项目内 SenseVoice",
        format="裸 PCM16LE，16000 Hz 单声道。tailMs 为最后一个标准差 ≥150 的 20 ms 窗末端。"
               "首部补齐到 100 ms 帧，已含于 tailMs，尾随 1000 ms 全零。",
        timing="单调时钟毫秒。ready_ms 从创建 ASR 到 ready。其后以开始送帧为零点，"
               "tail_sent_ms 为送完尾音帧，final_ms 为最后转写回调，drain_ms 为排空。"
               "tail_to_final_proxy_ms 为 final_ms 减 tail_sent_ms，跳过实际播放等待。"
               "最近秩分位数只含有回调的样本，分组包含首题。全进程仅第一条首次加载模型。",
        scoring="原样拼接回调。归一化为 NFKC、忽略大小写、仅保留字母数字和汉字。"
                "CER 为归一化字符编辑距离总和除以参考字符总数，未换算中文数字或同音字。",
        inputs="output/v052/acoustic-prompts.json", evidence="output/v052/acoustic-tracks.json",
        command="env -i PATH=/usr/bin:/bin LANG=en_US.UTF-8 /usr/bin/nice -n 15 .venv/bin/python -B -m scripts.acoustic05",
        groups=groups, cold={k: rows[0][k] for k in ("id", "ready_ms", "final_ms", "tail_to_final_proxy_ms")},
        warm_questions=stats(rows[1:]),
        differences=[dict(id=r["id"], question=r["question"], heard=r["heard"],
                          edits=distance(normalize(r["question"]), normalize(r["heard"])))
                     for r in rows + checks if r["question"] != r["heard"]])
    save("acoustic.json", summary)
    print(json.dumps(groups, ensure_ascii=False))
    return int(any(not r["heard"] for r in rows + checks))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summarize", action="store_true", help="仅校验已生成的 PCM 和记录，重算统计")
    args = parser.parse_args()
    prepare()
    if args.summarize:
        data = json.loads((OUT / "acoustic-tracks.json").read_bytes())
        rows, checks = data["questions"], data["checks"]
    else:
        rows, checks = run()
        save("acoustic-tracks.json", dict(questions=rows, checks=checks))
    return report(rows, checks)


if __name__ == "__main__":
    sys.exit(main())
