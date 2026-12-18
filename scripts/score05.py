"""按逐题人工复核的短语，回查真实窗口最早显示时刻。不将未完成或答非所问的题计入成功。"""
import json
import math
from pathlib import Path
from scripts.acoustic05 import normalize

ROOT=Path(__file__).resolve().parents[1]/"output/v052"


def distribution(nums):
    nums=sorted(nums)
    return dict(n=len(nums), p50=nums[math.ceil(.5*len(nums))-1], p95=nums[math.ceil(.95*len(nums))-1]) if nums else None


def score(r, question, threshold):
    # 正确选题和确实显示均需满足。原始行中的历史计分不参与本轮复算。
    r.pop('useful', None)
    r["match"] = normalize(r.get('heard','')) == normalize(question)
    r["focus_ok"] = r.get("selected") == r.get("focus") and r.get("focus") is not None
    frames = r.get("frames", [])
    if (r["focus_ok"] and threshold and frames and r.get("done") and not r.get("failure")
            and threshold in frames[-1][1]):
        r["useful"] = next(t for t, text in frames if threshold in text)
    r["latency"] = {k:r[k]-r["press"] for k in ('feedback','finalASR','request','useful','done')
                    if isinstance(r.get(k), (int, float)) and isinstance(r.get("press"), (int, float))}
    if "useful" in r and "end" in r:
        r["latency"]["tailToUseful"] = r["useful"]-r["end"]


def main():
    rows=[json.loads(s) for s in (ROOT/'bench.jsonl').read_text().splitlines()]
    truth={x["id"]:x["question"] for x in json.loads((ROOT/"acoustic-prompts.json").read_text())}
    checks=json.loads((ROOT/'assess.json').read_text())
    assert rows and len(rows)==len(truth) and {r['id'] for r in rows}==set(checks)==set(truth)
    for r in rows:
        score(r, truth[r['id']], checks[r['id']])
    result={}
    for group in ("首问","续问","会议","面试","会议首问","会议续问","面试首问","面试续问","全部"):
        subset=[x for x in rows if (not group.startswith(('会议','面试')) or group.startswith(x['group']))
                and (not group.endswith("问") or (group.endswith("续问")== (x["mode"]=='warm')))]
        metrics={k:distribution([r["latency"][k]for r in subset if k in r["latency"]])
                 for k in ("feedback","finalASR","request","useful","tailToUseful","done")}
        result[group]=dict(n=len(subset),focused=sum(r['focus_ok'] for r in subset),
                normalized=sum(r["match"] for r in subset),
                missed=[r["id"] for r in subset if not r.get("useful")],**metrics)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
