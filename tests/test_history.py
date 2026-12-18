import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.history import History


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = self.root / "History"
        self.history = History(self.directory)
        self.turns = [
            {"id": 12, "speaker": "other", "text": "如何验收？"},
            {"id": 13, "speaker": "me", "text": "用合成样本验证。"},
        ]
        self.answers = [{
            "focus": 12, "action": "cue",
            "result": {"headline": "说明验收方法", "points": ["逐项回放", "核对结果"],
                       "provider": "local", "source": "私有资料", "warning": "内部诊断"},
        }]

    def test_default_path_and_empty_operations_are_lazy(self):
        with patch.object(Path, "home", return_value=self.root):
            history = History()
            self.assertEqual(history.list_sessions(), [])
            for operation in (history.read, history.delete):
                with self.assertRaises(FileNotFoundError):
                    operation("a" * 32)
            self.assertEqual(list(self.root.iterdir()), [])
            key = history.save("meeting", [], [])
            path = self.root / "Library/Application Support/Cue/History" / f"{key}.json"
            self.assertTrue(path.is_file())

    def test_only_review_fields_reach_disk(self):
        self.turns[0].update(audio=b"audio", notes="笔记", goal="目标")
        self.answers[0].update(notes="笔记", goal="目标")
        self.answers[0]["result"]["context"] = "不可留存"
        key = self.history.save("interview", self.turns, self.answers)
        summary, = self.history.list_sessions()
        self.assertRegex(summary["created"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(summary, {"id": key, "created": summary["created"],
                                   "mode": "interview", "count": 2})
        expected = dict(summary, turns=[
            {"id": 12, "speaker": "other", "text": "如何验收？"},
            {"id": 13, "speaker": "me", "text": "用合成样本验证。"},
        ], answers=[{
            "focus": 12, "action": "cue",
            "result": {"headline": "说明验收方法", "points": ["逐项回放", "核对结果"],
                       "provider": "local"},
        }])
        path, = self.directory.iterdir()
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), expected)
        self.assertEqual(History(self.directory).read(key), expected)
        self.assertEqual(self.answers[0]["result"]["source"], "私有资料")
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_existing_directory_and_independent_sessions(self):
        self.directory.mkdir()
        self.directory.chmod(0o755)
        first = self.history.save("meeting", self.turns, [])
        second = self.history.save("meeting", self.turns, self.answers)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        self.assertNotEqual(first, second)
        self.assertEqual(len(list(self.directory.iterdir())), 2)
        self.history.delete(first)
        with self.assertRaises(FileNotFoundError):
            self.history.read(first)
        self.assertEqual([s["id"] for s in self.history.list_sessions()], [second])
        self.assertEqual(self.history.read(second)["answers"][0]["focus"], 12)

    def test_failed_publication_leaves_previous_session_intact(self):
        first = self.history.save("meeting", [], [])
        with patch("engine.history.os.replace", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                self.history.save("meeting", self.turns, self.answers)
        self.assertEqual(list(self.directory.iterdir()), [self.directory / f"{first}.json"])
        self.assertEqual(self.history.read(first)["turns"], [])

    def test_nested_private_data_cannot_bypass_projection(self):
        self.answers[0]["result"]["points"] = [{"source": "资料"}]
        with self.assertRaises(ValueError):
            self.history.save("meeting", self.turns, self.answers)
        self.assertFalse(self.directory.exists())

    def test_reject_paths_and_links(self):
        self.directory.mkdir()
        key = "a" * 32
        outside = self.root / f"{key}.json"
        outside.write_text("synthetic", encoding="utf-8")
        for invalid in ("", "../" + key, str(self.root / key), key + ".json", key + "\n"):
            for operation in (self.history.read, self.history.delete):
                with self.subTest(invalid=invalid, operation=operation.__name__):
                    with self.assertRaises(ValueError):
                        operation(invalid)
        link = self.directory / f"{key}.json"
        link.symlink_to(outside)
        for operation in (self.history.read, self.history.delete):
            with self.assertRaises((ValueError, OSError)):
                operation(key)
        self.assertTrue(link.is_symlink())
        link.unlink()
        link.hardlink_to(outside)
        for operation in (self.history.read, self.history.delete):
            with self.assertRaises(ValueError):
                operation(key)
        self.assertEqual(outside.read_text(encoding="utf-8"), "synthetic")

    def test_reject_symlink_directory(self):
        target = self.root / "elsewhere"
        target.mkdir()
        self.directory.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            self.history.save("meeting", self.turns, self.answers)
        self.assertEqual(list(target.iterdir()), [])
