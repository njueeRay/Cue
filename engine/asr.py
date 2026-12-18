"""双路 16 kHz 单声道 PCM16LE 离线识别。所有回调都在后台线程执行。"""

from collections import deque
from collections.abc import Callable
from math import ulp
from os import getenv
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

import numpy as np


# 与 MCAudio.h 的输出格式一致。所有端点按完整的 20 ms 帧计数。
_RATE = 16_000
_PCM = np.dtype("<i2")
_FULL_SCALE = 1 << (_PCM.itemsize * 8 - 1)
_BYTES_PER_SECOND = _RATE * _PCM.itemsize
_FRAME_MS = 20
_SAMPLES = _RATE * _FRAME_MS // 1000
_FRAME = _SAMPLES * _PCM.itemsize
_VOICE_RMS = 150
_WEAK_MIC_RMS = 260
_SHORT_TEXT = 2
_PRE_ROLL = 200 // _FRAME_MS
_MIN_VOICED = 180 // _FRAME_MS
_END_SILENCE = 480 // _FRAME_MS
_MAX_FRAMES = 9000 // _FRAME_MS
_SPLIT_WINDOW = 2000 // _FRAME_MS
_SPLIT_PAUSE = 200 // _FRAME_MS
_GAP_SECONDS = 1.0
_LANES = ("mic", "system")
_MAX_PENDING = 3  # 双路共用，常态丢最早一段；finish 另保留每路一次收尾。
MIN_VOICE_SECONDS = _MIN_VOICED * _FRAME_MS / 1000
_TONE_SAMPLES = 2 * _SAMPLES
_HANN = np.hanning(_TONE_SAMPLES)
_HANN.flags.writeable = False
_TONE_POWER = 0.46
_TONE_FRACTION = 0.9

# 默认本机 SenseVoice，按语言缓存；本地 Whisper 覆盖或回退，禁止下载。
_SENSE, _WHISPER = "SenseVoice", "Whisper"
_SENSE_THREADS = 3
_WHISPER_THREADS = 4
_WHISPER_OPTIONS = dict(beam_size=1, temperature=0.0, condition_on_previous_text=False,
                        without_timestamps=True, max_new_tokens=128, vad_filter=True)
_WHISPER_VAD = dict(threshold=0.4, min_speech_duration_ms=160,
                    min_silence_duration_ms=400, speech_pad_ms=180)
_NO_SPEECH = 0.65
_MIN_LOGPROB = -1.1
_MAX_COMPRESSION = 2.4
_SNAPSHOT = (
    Path.home() / ".cache/huggingface/hub/models--Systran--faster-whisper-small"
    / "snapshots/536b0662742c02347bc0e980a01041f333bce120"
)
_SENSE_DIR = Path(__file__).resolve().parents[1] / ".cache" / "sensevoice"
_MODEL_SLOT = Condition()
_model_busy = False
_model = None
_CALLBACK = Callable[[str, str], None]


def _load_whisper(folder):
    folder = Path(folder).expanduser()
    # 缺少 tokenizer 时 faster-whisper 会尝试远程加载，必须提前拦截。
    for name in ("model.bin", "config.json", "tokenizer.json"):
        if not (folder / name).is_file():
            raise FileNotFoundError(name)
    from faster_whisper import WhisperModel

    return WhisperModel(
        str(folder), local_files_only=True, device="cpu", compute_type="int8",
        cpu_threads=_WHISPER_THREADS, num_workers=1,
    )


def _load_sense_voice(language):
    model = _SENSE_DIR / "model.int8.onnx"
    tokens = _SENSE_DIR / "tokens.txt"
    if not all(p.is_file() and p.stat().st_size for p in (model, tokens)):
        raise FileNotFoundError(_SENSE)
    import sherpa_onnx

    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model), tokens=str(tokens), language=language,
        use_itn=True, num_threads=_SENSE_THREADS,
    )


def _load_model(language, override):
    if not override:
        try:
            return _SENSE, _load_sense_voice(language)
        except (ImportError, OSError, RuntimeError, ValueError, AttributeError):
            pass
    return _WHISPER, _load_whisper(override or _SNAPSHOT)


def _ensure_model(language, override):
    """保留请求的缓存键，回退模型不会改变下一种语言的首选后端。"""
    global _model
    key = (_WHISPER, override) if override else (_SENSE, language)
    if _model is None or _model[0] != key:
        _model = None  # 先释放旧实例，再加载下一份权重。
        _model = (key, *_load_model(language, override))
    return _model[1]


def pcm_start(received, size):
    """宿主单调秒标记块末端。两路断流判定与分帧复用同一时基。"""
    return received - size / _BYTES_PER_SECOND


def interrupted(last, start):
    return last is not None and start - last >= _GAP_SECONDS


