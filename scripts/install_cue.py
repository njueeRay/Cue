"""Single user installation. Never touch another app, a running build or unrelated desktop files."""
from pathlib import Path
import os
import plistlib
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REGISTER = '/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister'
ALIAS = ROOT / 'build/desktop-alias06'


def run(*args):
    subprocess.run(args, check=True)


def identity(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError(path)
    info = plistlib.loads((path / 'Contents/Info.plist').read_bytes())
    if info['CFBundleIdentifier'] != 'local.meetingcue.desktop.flutter' or info['CFBundleExecutable'] != 'Cue':
        raise ValueError(f'保留其他应用 {path}')
    run('codesign', '--verify', '--strict', '--deep', path)
    return info['CFBundleShortVersionString'], int(info['CFBundleVersion'])


def install(src, home, backup):
    apps, desktop = home / 'Applications', home / 'Desktop'
    apps.mkdir(exist_ok=True)
    target, link = apps / 'Cue.app', desktop / 'Cue'
    version, build = identity(src)
    old = []
    aliases = []
    for path in apps.iterdir():
        match = re.fullmatch(r'Cue(?: (\d+\.\d+\.\d+))?\.app', path.name)
        if not match:
            continue
        v, b = identity(path)
        if b > build or (match[1] and match[1] != v):
            raise ValueError(f'保留较新或名称不符的版本 {path}')
        old.append(path)
        alias = desktop / path.stem
        if os.path.lexists(alias):
            if not alias.is_file() or alias.is_symlink():
                raise ValueError(alias)
            run(ALIAS, path, alias)
            aliases.append(alias)
    if os.path.lexists(link) and link not in aliases:
        raise ValueError(f'保留已有桌面文件 {link}')
    if old == [target] and all((src / f).read_bytes() == (target / f).read_bytes()
                               for f in ('Contents/MacOS/Cue', 'Contents/_CodeSignature/CodeResources')):
        run(ALIAS, target, link)
        print('已是当前版本', version)
        return
    backup.mkdir(parents=True, exist_ok=True)
    if any(p.stat().st_dev != backup.stat().st_dev for p in (apps, desktop)):
        raise ValueError('备份路径需要与应用和桌面在同一卷')
    with tempfile.TemporaryDirectory(dir=apps, prefix='.cue-') as temp:
        stage = Path(temp) / 'Cue.app'
        run('ditto', src, stage)
        if identity(stage) != (version, build):
            raise ValueError(stage)
        running = subprocess.check_output(['ps', '-ax', '-o', 'comm='], text=True).splitlines()
        if any(cmd.startswith(str(p) + '/') for cmd in running for p in old):
            raise SystemExit('请先保存并退出正在运行的 Cue，未更改安装。')
        folder = Path(tempfile.mkdtemp(dir=backup, prefix='previous-'))
        print('回滚目录', folder)
        moved = []
        published = False
        try:
            for path in aliases + old:
                dest = folder / (path.name + '.backup')
                if path in old:
                    subprocess.run([REGISTER, '-u', path], check=False)
                path.rename(dest)
                moved.append((path, dest))
            stage.rename(target)
            published = True
            run(ALIAS, target, link)
            run(REGISTER, '-f', target)
            identity(target)
        except BaseException:
            if published:
                if link.exists():
                    link.rename(folder / 'new.alias')
                target.rename(stage)
            for path, dest in reversed(moved):
                dest.rename(path)
            for path in old:
                subprocess.run([REGISTER, '-f', path], check=False)
            raise
    print('已安装', target, version, build)


if __name__ == '__main__':
    spec = (ROOT / 'client/pubspec.yaml').read_text()
    version, number = re.search(r'^version: (\d+\.\d+\.\d+)\+(\d+)$', spec, re.M).groups()
    source = ROOT / f'build/Cue-{version}.app'
    if identity(source) != (version, int(number)):
        raise SystemExit('构建版本不符')
    install(source, Path.home(), ROOT / 'output/entry')
