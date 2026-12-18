"""制作 Cue 的 macOS 本地开发包。用项目 .venv/bin/python -B 运行，目标须为空。

只带桌面会话使用的依赖。Participant 显式指定本机登录的 Codex CLI，
不需要 SDK 附带的第二份 CLI。识别仅带 SenseVoice，不读取用户模型缓存。
"""
import argparse
import base64
import hashlib
from importlib import metadata
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig

if __package__:
    from . import prepare_asr
else:
    import prepare_asr


ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv"
PYLIB = Path("lib") / f"python{sys.version_info.major}.{sys.version_info.minor}"
DEPENDENCIES = (
    "numpy", "sherpa-onnx", "sherpa-onnx-core", "openai-codex", "packaging",
    "pydantic", "pydantic-core", "annotated-types", "typing-extensions", "typing-inspection",
)


def destination(path, base):
    if path.is_symlink():
        raise ValueError("目标不能是符号链接")
    path = path.resolve()
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ValueError("目标必须是空目录或尚不存在的目录")
    for source in (base, VENV, ROOT / "engine", ROOT / ".cache"):
        if path.is_relative_to(source.resolve()):
            raise ValueError("不能把包写进 Python、引擎或模型来源目录")
    return path


def regular(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"缺少普通文件或路径包含符号链接：{path}")
    return path


def copy(source, target):
    regular(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 不建硬链接，不复制来源的扩展属性。后续 install_name_tool 只操作副本。
    with source.open("rb") as src, target.open("xb") as dst:
        shutil.copyfileobj(src, dst, length=1024 * 1024)


def check_models(folder):
    for name, digest in prepare_asr.FILES.items():
        if not prepare_asr.valid(regular(folder / name), digest):
            raise ValueError(f"SenseVoice 文件校验失败：{name}")


def runtime_file(path):
    if path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts:
        return False
    if path.parts[0].endswith(".dist-info"):
        return path.name == "METADATA" or "licenses" in path.parts
    return "tests" not in path.parts and path.suffix in {".py", ".so", ".dylib"}


def copy_dependencies(dest):
    versions = dict(line.split("==", 1) for line in (ROOT / "requirements.lock").read_text().splitlines()
                    if "==" in line)
    site = PYLIB / "site-packages"
    for name in DEPENDENCIES:
        dist = metadata.distribution(name)
        files = dist.files
        if dist.locate_file("") != VENV / site or dist.version != versions.get(name) or not files:
            raise ValueError(f"请检查项目 .venv 内的 {name} 与 requirements.lock")
        # 仅复制各 wheel 的 RECORD 所列运行文件，排除环境钩子、任意附加文件和脚本。
        for entry in files:
            if not runtime_file(entry):
                continue
            target = dest / site / entry
            copy(entry.locate(), target)
            with target.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
            if (not entry.hash or entry.hash.mode != "sha256"
                    or base64.urlsafe_b64encode(digest).decode().rstrip("=") != entry.hash.value):
                raise ValueError(f"依赖文件与 RECORD 不符：{entry}")


def copy_stdlib(base, dest):
    source = base / PYLIB
    skipped = {"site-packages", "__pycache__", "ensurepip", "idlelib", "tkinter",
               "sitecustomize.py", "usercustomize.py"}
    for file in source.rglob("*"):
        rel = file.relative_to(source)
        if skipped.intersection(rel.parts) or file.name.startswith("_tkinter."):
            continue
        if file.suffix not in {".py", ".so"} and file.name != "LICENSE.txt":
            continue
        target = dest / PYLIB / rel
        copy(file, target)
        if file.name.startswith("_sysconfigdata_"):
            # uv 安装时写入本机绝对前缀。改为运行时求值，搬动包后仍能定位 lib。
            data = target.read_text().replace(str(base), "@CUE_PREFIX@")
            target.write_text(data + """
import sys
for key, value in build_time_vars.items():
    if isinstance(value, str):
        build_time_vars[key] = value.replace('@CUE_PREFIX@', sys.base_prefix)
""")


def sign_runtime(dest, library):
    python = dest / "bin/python3"
    # uv 的启动器通过 @executable_path/../lib 查找 @rpath/libpython，
    # 但库自身的 LC_ID_DYLIB 仍可能是开发机路径。
    linked = subprocess.check_output(["/usr/bin/otool", "-L", python], text=True)
    install_name = "@rpath/" + library.name
    if not any(line.strip().startswith(install_name + " ") for line in linked.splitlines()):
        raise ValueError("解释器未使用 uv 的相对 libpython 路径")
    subprocess.run(["/usr/bin/install_name_tool", "-id", install_name, library], check=True)
    changed = [library, python]
    # Sherpa wheel 还带有构建机的绝对 LC_RPATH，保留相对当前模块的查找路径。
    for module in (dest / PYLIB / "site-packages/sherpa_onnx/lib").glob("*.so"):
        commands = subprocess.check_output(["/usr/bin/otool", "-l", module], text=True)
        paths = re.findall(r"^\s*path (/.+?) \(offset \d+\)$", commands, re.MULTILINE)
        if paths:
            args = [arg for path in paths for arg in ("-delete_rpath", path)]
            subprocess.run(["/usr/bin/install_name_tool", *args, module], check=True)
            changed.append(module)
    for binary in changed:
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", binary], check=True)
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", python,
                    *dest.rglob("*.so"), *dest.rglob("*.dylib")], check=True)


def package(path):
    base = Path(sys.base_prefix).resolve()
    executable = Path(sys.executable).resolve()
    if (sys.platform != "darwin" or Path(sys.prefix) != VENV or executable.parent != base / "bin"
            or base == VENV or not (base / PYLIB / "os.py").is_file()):
        raise ValueError("请使用项目 .venv/bin/python 和 uv 可迁移的 macOS Python")
    dest = destination(path, base)
    models = prepare_asr.DIR.relative_to(ROOT)
    check_models(prepare_asr.DIR)
    library = Path("lib") / Path(sysconfig.get_config_var("LDLIBRARY")).name
    python = dest / "bin/python3"
    copy(executable, python)
    python.chmod(0o755)
    copy(base / library, dest / library)
    copy_stdlib(base, dest)
    copy_dependencies(dest)
    for file in (ROOT / "engine").glob("*.py"):
        if not file.name.startswith("."):
            copy(file, dest / "engine" / file.name)
    for name in prepare_asr.FILES:
        copy(ROOT / models / name, dest / models / name)
    sign_runtime(dest, dest / library)
    subprocess.run([python, "-B", "-s", "-c",
                    "import sys, pathlib, engine.session, engine.workspace, engine.preview_wire, "
                    "engine.participant, engine.asr, sherpa_onnx; "
                    "assert pathlib.Path(sys.base_prefix) == pathlib.Path.cwd()"],
                   cwd=dest, env={"PATH": "/usr/bin:/bin"}, check=True, timeout=60)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path)
    try:
        print(package(parser.parse_args().dest))
    except (OSError, ValueError, metadata.PackageNotFoundError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"打包失败：{exc}\n")