def _voiced_frames(block, threshold):
    """批量去直流。N²×方差 = N×平方和 − 和²，320 点 int16 两项均小于 2**47。"""
    frames = np.frombuffer(block, dtype=_PCM).reshape(-1, _SAMPLES)
    squares = np.einsum("ij,ij->i", frames, frames, dtype=np.int64)
    totals = frames.sum(axis=1, dtype=np.int64)
    return squares * _SAMPLES - totals * totals >= (threshold * _SAMPLES) ** 2


class _Channel:
    def __init__(self, *, mask_padding=False):
        self.tail = b""
        self.audio = bytearray()
        self._mask_padding = mask_padding
        self._leading = 0
        self.voiced = self.quiet = 0
        self.onset = self.offset = None
        self._pauses = []
        self.interval = None
        self.last_received = None
        self.received_at = None
        self.empty_end = 0
        self.on_empty = None

    def feed(self, pcm):
        received, self.received_at = self.received_at, None
        if not pcm:
            return
        if received is None:
            received = monotonic()
        # 到达时间近似块末端。用本块起点比较，避免大块回放被误切。
        start = pcm_start(received, len(pcm))
        if interrupted(self.last_received, start):
            yield self.flush()
        self.last_received = received
        # 常规整块零拷贝取帧。跨块只拼不齐的首帧，大回放也按单句上限分批。
        view = memoryview(pcm)
        remaining, trailing = divmod(len(self.tail) + len(view), _FRAME)
        # 块末可能还有不足 20 ms 的下一帧，它不属于已检测的有声区间。
        received -= trailing / _BYTES_PER_SECOND
        while remaining:
            count = 1 if self.tail else min(remaining, _MAX_FRAMES)
            take = count * _FRAME - len(self.tail)
            block = view[:take]
            if self.tail:
                block = memoryview(self.tail + block)
                self.tail = b""
            view = view[take:]
            for i, voiced in enumerate(_voiced_frames(block, _VOICE_RMS)):
                remaining -= 1
                self.audio.extend(block[i * _FRAME:(i + 1) * _FRAME])
                if voiced:
                    end = received - remaining * _FRAME / _BYTES_PER_SECOND
                    if not self.voiced:
                        self._leading = len(self.audio) - _FRAME
                        self.onset = end - _FRAME_MS / 1000
                        # 相邻硬切的同一采样边界会经过两次浮点减法。消除舍入
                        # 误差造成的假重叠，不平移真实的帧间抖动或停顿。
                        if self.interval and abs(self.onset - self.interval[1]) <= 2 * ulp(end):
                            self.onset = self.interval[1]
                    elif (self.quiet >= _SPLIT_PAUSE and self.voiced >= _MIN_VOICED
                          and len(self.audio) > (_MAX_FRAMES - _SPLIT_WINDOW) * _FRAME):
                        # 记录停顿中点及两侧原始时钟。只在 9 秒硬切撞上语音时使用。
                        cut = len(self.audio) - (1 + self.quiet // 2) * _FRAME
                        self._pauses.append((cut, self.voiced, self.offset, end - _FRAME_MS / 1000,
                                             self.quiet))
                    self.offset = end
                    self.voiced += 1
                    self.quiet = 0
                elif self.voiced:
                    self.quiet += 1
                else:
                    del self.audio[:-_PRE_ROLL * _FRAME]
                if self.quiet >= _END_SILENCE or len(self.audio) >= _MAX_FRAMES * _FRAME:
                    yield self._split_at_pause() if voiced and self._pauses else self.finish()
        if view:
            self.tail += view

    def _segment(self, size, quiet):
        # 授权按有声帧起止判断。保留解码所需的等长静音，区间外的低能量原声
        # （含预卷、尾静音及 flush 的残帧）不能进模型。区间内的停顿原样保留。
        if self._mask_padding:
            trailing = quiet * _FRAME + size % _FRAME
            self.audio[:self._leading] = bytes(self._leading)
            self.audio[size - trailing:size] = bytes(trailing)
        return bytes(memoryview(self.audio)[:size])

    def _split_at_pause(self):
        # 后半段留在当前声道，防止硬切后不足 180 ms 的尾字被丢弃。
        for cut, count, end, onset, quiet in reversed(self._pauses):
            if self.voiced - count < _MIN_VOICED:
                continue
            self._pauses.clear()
            # 停顿按帧从中间切开，奇数帧多出的那帧属于上一句。
            pcm = self._segment(cut, quiet - quiet // 2)
            del self.audio[:cut]
            self._leading = (quiet // 2) * _FRAME
            self.interval = self.onset, end
            self.onset = onset
            self.voiced -= count
            return pcm
        return self.finish()

    def finish(self):
        # 自动断句时 tail 属于下一段。
        pcm = self._segment(len(self.audio), self.quiet) if self.voiced >= _MIN_VOICED else None
        if not pcm and self.offset is not None:
            self.empty_end = self.offset
        self.interval = (self.onset, self.offset) if pcm else None
        self._pauses.clear()
        self.onset = self.offset = None
        self.audio.clear()
        self.voiced = self.quiet = 0
        return pcm

    def flush(self):
        self.audio.extend(self.tail[:len(self.tail) // _PCM.itemsize * _PCM.itemsize])
        self.tail = b""
        self.last_received = None
        return self.finish()


def _pure_tone(samples):
    # 40 ms 汉宁窗。纯音即使频率落在两个频点之间，峰值仍占约一半能量。
    frames = samples[:len(samples) // _TONE_SAMPLES * _TONE_SAMPLES].reshape(-1, _TONE_SAMPLES)
    active = frames.std(axis=1) >= _VOICE_RMS / _FULL_SCALE
    if not active.all():
        frames = frames[active]
    if not len(frames):
        return True
    # 首尾两窗可能各有一半是静音，不能用来判断频谱集中度。
    if len(frames) >= 5:
        frames = frames[1:-1]
    centered = frames - frames.mean(axis=1, keepdims=True)
    power = np.abs(np.fft.rfft(centered * _HANN, axis=1))
    np.square(power, out=power)
    peak = power.argmax(axis=1)
    stable = np.abs(peak - np.median(peak)) <= 1
    concentrated = power.max(axis=1) > _TONE_POWER * power.sum(axis=1)
    return (stable & concentrated).mean() >= _TONE_FRACTION


def _decode_whisper(model, samples, language):
    segments, _ = model.transcribe(
        samples, language=language, **_WHISPER_OPTIONS, vad_parameters=_WHISPER_VAD.copy(),
    )
    text = "".join(
        seg.text for seg in segments
        if seg.no_speech_prob < _NO_SPEECH and seg.avg_logprob >= _MIN_LOGPROB
        and seg.compression_ratio <= _MAX_COMPRESSION
    ).strip()
    return text if any(c.isalnum() for c in text) else ""


def _decode(pcm, language, override):
    samples = np.frombuffer(pcm, dtype=_PCM).astype(np.float32)
    samples /= _FULL_SCALE
    if _pure_tone(samples):
        return ""
    # 等待期间另一场会话可能切换了模型，推理前再次核对。
    backend = _ensure_model(language, override)
    model = _model[2]
    if backend == _WHISPER:
        return _decode_whisper(model, samples, language)
    stream = model.create_stream()
    stream.accept_waveform(_RATE, samples)
    model.decode_stream(stream)
    text = stream.result.text.strip()
    return text if any(c.isalnum() for c in text) else ""


def _weak_fragment(channel, text, pcm):
    # 仅过滤麦克风中紧贴能量阈值的极短片段。
    if channel != "mic" or sum(ch.isalnum() for ch in text) > _SHORT_TEXT:
        return False
    n = len(pcm) // _FRAME * _FRAME
    if not n:
        return False
    return not _voiced_frames(memoryview(pcm)[:n], _WEAK_MIC_RMS).any()


class WhisperASR:
    """默认使用本地 SenseVoice，缺失时或指定 CUE_MODEL_DIR 时使用 Whisper。

    flush 后仍可送帧。finish 后忽略新帧，排空时发 finished。
    close 随时取消未交付的结果，不等待正在进行的推理或回调。
    """

    def __init__(self, on_text: _CALLBACK, on_status: _CALLBACK, language: str = "zh", *,
                 timed=False, mask_padding=False):
        self._on_text = on_text
        self._timed = timed
        self._on_status = on_status
        self._language = language
        self._override = getenv("CUE_MODEL_DIR")
        self._channels = {name: _Channel(mask_padding=mask_padding) for name in _LANES}
        self._cv = Condition()
        self._pending = deque(maxlen=_MAX_PENDING + len(_LANES))
        # 麦克风可先解码。保留队列及在途任务所需的系统有声区间，不留音频副本。
        self._system_voice = deque(maxlen=self._pending.maxlen + 1)
        self._dropped = 0
        self._finishing = False
        self._closed = False
        self._worker = Thread(target=self._run, name="offline-asr", daemon=True)
        self._worker.start()

    def _input_stream(self, channel):
        if not self._channels or self._finishing:
            return None
        if channel not in self._channels:
            raise ValueError("channel 必须是 mic 或 system")
        return self._channels[channel]

    def feed(self, channel: str, pcm: bytes) -> None:
        with self._cv:
            stream = self._input_stream(channel)
            if stream is None:
                return
            for audio in stream.feed(pcm):
                self._enqueue(channel, audio)

    def discontinuity(self, channel: str) -> None:
        """断流或重连时仅送出该路已有语音，后续帧从新段开始。"""
        with self._cv:
            stream = self._input_stream(channel)
            if stream is not None:
                self._enqueue(channel, stream.flush())

    def system_intervals(self):
        """含尚未断句的系统声。读快照不需要等待解码或强制 flush。"""
        with self._cv:
            intervals = tuple(self._system_voice)
            stream = self._channels.get("system")
            if stream and stream.onset is not None:
                intervals += ((stream.onset, stream.offset),)
            return intervals

    def flush(self) -> None:
        with self._cv:
            if not self._closed and not self._finishing:
                self._flush()

    def _flush(self):
        for channel, stream in self._channels.items():
            self._enqueue(channel, stream.flush())

    def finish(self) -> None:
        """停止接收，异步排空两路语音后发送一次 finished。"""
        with self._cv:
            if self._closed or self._finishing:
                return
            self._finishing = True
            self._flush()
            self._cv.notify()

    def close(self) -> None:
        with self._cv:
            if self._closed:
                return
            self._closed = True
            self._on_text = self._on_status = None
            for stream in self._channels.values():
                stream.on_empty = None
            self._pending.clear()
            self._system_voice.clear()
            self._channels.clear()
            self._cv.notify_all()
        # 新旧会话重叠时，等待模型的旧线程无需等另一场推理完成。
        with _MODEL_SLOT:
            _MODEL_SLOT.notify_all()

    def _enqueue(self, channel, audio):
        if audio:
            # 收尾时最多额外加入两路尾音，不能挤掉已接收的语音。
            if not self._finishing and len(self._pending) >= _MAX_PENDING:
                self._dropped += 1
                lane, _, span = self._pending.popleft()
                stream = self._channels[lane]
                stream.empty_end = max(stream.empty_end, span[1])
            interval = self._channels[channel].interval
            if channel == "system":
                self._system_voice.append(interval)
            self._pending.append((channel, audio, interval))
            self._cv.notify()

    def _emit(self, callback, *args):
        if not self._closed:
            try:
                callback(*args)
            except Exception:
                # 消费者异常不能中断识别线程，也不能把回调内容写入日志。
                pass

    def _with_model(self, fn, *args):
        global _model_busy
        with _MODEL_SLOT:
            _MODEL_SLOT.wait_for(lambda: self._closed or not _model_busy)
            if self._closed:
                return None
            _model_busy = True
        try:
            return fn(*args)
        finally:
            with _MODEL_SLOT:
                _model_busy = False
                _MODEL_SLOT.notify_all()

    def _run(self):
        try:
            self._recognize()
        finally:
            self.close()

    def _recognize(self):
        self._emit(self._on_status, "loading", "正在加载本地语音模型")
        if self._closed:
            return
        try:
            backend = self._with_model(_ensure_model, self._language, self._override)
            if self._closed:
                return
        except Exception as exc:
            message = f"本地语音模型加载失败（{type(exc).__name__}），请检查 CUE_MODEL_DIR"
            self._emit(self._on_status, "error", message)
            with self._cv:
                self._channels.clear()
                self._pending.clear()
                self._cv.wait_for(lambda: self._closed or self._finishing)
            self._emit(self._on_status, "finished", "")
            return
        self._emit(self._on_status, "ready", f"离线语音识别已就绪（{backend}）")
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._closed or self._pending or self._finishing)
                if self._closed:
                    return
                if not self._pending:
                    break
                channel, audio, interval = self._pending.popleft()
                stream = self._channels[channel]
                dropped, self._dropped = self._dropped, 0
            if dropped:
                self._emit(self._on_status, "warning", f"识别积压，丢弃了最早的 {dropped} 段语音")
            try:
                # 包括消费惰性 segments，避免新旧会话并行占用推理内存。
                text = self._with_model(_decode, audio, self._language, self._override)
                if self._closed:
                    return
            except Exception as exc:
                # Session 会在 error 时关闭整场识别。单段失败仍可处理后续语音。
                self._emit(self._on_status, "warning", f"{channel} 单段识别失败（{type(exc).__name__}）")
                text = ""
            if not text or _weak_fragment(channel, text, audio):
                # 与短片段及积压丢段串行更新，在队列锁外通知，允许回调重入 close。
                with self._cv:
                    stream.empty_end = max(stream.empty_end, interval[1])
                    on_empty = stream.on_empty
                if on_empty:
                    self._emit(on_empty, interval[1])
                    del on_empty
            elif self._timed:
                self._emit(self._on_text, channel, text, interval)
            else:
                self._emit(self._on_text, channel, text)
            del audio  # 空闲时不保留上一整段 PCM。
        self._emit(self._on_status, "finished", "")
