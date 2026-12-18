"""构建期把 Python 的资料上限投影给 Flutter、WKWebView 与原生读取器。"""
from pathlib import Path
import argparse
import json

from engine import limits

ROOT = Path(__file__).resolve().parents[1]
BANNER = '// 由 engine/limits.py 生成，更新请执行 make limits。\n'


def words(n):
    return f"{n//10000} 万字" if not n % 10000 else f"{n} 字"


def outputs():
    values = {name: val for name, val in vars(limits).items() if name.startswith('MAX_')}
    if not all(type(x) is int and x > 0 for x in values.values()):
        raise ValueError('容量必须为正整数')
    if limits.MAX_TOTAL_CHARS < limits.MAX_DOCUMENT_CHARS:
        raise ValueError('资料总容量不能小于单份容量')
    yield 'native/CueLimits.h', BANNER + '#pragma once\n' + ''.join(
        f'#define CUE_{name} {val}\n' for name, val in values.items())
    visible = {k:values[k] for k in ('MAX_DOCUMENTS','MAX_DOCUMENT_CHARS','MAX_TOTAL_CHARS',
                                     'MAX_NAME_CHARS','MAX_FILE_BYTES')}
    visible['summary'] = (f'最多 {limits.MAX_DOCUMENTS} 份，单份 {words(limits.MAX_DOCUMENT_CHARS)}，'
                          f'共 {words(limits.MAX_TOTAL_CHARS)}。')
    def dart_constant(key, val):
        first, *rest = key.lower().split('_')
        name = first + ''.join(word.title() for word in rest)
        return f"const {name} = {val!r};\n"

    yield 'client/lib/limits.dart', BANNER + ''.join(
        dart_constant(key, val) for key, val in visible.items())
    yield 'ui/limits.js', BANNER + 'const importLimits = Object.freeze(' + json.dumps(
        visible, ensure_ascii=False, indent=2) + ');\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args = parser.parse_args()
    for name, code in outputs():
        path = ROOT / name
        if path.exists() and path.read_text() == code:
            continue
        if args.check:
            raise SystemExit(f'{name} 与资料上限不一致，请执行 make limits')
        path.write_text(code)


if __name__ == '__main__':
    main()
