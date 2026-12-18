"""在项目根执行 .venv/bin/python -B -m scripts.asr061 [--compare]。只处理合成音频。"""
import argparse
from hashlib import sha256
import importlib.util
import json
from math import ceil
import os
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory, mkdtemp
from threading import Event
from time import perf_counter
import wave

import numpy as np

from engine import asr
from scripts import acoustic05, prepare_asr


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/v061/asr"
BASE = ROOT / "output/v061/base/engine/asr.py"
BASE_HASH = "77aef10fcdbea29263147317ecc6e049733556c272603b124cb35abe7c60d936"
# 新句全部按原文合成。以单独分组观察术语、否定、数字与短答。
FRESH = (
    "请列出增量备份和全量备份的区别。", "跨境结算按照哪一天的汇率？",
    "这批订单还没出库，请先别确认收货。", "货款已经到账了吗？",
    "接口超时以后需要做幂等校验吗？", "怎么判断是缓存击穿还是缓存穿透？",
    "如何限制并发请求的数量？", "数据库迁移前要校验哪些字段？",
    "我负责排查，修复是同事完成的。", "下一步要核对的是原始凭证。",
    "请把周四的评审移到下周二。", "截止日期没有提前。",
    "这笔运费由谁承担？", "只退了三笔，剩下的还在审核。",
    "还没定。", "暂时不用。",
)
NARRATIVES = (
    "来访人员的名单刚刚发给前台，下午还要准备投影仪和无线话筒，需要帮忙的同事可以先联系会务组。",
    "项目上线之后我们每周看一次转化率和留存率，如果发现某个渠道的数据异常，应该先从哪里排查？",
    "列车到站以后请先到服务台领取材料，走出车站以后向左转，穿过广场就能看到接驳车的站牌。",
    "这次验收有两项内容还没有完成，第一项是核实接口调用的频率，第二项是检查日志保存的时间。",
    "我们从来没有承诺在月底之前交付所有设备，我当时说的是先发一批样机，剩下的要等到下个月。",
    "项目经理建议把每周的评审改到星期二上午，产品和研发的同事都可以参加，测试组那边能协调吗？",
    "我们先讨论一下怎么给新用户推荐内容，如果他们之前没有填写过兴趣偏好，也没有收藏和浏览记录呢？",
    "假如让你重新设计一次这个订单系统，你会保留哪些功能，又会怎样降低维护成本和出错的概率？",
    "加了缓存以后读取速度确实快了一些，可是库存更新的时候偶尔会出现延迟，你是怎样处理这个问题的？",
    "现场发言需要有人做记录，会后还要把讨论过的问题整理成清单，今天可以由哪位同事负责这件事？",
    "这段经历跟你刚才介绍的工作内容有一些重合，我想再确认一下，哪些工作是由你独立完成的？",
    "如果接口返回了错误的状态码，客户端应该先显示提示信息，还是等待几秒以后再尝试发送同一个请求？",
)


def synthesize(text, rate):
    with TemporaryDirectory(dir=OUT) as tmp:
        path = Path(tmp) / "voice.wav"
        subprocess.run(["/usr/bin/say", "-v", "Tingting", "-r", str(rate), "-o", str(path),
                        "--file-format=WAVE", "--data-format=LEI16@16000", text],
                       check=True, timeout=20)
        with wave.open(str(path)) as src:
            if src.getparams()[:3] != (1, 2, 16000):
                raise ValueError("合成源格式异常")
            return src.readframes(src.getnframes()) + bytes(32000)


def cases():
    # 复用冻结的 48 条 PCM，跳过历史转写与上下文。核验路径、摘要和分组。
    tracks = json.loads((ROOT / "output/v052/acoustic-tracks.json").read_bytes())
    questions = list(acoustic05.corpus())
    keys = [(q["id"], "system", q["question"]) for q in questions]
    keys += acoustic05.extra_phrases(questions)
    rng = np.random.default_rng(61)
    bodies = []
    for row, (key, lane, ref) in zip(tracks["questions"] + tracks["checks"], keys, strict=True):
        pcm = (ROOT / "build/acoustic052" / (key + ".pcm")).read_bytes()
        if (sha256(pcm).hexdigest() != row["sha256"] or key != row["id"]
                or pcm[row["tailMs"] * 32:] != bytes(32000)):
            raise ValueError(f"合成音轨校验失败 {key}")
        body = pcm[:-32000]
        if len(bodies) == len(questions):
            yield "checks", key, lane, body, ref
            continue
        bodies.append((body, ref))
        yield "manual", key, lane, body, ref
        yield "auto", key, lane, pcm, ref
        # 降低电平，叠加白噪声、偏置和随机前导，仍保持同一句完整。
        samples = np.frombuffer(pcm, dtype="<i2")
        scaled = .25 * samples + rng.normal(400, 40, samples.size)
        noise = bytes(640 * int(rng.integers(1, 11))) + scaled.astype("<i2").tobytes()
        yield "noise", key, lane, noise, ref
    # 循环取连续六句，固定四档停顿，覆盖 9 秒上限前后。所有组合都计分。
    for i in range(len(bodies)):
        parts = (bodies * 2)[i:i + 6]
        gap = bytes((180 + 40 * (i % 4)) * 32)
        yield ("long", str(i), "system", gap.join(p for p, _ in parts) + bytes(32000),
               "".join(t for _, t in parts))
    for i, text in enumerate(FRESH):
        yield "fresh", str(i), ("mic", "system")[i % 2], synthesize(text, (165, 205)[i % 2]), text
    for i, text in enumerate(NARRATIVES):
        yield "narrative", str(i), "system", synthesize(text, (165, 205)[i % 2]), text


