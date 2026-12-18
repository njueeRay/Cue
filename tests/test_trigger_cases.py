"""首次盲测结束后，将例句固定为自动触发回归集。"""
import unittest

from scripts.verify_triggers import cases, evaluate


class TriggerCases(unittest.TestCase):
    def test_expanded_utterances(self):
        for name, groups in cases().items():
            if name == "pairs":
                continue  # 由 test_flow_audit 检查
            for mode, result in evaluate(groups).items():
                with self.subTest(batch=name, mode=mode):
                    self.assertEqual(result["missed"], [])
                    self.assertEqual(result["extra"], [])
