"""Opt-in, local session history. Only save() creates storage."""

import json
import os
import re
import stat
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from uuid import uuid4


_SESSION_ID = re.compile(r"[0-9a-f]{32}")


def _filename(session_id: str) -> str:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise ValueError("Invalid session id")
    return session_id + ".json"


def _field(value, kind=str):
    if type(value) is not kind:
        raise ValueError("Invalid history field")
    return value


def _answer(answer):
    result = answer["result"]
    return {
        "focus": _field(answer["focus"], int),
        "action": _field(answer["action"]),
        "result": {
            "headline": _field(result["headline"]),
            "points": [_field(p) for p in _field(result.get("points", []), list)],
            "provider": _field(result.get("provider", "")),
        },
    }


def _record(session_id, created, mode, turns, answers):
    # Project both incoming and stored records. Never serialize a whole model result.
    transcript = []
    for t in turns:
        row = {"id": _field(t["id"], int), "speaker": _field(t["speaker"]), "text": _field(t["text"])}
        if t.get("channel") in ("mic", "system", "typed"):
            row.update(channel=t["channel"],
                       speakerConfirmed=t.get("speakerConfirmed") is True,
                       suspectedEcho=t.get("suspectedEcho") is True)
        transcript.append(row)
    return {
        "id": session_id,
        "created": _field(created),
        "mode": _field(mode),
        "count": len(transcript),
        "turns": transcript,
        "answers": [_answer(a) for a in answers],
    }


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ValueError("Unsafe history file")


class History:
    def __init__(self, directory=None):
        if directory is None:
            directory = Path.home() / "Library/Application Support/Cue/History"
        self.directory = Path(directory)

    @contextmanager
    def _directory(self, create=False):
        if create:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Pin the directory for the operation, including temporary file cleanup.
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid():
                raise PermissionError("Unexpected history directory owner")
            if create and stat.S_IMODE(info.st_mode) != 0o700:
                os.fchmod(fd, 0o700)
            yield fd
        finally:
            os.close(fd)

    def save(self, mode: str, turns: list[dict], answers: list[dict], *, commit_guard=None) -> str:
        session_id = uuid4().hex
        record = _record(session_id, datetime.now().strftime("%Y-%m-%d %H:%M"),
                         mode, turns, answers)
        name = _filename(session_id)
        temp = f".{session_id}.tmp"
        with self._directory(create=True) as directory:
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
            published = False
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as output:
                    os.fchmod(fd, 0o600)
                    json.dump(record, output, ensure_ascii=False)
                    output.flush()
                    os.fsync(fd)
                # 写入和 fsync 不持会话锁。取消检查与发布必须在同一临界区。
                with commit_guard(session_id) if commit_guard is not None else nullcontext():
                    os.replace(temp, name, src_dir_fd=directory, dst_dir_fd=directory)
                    published = True
            finally:
                if not published:
                    os.unlink(temp, dir_fd=directory)
        return session_id

    @staticmethod
    def _load(directory, name):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags, dir_fd=directory)
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(fd)
            _check_file(info)
            data = json.load(stream)
        if data["id"] != name.removesuffix(".json"):
            raise ValueError("Mismatched session id")
        return data, info.st_mtime_ns

    def list_sessions(self) -> list[dict]:
        entries = []
        try:
            with self._directory() as directory:
                for name in os.listdir(directory):
                    if not name.endswith(".json") or not _SESSION_ID.fullmatch(name[:-5]):
                        continue
                    try:
                        data, modified = self._load(directory, name)
                    except FileNotFoundError:  # Deleted since the directory snapshot.
                        continue
                    item = {"id": data["id"], "created": _field(data["created"]),
                            "mode": _field(data["mode"]), "count": len(data["turns"])}
                    entries.append((modified, item))
        except FileNotFoundError:
            return []
        entries.sort(key=lambda entry: entry[0], reverse=True)
        return [item for _, item in entries]

    def read(self, id: str) -> dict:
        name = _filename(id)
        with self._directory() as directory:
            data, _ = self._load(directory, name)
        return _record(id, data["created"], data["mode"], data["turns"], data["answers"])

    def delete(self, id: str) -> None:
        name = _filename(id)
        with self._directory() as directory:
            _check_file(os.stat(name, dir_fd=directory, follow_symlinks=False))
            os.unlink(name, dir_fd=directory)
