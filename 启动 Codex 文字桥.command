#!/bin/zsh
cd "${0:A:h}" || exit 1
if [[ ! -x .venv/bin/python || ! -f .venv/pyvenv.cfg ]]; then
    print -u2 '缺少可用的 Cue 项目 .venv，请先准备项目依赖。'
    exit 1
fi
exec .venv/bin/python -B -m engine.codex_http
