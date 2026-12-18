"""只用文字输入和临时目录，在落盘边界控制保存线程。"""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from engine.history import History
from engine.workspace import Workspace


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.events = []
        self.timeout = threading.Event()

        def emit(event):
            self.events.append(event)
            if event.get("saving"):
                self.timeout.set()

        self.w = Workspace(emit, history=History(self.root), agent=Mock())
        self.addCleanup(self.w.close)
        self.send("start", source="text", keep=True)
        self.send("turn", text="合成转写")

    def send(self, cmd, **fields):
        self.w.handle(dict(cmd=cmd, sid=self.w.sid, **fields))

    def join_save(self):
        self.w.save_thread.join(2)
        self.assertFalse(self.w.save_thread.is_alive())

    def block_io(self, name):
        entered, release = threading.Event(), threading.Event()
        original = getattr(os, name)

        def blocked(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return original(*args, **kwargs)

        self.enterContext(patch("engine.history.os." + name, blocked))
        self.addCleanup(self.join_save)
        self.addCleanup(release.set)
        self.w.SAVE_TIMEOUT = .03
        self.send("stop")
        self.assertTrue(entered.wait(2))
        if name == "fsync":
            self.assertTrue(self.timeout.wait(2))
        return release

    def test_discard_after_timeout_cannot_publish_into_new_session(self):
        release = self.block_io("fsync")
        previous = self.w.sid
        self.send("reset", discard=True)
        self.assertNotEqual(self.w.sid, previous)
        self.send("start", source="text", keep=True)
        self.send("turn", text="新段")
        release.set()
        self.join_save()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(any(e["event"] == "saveResult" for e in self.events))
        self.assertEqual([t["text"] for t in self.w.saved_turns], ["新段"])

    def test_close_after_timeout_cleans_temporary_file(self):
        release = self.block_io("fsync")
        self.w.close()
        release.set()
        self.join_save()
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertFalse(any(e["event"] == "saveResult" for e in self.events))

    def test_retry_during_timeout_does_not_duplicate(self):
        release = self.block_io("fsync")
        worker = self.w.save_thread
        self.send("retrySave")
        self.assertIs(self.w.save_thread, worker)
        release.set()
        self.join_save()
        result, = [e for e in self.events if e["event"] == "saveResult"]
        self.assertEqual(list(self.root.iterdir()), [self.root / (result["saved"] + ".json")])
        self.assertFalse(self.w.save_failed)

    def test_failed_replace_can_retry_once_without_residue(self):
        with patch("engine.history.os.replace", side_effect=OSError("模拟写入失败")):
            self.send("stop")
            self.join_save()
        self.assertTrue(self.w.save_failed)
        self.assertEqual(list(self.root.iterdir()), [])
        self.send("retrySave")
        self.join_save()
        self.send("retrySave")
        record, = self.w.history.list_sessions()
        self.assertEqual(list(self.root.iterdir()), [self.root / (record["id"] + ".json")])
        self.assertEqual(self.w.history.read(record["id"])["turns"][0]["text"], "合成转写")
        self.assertFalse(self.w.saved_turns)

    def test_commit_holds_reset_lock_through_replace(self):
        release = self.block_io("replace")
        acquired = self.w.lock.acquire(blocking=False)
        if acquired:
            self.w.lock.release()
        self.assertFalse(acquired)
        release.set()
        self.join_save()
        self.send("reset", discard=True)
        self.assertEqual(len(self.w.history.list_sessions()), 1)