def recognize(module, lane, pcm):
    ready = Event()
    states, segments = [], []

    def status(name, message):
        states.append(name)
        if name in ("ready", "error"):
            ready.set()

    def heard(channel, text, span):
        segments.append(dict(channel=channel, text=text,
                             span_ms=[round((t - 100) * 1000, 3) for t in span]))

    options = {"mask_padding": True} if module is asr else {}
    worker = module.WhisperASR(heard, status, timed=True, **options)
    try:
        if not ready.wait(10) or states != ["loading", "ready"]:
            raise RuntimeError(states)
        start = perf_counter()
        for offset in range(0, len(pcm), 3200):
            block = pcm[offset:offset + 3200]
            worker._channels[lane].received_at = 100 + (offset + len(block)) / 32000
            worker.feed(lane, block)
        worker.finish()
        worker._worker.join(30)
        elapsed = (perf_counter() - start) * 1000
        if worker._worker.is_alive() or states != ["loading", "ready", "finished"]:
            raise RuntimeError(states)
        if any(s["channel"] != lane for s in segments):
            raise ValueError("识别来源不符")
        return dict(segments=segments, elapsed_ms=round(elapsed, 3))
    finally:
        worker.close()


def score(ref, result):
    # 编辑距离相同时取最少删除数，避免把同音替换、等价数字格式误计成多次漏字。
    truth = acoustic05.normalize(ref)
    text = acoustic05.normalize("".join(s["text"] for s in result["segments"]))
    prev = [(j, 0) for j in range(len(text) + 1)]
    for i, a in enumerate(truth, 1):
        row = [(i, i)]
        for j, b in enumerate(text, 1):
            row.append(min((prev[j-1][0] + (a != b), prev[j-1][1]),
                           (prev[j][0] + 1, prev[j][1] + 1),
                           (row[-1][0] + 1, row[-1][1])))
        prev = row
    return dict(**result, edits=prev[-1][0], deletions=prev[-1][1], chars=len(truth))


def summary(rows):
    n = len(rows)
    chars = sum(r["chars"] for r in rows)
    edits = sum(r["edits"] for r in rows)
    times = sorted(r["elapsed_ms"] for r in rows)
    return dict(n=n, exact=sum(r["edits"] == 0 for r in rows), empty=sum(not r["segments"] for r in rows),
                chars=chars, edits=edits, cer=round(edits / chars, 6),
                deletions=sum(r["deletions"] for r in rows),
                median_ms=round(median(times), 3), p95_ms=times[ceil(n * .95) - 1])


def baseline():
    if sha256(BASE.read_bytes()).hexdigest() != BASE_HASH:
        raise ValueError("0.6 基线与审查前快照不一致")
    spec = importlib.util.spec_from_file_location("asr060", BASE)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    return old


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare", action="store_true", help="交替对照本轮审查前的引擎快照")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    run = Path(mkdtemp(dir=OUT, prefix="run-"))
    print(run, flush=True)
    os.environ.pop("CUE_MODEL_DIR", None)
    os.environ.update(HF_HUB_OFFLINE="1", HOME=str(run), TMPDIR=str(run))
    for name, digest in prepare_asr.FILES.items():
        if not prepare_asr.valid(asr._SENSE_DIR / name, digest):
            raise ValueError("缺少本地 SenseVoice 或校验失败")
    engines = {"after": asr}
    if args.compare:
        engines["before"] = baseline()
    sources = {k: sha256(Path(v.__file__).read_bytes()).hexdigest() for k, v in engines.items()}
    start = perf_counter()
    model = asr._load_sense_voice("zh")  # 仅加载一次项目内模型，无 Whisper/下载回退。
    cold = round(1000 * (perf_counter() - start), 3)
    for module in engines.values():
        module._model = ((module._SENSE, "zh"), module._SENSE, model)
    rows = []
    with (run / "tracks.jsonl").open("x", encoding="utf8") as f:
        for i, (group, key, lane, pcm, ref) in enumerate(cases()):
            order = list(engines)[::(-1 if i % 2 else 1)]
            actual = {k: recognize(engines[k], lane, pcm) for k in order}
            row = dict(group=group, id=key, lane=lane, reference=ref,
                       duration_ms=len(pcm) / 32, sha256=sha256(pcm).hexdigest(),
                       results={k: score(ref, result) for k, result in actual.items()})
            print(json.dumps(row, ensure_ascii=False), file=f, flush=True)
            rows.append(row)
    groups = {group: {k: summary([r["results"][k] for r in rows if r["group"] == group])
                      for k in engines} for group in dict.fromkeys(r["group"] for r in rows)}
    if any(sha256(Path(v.__file__).read_bytes()).hexdigest() != sources[k] for k, v in engines.items()):
        raise RuntimeError("评测期间识别代码已变更，需重新运行")
    report = dict(model=prepare_asr.FILES, cold_ms=cold, sources=sources,
                  timing="100 ms 块非实时连续送帧至后台排空，含分帧、推理与调度。仅模型加载另计。"
                         "非现场时延。manual/checks 在尾音立即结束，其他组含自然静音。",
                  scoring="原始分段拼接，NFKC 后保留字母数字并忽略大小写。CER 按总字符计。"
                          "删除为最短编辑路径的最小删除数，含数字格式差异，不能直接当作语义漏词。",
                  groups=groups)
    (run / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(groups, ensure_ascii=False), flush=True)
    if any(s["empty"] for group in groups.values() for s in group.values()):
        raise SystemExit("存在空转写，请核查 tracks.jsonl")


if __name__ == "__main__":
    main()
