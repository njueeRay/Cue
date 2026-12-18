#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p .cache/aec09
cd .cache/aec09
if [ ! -f dsp.tar.gz ]; then
  curl -fsSL --max-time 90 https://downloads.xiph.org/releases/speex/speexdsp-1.2.1.tar.gz -o dsp.tar.gz.part
  mv dsp.tar.gz.part dsp.tar.gz
fi
echo '8c777343e4a6399569c72abc38a95b24db56882c83dbdb6c6424a5f4aeb54d3d  dsp.tar.gz' | shasum -a 256 -c -
tar xzf dsp.tar.gz
cd speexdsp-1.2.1
export TMPDIR="$PWD"
./configure --disable-examples --disable-static --disable-neon
make -C libspeexdsp
