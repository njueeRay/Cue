"""按近端有声区间评分，保留完整事件用于复核。"""
from hashlib import sha256
import json
import platform
import re

import numpy as np
import sherpa_onnx

from scripts.aec09 import GAINS, LIB, MODES, OUT, ROOT, norm, score


def measure(row):
    tail = row["tail_ms"]
    clock = 0
    selected = []
    for event in row["events"]:
        clock = max(clock, event["ready_ms"] + row["dsp_ms"]/row["blocks"]) + event["decode_ms"]
        a, b = event["span"]
        if (tail and event["lane"] == "mic" and
                (a-100)*1000 < tail and (b-100)*1000 > row["onset_ms"]):
            selected.append((event, clock))
    text = "".join(event["text"] for event, _ in selected)
    ref, hyp = norm(row["near"]), norm(text)
    # 排除把 10 当作 1；题表均为单个一位数，双讲远端无目标数字。
    digits = re.findall("[零一二三四五六七八九十百千万]+", hyp)
    row.update(heard=text, errors=score.distance(ref, hyp), chars=len(ref),
               lost_digit=bool(row["digit"] and row["digit"] not in digits),
               lost_neg=bool(row["neg"] and row["neg"] not in hyp),
               false_me=not tail and any(t["speaker"] == "me" for t in row["turns"]),
               latency_ms=round(selected[-1][1]-tail, 2) if selected else None,
               endpoint_ms=selected[-1][0]["ready_ms"]-tail if selected else None,
               dsp_block_ms=round(row["dsp_ms"]/row["blocks"], 4))


def report(rows):
    for row in rows:
        measure(row)
    lines = ["# UX09 合成 PCM 双讲对照", "",
             "A 原始混音，B SpeexDSP 1.2.1。每对共享麦克风输入及独立播放参考，交替执行。无录音、无真机证据。", "",
             "|范围|组|条数|远端误归我|否定丢失|数字丢失|近端 CER|无转写|尾音至转写估计 P50/P95 ms|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]

    def ratio(items, key):
        return f"{sum(r[key] for r in items)}/{len(items)}" if items else "—"

    def pct(items, key):
        p = score.percentiles(items, key)
        return f"{p['p50']} / {p['p95']}" if p["n"] else "—"

    groups = [("双讲合计", [r for r in rows if r["mode"] == "双讲"]), ("全部", rows)]
    groups += [(p+m, [r for r in rows if r["profile"] == p and r["mode"] == m])
               for p in GAINS for m in MODES]
    for label, group in groups:
        for arm in "AB":
            items = [r for r in group if r["arm"] == arm]
            near = [r for r in items if r["near"]]
            remote = [r for r in items if not r["near"]]
            neg = [r for r in near if r["neg"]]
            cer = f"{sum(r['errors'] for r in near)/sum(r['chars'] for r in near):.2%}" if near else "—"
            fields = [label, arm, len(items), ratio(remote, "false_me"), ratio(neg, "lost_neg"),
                      ratio(near, "lost_digit"), cer, sum(not r["heard"] for r in near),
                      pct(near, "latency_ms")]
            lines.append("|"+"|".join(map(str, fields))+"|")
    lines += ["", "## 双讲逐句核对", "", "|路径|延迟 ms|近端原话|A|B|", "|---|---:|---|---|---|"]
    for a, b in zip(rows[::2], rows[1::2]):
        a, b = sorted((a,b), key=lambda r:r["arm"])
        if a["mic_sha"] != b["mic_sha"] or a["ref_sha"] != b["ref_sha"]:
            raise ValueError("输入不一致")
        if a["mode"] == "双讲":
            lines.append(f"|{a['profile']}|{a['delay_ms']}|{a['near']}|{a['heard']}|{b['heard']}|")
    lines += ["", "## 验收判断", "",
              "保持默认关闭。两档模拟路径不能替代两类真机。"]
    for r in groups[0][1]:
        if r["neg"] == "不同意" and r["lost_neg"] and "同意" in r["heard"]:
            lines.append(f"- {r['arm']} 组{r['profile']} {r['delay_ms']} ms 出现反向转写，"
                         f"「{r['near']}」变成「{r['heard']}」。字符错误率不能代表语义安全。")
    lines += ["", "## 时间与边界", ""]
    for arm in "AB":
        sub = [r for r in groups[0][1] if r["arm"] == arm]
        lines.append(f"- {arm} 双讲断句等待 P50/P95 为 {pct(sub,'endpoint_ms')} ms，"
                     f"每条平均每 100 ms 块的 AEC 计算 P50/P95 为 {pct(sub,'dsp_block_ms')} ms。")
    lines += ["", "Tingting 两档语速。每格三条不同句子，固定噪声，20/80/160 ms 延迟与句子绑定，无法分离延迟因果。"
              "强弱泄漏为 0.85/0.035 增益加两次反射。切换在播放 800 ms 后反转增益，改为 60 ms 并重置滤波器。"
              "每条冷启动，16 kHz 单声道，20 ms 帧，256 ms 滤波长度。近端独说在两档重复作为控制。",
              "", "CER 为近端重叠区间的麦克风转写总编辑距离除以总参考字数，忽略标点并统一数字。"
              "否定按指定短语，数字按独立数串计，不能判定整句语义。远端独说才统计误归本人，"
              "使用测试工作区按断句顺序回放并停止，不模拟真实回调竞争。rows.json 保留原始事件和归属。",
              "", "延迟以近端合成尾音为零点，按 100 ms 分块虚拟时钟加平均块处理和实测热模型串行解码，同块系统优先。"
              "分位数取最近秩，无转写不计入。未计设备、调度、界面和归属等待。不能据此决定默认启用。",
              "", "在项目根依次运行 `sh scripts/aec09_setup.sh` 和 `.venv/bin/python -B -m scripts.aec09`。"
              "沿用本地 .venv、SenseVoice 权重和 macOS Tingting。环境摘要见 environment.json。"]
    (OUT/"summary.md").write_text("\n".join(lines)+"\n")
    paths = [LIB, ROOT/".cache/aec09/dsp.tar.gz", ROOT/".cache/sensevoice/model.int8.onnx",
             ROOT/".cache/sensevoice/tokens.txt", ROOT/"engine/asr.py", ROOT/"engine/capture.py"]
    env = dict(mac=platform.mac_ver()[0], python=platform.python_version(), numpy=np.__version__,
               sherpa=sherpa_onnx.__version__,
               sha256={str(p.relative_to(ROOT)):sha256(p.read_bytes()).hexdigest() for p in paths})
    (OUT/"environment.json").write_text(json.dumps(env, indent=2)+"\n")
