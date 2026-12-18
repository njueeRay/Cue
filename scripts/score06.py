"""对比同一组合成音频。用从按键开始的单调时钟，不跨时钟比较尾音。"""
import json
from pathlib import Path
from statistics import median
from math import ceil
from scripts.acoustic05 import normalize


ROOT = Path(__file__).resolve().parents[1] / "output"


def load(filename):
    return json.loads(filename.read_text(encoding="utf-8"))


def distribution(values):
    if not values:
        return None
    return {"n":len(values), "median":median(values), "p95":sorted(values)[ceil(.95*len(values))-1]}


def measure(directory, prompts):
    rows = [json.loads(t) for t in (directory / "bench.jsonl").read_text().splitlines()]
    marks = load(directory / "assess.json")
    assert len(rows)==len(prompts) and {r["id"] for r in rows}==set(marks)==set(prompts)
    scores, errors, differences = [], [], []
    for row in rows:
        key = row["id"]
        frames = row["frames"]
        if normalize(row.get("heard",""))!=normalize(prompts[key]):
            differences.append([key, prompts[key], row.get("heard")])
        if (not frames or row.get("failure") or not row.get("focus") or
                row.get("focus")!=row.get("selected") or not row.get("done")):
            errors.append(key)
            continue
        press = row["press"]
        first = next(t for t, txt in frames if txt.strip())
        mark = marks[key]
        assert mark and mark in frames[-1][1], key
        useful = next(t for t, txt in frames if mark in txt)
        assert press <= first <= useful <= row["done"]
        scores.append(dict(id=key,mode=row["mode"],feedback=row["feedback"]-press,
            finalASR=row["finalASR"]-press, first=first-press,
            useful=useful-press,done=row["done"]-press,chars=len(frames[-1][1])))
    out = dict(total=len(rows), focused=len(scores), differences=differences,
               normalized=len(rows)-len(differences), failed=errors)
    for mode in ("all","first","warm"):
        group = [x for x in scores if x["mode"]==mode or mode=="all"]
        out[mode]={k:distribution([x[k] for x in group]) for k in ("feedback","finalASR","first","useful","done","chars")}
    return out


def main():
    old, new = ROOT/"v052",ROOT/"v06/timing1"
    truth = {x["id"]:x["question"] for x in load(old/"acoustic-prompts.json")}
    report = {"units":"ms except chars","0.5.2":measure(old,truth),"0.6":measure(new,truth)}
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
