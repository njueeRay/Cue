#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
xcrun clang -O2 -Wall -Wextra -Werror -fobjc-arc -fmodules -framework Foundation scripts/desktop_alias06.m -o build/desktop-alias06
exec .venv/bin/python -B scripts/install_cue.py
