"""仅合成 PCM。先 sh scripts/aec09_setup.sh，再 .venv/bin/python -B -m scripts.aec09。"""
import ctypes as ct
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from engine import asr
from scripts import acoustic05 as score, asr061
from tests import test_capture07

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/ux09/aec"
LIB = ROOT / ".cache/aec09/speexdsp-1.2.1/libspeexdsp/.libs/libspeexdsp.dylib"
CASES = (
    ("我们周五发第一版。", "我不同意，周五发第二版。", "不同意", "二"),
    ("这批订单今天发三笔。", "不要发货，还剩七笔。", "不要", "七"),
    ("下午四点确认收货。", "还没确认，改到六点。", "没", "六"),
)
MODES = ("远端", "近端", "双讲", "复述", "切换")
GAINS = {"强泄漏": .85, "弱泄漏": .035}
FRAME = 320
BLOCK = 1600


def library():
    lib = ct.CDLL(str(LIB))
    p, i = ct.c_void_p, ct.c_int
    for name, result, args in (
        ("state_init", p, [i, i]), ("ctl", i, [p, i, p]),
        ("cancellation", None, [p]*4), ("state_destroy", None, [p]),
        ("state_reset", None, [p]),
    ):
        fn = getattr(lib, "speex_echo_" + name)
        fn.argtypes, fn.restype = args, result
    return lib


def cancel(lib, mic, ref, reset):
    if (len(mic) != len(ref) or len(mic) % FRAME or
            any(x.dtype != np.dtype("<i2") or x.ndim != 1 or not x.flags.c_contiguous
                for x in (mic, ref))):
        raise ValueError("需要等长、连续、整帧 PCM16LE")
    out = np.empty_like(mic)
    state = lib.speex_echo_state_init(FRAME, 4096)
    if not state:
        raise MemoryError
    try:
        if lib.speex_echo_ctl(state, 24, ct.byref(ct.c_int(16000))):
            raise RuntimeError("采样率设置失败")
        for n in range(0, len(ref), FRAME):
            if n == reset:
                lib.speex_echo_state_reset(state)
            lib.speex_echo_cancellation(state, mic.ctypes.data + 2*n,
                                        ref.ctypes.data + 2*n, out.ctypes.data + 2*n)
        return out
    finally:
        lib.speex_echo_state_destroy(state)


@lru_cache(None)
def voice(text, rate):
    pcm = asr061.synthesize(text, rate)
    x = np.frombuffer(pcm, "<i2")
    frames = x[:len(x)//FRAME*FRAME].reshape(-1, FRAME)
    first, last = np.flatnonzero(frames.std(axis=1) >= 150)[[0, -1]]
    x = frames[first:last+1].flatten().astype(float)
    return np.rint(x * (13000 / abs(x).max())).astype("<i2")


def mixture(profile, mode, index):
    far, near, neg, digit = CASES[index]
    if mode == "复述":
        near, neg, digit = far, "", ("一", "三", "四")[index]
    if mode == "远端":
        near = neg = digit = ""
    f = voice(far, 165) if mode != "近端" else np.zeros(0)
    v = voice(near, 195) if near else np.zeros(0)
    start = 3200
    onset = start + (len(f)+16000 if mode == "复述" else (0, 3200, 6400)[index])
    end = onset + len(v)
    size = ((max(start+len(f), end)+24000)//BLOCK+1)*BLOCK
    ref = np.zeros(size, "<i2")
    ref[start:start+len(f)] = f
    clean = np.zeros(size)
    clean[onset:end] = v
    reset = start+12800 if mode == "切换" else None
    delay = (20, 80, 160)[index]

    def path(gain, ms, boundary):
        echo = np.zeros(size)
        for extra, scale in ((0, 1), (17, .32), (53, -.17)):
            d = (ms+extra)*16
            echo[boundary+d:] += gain*scale*ref[boundary:-d]
        return echo

    echo = path(GAINS[profile], delay, 0)
    if reset:
        other = "弱泄漏" if profile == "强泄漏" else "强泄漏"
        echo[reset:] = path(GAINS[other], 60, reset)[reset:]
    noisy = clean + echo + np.random.default_rng(909+index).normal(0, 12, size)
    if abs(noisy).max() >= 32767:
        raise ValueError("混音削顶")
    mic = np.rint(noisy).astype("<i2")
    meta = dict(profile=profile, mode=mode, index=index, delay_ms=delay,
                far=far if len(f) else "", near=near, neg=neg, digit=digit,
                onset_ms=onset/16 if near else None, tail_ms=end/16 if near else None, reset_ms=reset/16 if reset else None,
                overlap_ms=max(0, min(end, start+len(f))-onset)/16,
                mic_sha=sha256(mic).hexdigest(), ref_sha=sha256(ref).hexdigest())
    return meta, ref, mic, reset


def decode(x, lane):
    channel = asr._Channel(mask_padding=True)
    events = []
    for n in range(0, len(x), BLOCK):
        t = (n+BLOCK)/16000
        channel.received_at = 100+t
        for pcm in channel.feed(x[n:n+BLOCK].tobytes()):
            if not pcm:
                continue
            a, b = channel.interval
            start = perf_counter()
            text = asr._decode(pcm, "zh", None)
            cost = (perf_counter()-start)*1000
            if text and not asr._weak_fragment(lane, text, pcm):
                events.append(dict(lane=lane, text=text, span=[a, b],
                                   ready_ms=round(t*1000), decode_ms=round(cost, 3)))
    if channel.flush():
        raise RuntimeError("尾静音不足")
    return events


def replay(events):
    test = test_capture07.CaptureTests()
    test.setUp()
    try:
        lane = test.start()
        for event in events:
            lane.heard(event["lane"], event["text"], tuple(event["span"]))
        test.stop()
        return [dict(text=e["turn"]["text"], speaker=e["turn"]["speaker"],
                     suspect=e.get("suspectedEcho", False))
                for e in test.turns() if e["channel"] == "mic"]
    finally:
        test.doCleanups()


def norm(text):
    return score.normalize(text).translate(str.maketrans("0123456789", "零一二三四五六七八九"))


def run():
    OUT.mkdir(parents=True, exist_ok=True)
    asr061.OUT = OUT  # 复用合成器，临时目录限定在本次输出下
    lib = library()
    asr._model = ((asr._SENSE, "zh"), asr._SENSE, asr._load_sense_voice("zh"))
    asr._decode(voice(CASES[0][0], 165).tobytes(), "zh", None)
    rows = []
    for profile in GAINS:
        for mode in MODES:
            for i in range(3):
                meta, ref, mic, reset = mixture(profile, mode, i)
                system = decode(ref, "system")
                for arm in ("AB" if len(rows)//2 % 2 == 0 else "BA"):
                    start = perf_counter()
                    signal = cancel(lib, mic, ref, reset) if arm == "B" else mic
                    dsp = (perf_counter()-start)*1000 if arm == "B" else 0
                    events = sorted(system + decode(signal, "mic"), key=lambda e:e["ready_ms"])
                    turns = replay(events)
                    rows.append(dict(**meta, arm=arm, events=events, turns=turns,
                                     dsp_ms=round(dsp, 4), blocks=len(ref)//BLOCK,
                                     output_sha=sha256(signal).hexdigest()))
            print(profile, mode, len(rows), flush=True)
    from scripts.aec09_report import report
    report(rows)
    (OUT/"rows.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    run()
