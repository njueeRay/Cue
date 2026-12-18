"""用预先标注的单句检查自动提问。独立组保留初次运行结果，后续迭代仅作回归。"""
import json
from pathlib import Path

from engine.session import should_nudge
from tests.test_flow_audit import PAIRS


def evaluate(groups, predict=should_nudge):
    result = {}
    for mode, data in groups.items():
        questions, statements = data["questions"], data["statements"]
        assert len(questions) == len(set(questions)) and len(statements) == len(set(statements))
        assert set(questions).isdisjoint(statements)
        misses = [s for s in questions if not predict(s)]
        extras = [s for s in statements if predict(s)]
        result[mode] = dict(questions=len(questions), statements=len(statements),
                            missed=misses, extra=extras)
    return result


def cases():
    groups = json.loads((Path(__file__).resolve().parents[1] / "tests/trigger_cases.json").read_text())
    groups["pairs"] = {mode: dict(questions=[q for q,_ in pairs], statements=[s for _,s in pairs])
                       for mode,pairs in PAIRS.items()}
    return groups


if __name__ == "__main__":
    print(json.dumps({name:evaluate(group) for name,group in cases().items()}, ensure_ascii=False, indent=2))
