"""以同一套手动触发音轨比较时间分布。完整记录才出分，旁路保留失败运行。"""
import json
from scripts.acoustic05 import distance, normalize
from scripts.score06 import ROOT, distribution, load, measure


def report(path, truth):
    measured = measure(path, truth)
    rows = [json.loads(line) for line in (path / "bench.jsonl").read_text().splitlines()]
    if measured["failed"] or [r["id"] for r in rows] != list(truth):
        raise ValueError("请检查失败记录和回放次序")
    for r in rows:
        if not (r["press"] <= r["feedback"] <= r["done"]
                and r["press"] <= r["finalASR"] <= r["done"]
                and len(r["frames"]) > 0 and r["frames"][-1][1].strip()):
            raise ValueError(r["id"])
    chars = sum(len(normalize(t)) for t in truth.values())
    edits = sum(distance(normalize(truth[r["id"]]), normalize(r["heard"])) for r in rows)
    measured.update(chars=chars, edits=edits, cer=round(edits/chars, 6),
        streamed=sum(len(r["frames"])>1 and r["frames"][0][0]<r["done"] for r in rows),
        slow_asr=[r["id"] for r in rows if r["finalASR"] - r["press"] >= 600],
        first_over_3s=[r["id"] for r in rows if r["frames"][0][0]-r["press"]>3000],
        wait_hints=sum("waitingHint" in r for r in rows))
    if all("deliveryMs" in r for r in rows):
        measured["delivery_ms"] = distribution([r["deliveryMs"] for r in rows])
    return measured


if __name__ == "__main__":
    prompts = {x["id"]:x["question"] for x in load(ROOT / "v052/acoustic-prompts.json")}
    print(json.dumps(dict(units="ms except chars", baseline=report(ROOT / "v06/timing1",prompts),
                          current=report(ROOT / "v061/latency",prompts),
                          final=report(ROOT / "v061/accepted",prompts)),
                     ensure_ascii=False, indent=2))
