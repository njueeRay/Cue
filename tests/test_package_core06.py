"""CUE_TEST_CORE06=1 时另做 macOS 打包、拷贝与合成语音回放，不调用真实 Codex。"""
import base64
import json
import os
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
import wave

from scripts import package_core06 as core


WORK = core.ROOT / "output/v06/core-test"


class PackageCore(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=WORK)))

    def test_destination_never_merges_or_writes_into_sources(self):
        base = self.work / "python"
        empty = self.work / "empty"
        empty.mkdir()
        alias = self.work / "alias"
        alias.symlink_to(empty)
        marker = self.work / "keep"
        marker.write_text("keep")
        for path in (self.work, self.work / "missing/..", alias, marker, base / "out", core.VENV / "out",
                     core.ROOT / "engine/out", core.ROOT / ".cache/sensevoice/out"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                core.destination(path, base)
        self.assertEqual(marker.read_text(), "keep")
        self.assertEqual(core.destination(empty, base), empty)
        self.assertEqual(core.destination(empty / "new", base), empty / "new")

    def test_linked_inputs_cannot_copy_private_files(self):
        secret = self.work / "private.py"
        secret.write_text("private")
        alias = self.work / "module.py"
        alias.symlink_to(secret)
        target = self.work / "copy.py"
        with self.assertRaises(ValueError):
            core.copy(alias, target)
        self.assertFalse(target.exists())
        target.hardlink_to(secret)
        with self.assertRaises(FileExistsError):
            core.copy(core.ROOT / "engine/session.py", target)
        self.assertEqual(secret.read_text(), "private")

    def test_incomplete_or_corrupt_model_is_rejected(self):
        with self.assertRaises(ValueError):
            core.check_models(self.work)
        for name in core.prepare_asr.FILES:
            (self.work / name).write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            core.check_models(self.work)

    def test_wheel_selection(self):
        for path in ("numpy/core.py", "typing_extensions.py", "sherpa_onnx/lib/libonnxruntime.dylib",
                     "pydantic_core/module.so", "openai_codex.dist-info/METADATA",
                     "numpy.dist-info/licenses/LICENSE.txt"):
            self.assertTrue(core.runtime_file(Path(path)), path)
        for path in ("../../../bin/other.py", "/tmp/other.py", "x/__pycache__/a.pyc",
                     "startup.pth", "x.dist-info/direct_url.json", "x/tests/demo.py", "keys.json"):
            self.assertFalse(core.runtime_file(Path(path)), path)

    @unittest.skipUnless(os.getenv("CUE_TEST_CORE06") == "1", "需要 macOS、uv、SenseVoice 和 Tingting")
    def test_relocated_session(self):
        original = self.work / "core"
        original.mkdir()
        subprocess.run([sys.executable, "-B", "scripts/package_core06.py", original],
                       cwd=core.ROOT, check=True, timeout=90)
        moved = self.work / "迁移 副本"
        subprocess.run(["/bin/cp", "-cR", original, moved], check=True, timeout=60)
        python = moved / "bin/python3"
        self.assertFalse(python.samefile(original / "bin/python3"))
        self.assertFalse(python.samefile(sys.executable))
        self.assertFalse(any(f.is_symlink() for f in moved.rglob("*")))
        self.assertEqual({p.name for p in moved.iterdir()}, {"bin", "engine", "lib", ".cache"})
        self.assertEqual({p.name for p in (moved / ".cache").iterdir()}, {"sensevoice"})
        self.assertTrue(all(p.suffix == ".py" for p in (moved / "engine").iterdir()))
        models = moved / ".cache/sensevoice"
        self.assertEqual({f.name for f in models.iterdir()}, set(core.prepare_asr.FILES))
        for name, digest in core.prepare_asr.FILES.items():
            self.assertTrue(core.prepare_asr.valid(models / name, digest))
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", python,
                        *moved.rglob("*.dylib"), *moved.rglob("*.so")], check=True)
        home = self.work / "home"
        stub = home / ".local/bin/codex"
        stub.parent.mkdir(parents=True)
        stub.symlink_to("/usr/bin/false")  # hello 探测和开听预热都只能找到这个替身。
        env = dict(PATH="/usr/bin:/bin", HOME=str(home), CODEX_HOME=str(home / ".codex"),
                   TMPDIR=str(self.work))
        probe = subprocess.run([python, "-B", "-s", "-c", """
from pathlib import Path
import sys, sysconfig, site
import engine.session, engine.participant, engine.asr, numpy, openai_codex, pydantic, sherpa_onnx
root = Path.cwd()
assert Path(sys.prefix) == Path(sys.base_prefix) == root
assert Path(sysconfig.get_config_var('LIBDIR')) == root / 'lib'
assert not site.ENABLE_USER_SITE
assert all(Path(p).resolve().is_relative_to(root) for p in sys.path)
assert engine.asr._SENSE_DIR == root / '.cache/sensevoice'
assert openai_codex.__version__ != '0+unknown'
"""], env=dict(env, DYLD_PRINT_LIBRARIES="1"), cwd=moved, text=True,
                               stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(probe.returncode, 0, probe.stderr[-1500:])
        for lib in ("libpython", "libonnxruntime.dylib"):
            loads = [line for line in probe.stderr.splitlines() if lib in line]
            self.assertTrue(loads and all(str(moved / "lib") in line for line in loads), loads)
        self.replay(moved, env)
        self.assertFalse(list(moved.rglob("*.pyc")))

    def speech(self, channel, text):
        path = self.work / f"{channel}.wav"
        subprocess.run(["/usr/bin/say", "-v", "Tingting", "-o", path,
                        "--file-format=WAVE", "--data-format=LEI16@16000", text],
                       check=True, timeout=20)
        with wave.open(str(path)) as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getsampwidth()),
                             (16000, 1, 2))
            return base64.b64encode(audio.readframes(audio.getnframes())).decode()

    def replay(self, moved, env):
        mic = self.speech("mic", "请介绍一下你最近做过的项目。")
        system = self.speech("system", "明天下午三点开会。")
        command = [moved / "bin/python3", "-B", "-s", "-m", "engine.session", "--preview-deltas"]
        with subprocess.Popen(command, cwd=moved, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True, encoding="utf-8") as proc:
            lines = Queue()

            def read():
                for line in proc.stdout:
                    lines.put(line)
                lines.put(None)

            def send(cmd, **data):
                print(json.dumps(dict(cmd=cmd, **data)), file=proc.stdin, flush=True)

            def wait(event, state=None):
                while True:
                    line = lines.get(timeout=30)
                    self.assertIsNotNone(line, "引擎提前退出")
                    row = json.loads(line)
                    self.assertNotIn(row.get("state"), ("error", "warning"), row)
                    if row["event"] == "stopped" and event != "stopped":
                        self.fail(f"等待 {event} 时已停听：{row}")
                    if row["event"] == event and (not state or row.get("state") == state):
                        return row

            Thread(target=read, daemon=True).start()
            try:
                send("hello")
                hello = wait("hello")
                self.assertTrue(hello["conversation_id"])
                sid = hello["sid"]
                for source, tracks in (("mic", {"mic": mic}), ("both", {"mic": mic, "system": system})):
                    send("start", sid=sid, source=source, language="zh", keep=False)
                    started = wait("started")
                    self.assertEqual(started["source"], source)
                    sid = started["sid"]
                    self.assertIn("SenseVoice", wait("asr", "ready")["message"])
                    for channel, audio in tracks.items():
                        send("pcm", sid=sid, channel=channel, data=audio)
                    send("stop", sid=sid)
                    turns = [wait("turn") for _ in tracks]
                    texts = {row["channel"]: row["turn"]["text"] for row in turns}
                    self.assertIn("项目", texts["mic"])
                    if source == "both":
                        self.assertIn("下午", texts["system"])
                    stopped = wait("stopped")
                    self.assertFalse(stopped["timeout"] or stopped["asr_issues"] or stopped["saved"])
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=10), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
