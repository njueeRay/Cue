"""Use an isolated Chrome profile and afplay to check the same speech in a real tap."""
import argparse
import base64
import json
import re
from pathlib import Path
from shutil import which
from subprocess import DEVNULL, Popen, run
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
OUTPUT = ROOT / "output"


def events(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.endswith("}")]


def fixture(folder, phrase=None):
    from engine.live_check import REFERENCE
    run(["/usr/bin/say", "-v", "Tingting", "-o", "reference.aiff", phrase or REFERENCE], cwd=folder, check=True)
    run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0xbf5636:s=320x120:r=24",
         "-i", "reference.aiff", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-shortest", "clip.mp4"], cwd=folder, check=True)
    (folder / "check.html").write_text("""<!doctype html><meta charset=utf-8><title>Cue · 播放测试</title>
        <style>body{background:#faf9f5;color:#342f2b;text-align:center;font:18px system-ui}</style>
        <p>正在验证浏览器播放</p><video autoplay controls src="clip.mp4"
        onended="document.querySelector('p').textContent='视频已播完'"></video>""")
    # Decode the MP4 bytes locally with Chrome's Web Audio API without opening
    # an audio output or relying on the computer's capture permissions.
    encoded = base64.b64encode((folder / "clip.mp4").read_bytes()).decode("ascii")
    (folder / "decode.html").write_text("""<!doctype html><meta charset=utf-8>
        <body><output></output><script>
        const context = new OfflineAudioContext(1, 48000*5, 48000);
        const bytes = Uint8Array.from(atob('""" + encoded + """'), ch => ch.charCodeAt(0));
        // Keep the virtual clock ticking while Chrome's audio worker decodes.
        const pulse = setInterval(() => {}, 1);
        context.decodeAudioData(bytes.buffer).then(buffer => {
          clearInterval(pulse);
          const samples = buffer.getChannelData(0);
          let power = 0;
          for (let s of samples) power += s*s;
          let binary = '';
          const bytes = new Uint8Array(samples.buffer, samples.byteOffset, samples.byteLength);
          for (let i=0; i<bytes.length; i+=8192)
            binary += String.fromCharCode(...bytes.subarray(i, i+8192));
          document.querySelector('output').textContent =
            JSON.stringify([buffer.duration, Math.sqrt(power/samples.length), buffer.sampleRate, btoa(binary)]);
        });
        </script></body>""")


def verify_decode(folder):
    for attempt in range(3):
        proc = run([str(CHROME), "--headless=new", "--user-data-dir=" + str(folder / "decode-profile"),
                    "--no-first-run", "--disable-background-networking", "--virtual-time-budget=8000",
                    "--dump-dom", (folder / "decode.html").as_uri()], capture_output=True, timeout=25, check=True)
        match = re.search(rb"<output>([^<]+)</output>", proc.stdout)
        if match:
            break
    else:
        raise SystemExit("Browser decoder did not report an audio track")
    duration, rms, rate, raw = json.loads(match[1])
    if rate != 48000:
        raise SystemExit("Unexpected browser sampling rate")
    print(f"Chrome offline decode duration={duration:.3f}s RMS={rms:.4f}", flush=True)
    if duration < 1 or rms < .005:
        raise SystemExit("Decoded video is silent or incomplete")
    return base64.b64decode(raw, validate=True)


def check(folder):
    OUTPUT.mkdir(exist_ok=True)
    old = set(OUTPUT.glob("live-*.jsonl"))
    run(["open", "-n", str(ROOT / "build/Cue.app"), "--args", "--playback-check"], check=True)
    deadline = time.monotonic() + 40
    path = None
    while time.monotonic() < deadline:
        time.sleep(.15)
        if not path:
            path = next((p for p in set(OUTPUT.glob("live-*.jsonl")) - old
                         if any(r.get("playback_only") for r in events(p))), None)
            if not path:
                continue
            print(path.name, flush=True)
        rows = events(path)
        if any(e["event"] in ("released", "stopped") or e.get("state") == "error" for e in rows):
            raise SystemExit("No active tap. See the device status in the diagnostic.")
        if any(e["event"] == "video" for e in rows):
            break
    else:
        raise SystemExit("No system sound device ready before deadline")
    started = next(e["ms"] for e in rows if e["event"] == "started")
    if rows[-1]["ms"] - started > 9000:
        raise SystemExit("Too little time left after device authorization. Run again.")
    print("Chrome", flush=True)
    chrome = Popen([str(CHROME), "--user-data-dir=" + str(folder / "profile"),
                    "--disable-background-networking", "--no-first-run", "--no-default-browser-check",
                    "--autoplay-policy=no-user-gesture-required", "--window-size=490,300",
                    "--app=" + (folder / "check.html").as_uri()], stdout=DEVNULL, stderr=DEVNULL)
    try:
        # Require a separate ASR endpoint before the afplay control.
        for _ in range(80):
            time.sleep(.1)
            if any(r["event"] == "stopped" or (r["event"] == "decoded" and r.get("reference") == 100)
                   for r in events(path)):
                break
        time.sleep(.4)
    finally:
        if chrome.poll() is None:
            chrome.terminate()
        chrome.wait(timeout=4)
    before = events(path)
    if any(r["event"] == "stopped" for r in before):
        raise SystemExit("Probe stopped before control")
    print("afplay", flush=True)
    run(["/usr/bin/afplay", str(folder / "reference.aiff")], check=True)
    for _ in range(160):
        rows = events(path)
        if any(r["event"] == "released" for r in rows):
            break
        time.sleep(.15)
    # Identical phrases less than four seconds apart can be collapsed by Session.
    for name, group in (("browser", before), ("afplay", rows[len(before):])):
        matches = [e for e in group if e["event"] == "decoded" and e["channel"] == "system" and e["reference"] == 100]
        print(name, "matches", len(matches), [e["ms"] for e in matches], flush=True)
        if not matches:
            raise SystemExit(name + " speech was not verified")
    if (any(e.get("online") or e.get("channel") == "mic" for e in rows)
            or not any(e["event"] == "released" for e in rows)):
        raise SystemExit("Unexpected device, online state or release status")
    print("Playback passed", flush=True)


if __name__ == "__main__":
    if not CHROME.is_file() or not which("ffmpeg"):
        raise SystemExit("This check requires local Google Chrome and ffmpeg.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decode-only", action="store_true", help="No playback, no tap")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cue-playback-") as directory:
        folder = Path(directory)
        fixture(folder)
        verify_decode(folder)
        if not args.decode_only:
            check(folder)
