"""Fetch only pinned SenseVoice files. The desktop runtime never downloads models."""
from pathlib import Path
import hashlib
import subprocess
from tempfile import TemporaryDirectory

BASE = "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/2365baeacb507f821a0c8120fcee3d484dba7a07"
DIR = Path(__file__).resolve().parents[1] / ".cache" / "sensevoice"
FILES = {
    "LICENSE": "221c6df10b0931a5629adad671ea48fb7747e034c414b6d2bfa275bc3dd4ea17",
    "model.int8.onnx": "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51",
    "tokens.txt": "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
}


def valid(path, digest):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


if __name__ == "__main__":
    DIR.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=DIR) as work:
        for name, digest in FILES.items():
            target = DIR / name
            if not valid(target, digest):
                tmp = Path(work) / name
                subprocess.run(["/usr/bin/curl", "--fail", "--location", "--show-error",
                                "--retry", "2", "--proto", "=https", "--max-time", "360",
                                "--output", str(tmp), BASE + "/" + name], check=True)
                if not valid(tmp, digest):
                    raise SystemExit("校验未通过，未使用下载文件")
                tmp.replace(target)
            print(name, "SHA-256 OK")
