"""采音、识别器生命周期、回声处理与转写窗口。生成与选句由调用方负责。"""
import base64
import math
import re
import threading
import time
from bisect import bisect_right
from collections import deque
from itertools import islice
from sys import float_info

from .history import History

TRIVIAL = re.compile(r"[\W_]+")
SOURCES = {"both", "mic", "system", "text"}
# 沿用七字下限与 150 ms 接话边界。短句和时间错开的复述只能提示，不能裁掉。
_ECHO_MIN_CHARS = 7
_ECHO_EDGE_SECONDS = .15
_ECHO_WAIT_SECONDS = .32  # 原双路解码竞态窗口，不延长分帧或静音端点
# 100 ms 块在宿主逐包校时。只允许相邻可信块内侧有 1 ms（16 个样本）抖动。
_BLOCK_JITTER_SECONDS = .001
_BREAK = re.compile(r"[。？！、；?!;…\n]|[，,.:：](?!\d)")


def normalize(text):
    return TRIVIAL.sub("", text.casefold())


def speech_key(text):
    # 只忽略断句标点；词界、否定、币种、符号、小数及百分比全部按原文核对。
    return tuple(_BREAK.sub("", text.casefold()).split())


def _overlap(first, second):
    return min(first[1], second[1]) - max(first[0], second[0])


def _aligned(first, second):
    return _overlap(first, second) >= .65 * min(first[1]-first[0], second[1]-second[0])


def without_playback(mic, remote):
    """Only trim time-aligned playback. Keep disagreements and later repetitions."""
    one, (a, b) = mic
    two, (c, d) = remote
    overlap = _overlap(mic[1], remote[1])
    if overlap < .3 or not _aligned(mic[1], remote[1]) or abs(a-c) > _ECHO_EDGE_SECONDS:
        return one
    x, y = normalize(one), normalize(two)
    if min(len(x), len(y)) < _ECHO_MIN_CHARS:
        return one
    reference = speech_key(two)
    if abs(b-d) <= _ECHO_EDGE_SECONDS and speech_key(one) == reference:
        return ""
    if b > d + _ECHO_EDGE_SECONDS and len(x) > len(y) and x.startswith(y):
        # 必须存在独立的接话边界。没有词级时钟时不能猜测数值、单位、缩写的切点。
        for boundary in _BREAK.finditer(one):
            if speech_key(one[:boundary.start()]) == reference:
                return one[boundary.end():].lstrip(" ，。？！、：；,.?!:;…\n\t")
    return one


def clean(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


class CaptureRuntime:
    TURN_LIMIT = 300
    REQUIRE_AUDIO_SPAN = False  # 旧诊断协议仍兼容只回传文字的识别器

    def __init__(self, emit, *, recognizer=None, delay=.24, history=None, clock=time.monotonic):
        self._now = clock
        self.emit = emit
        self.deferred_mic = {}
        self.played = deque(maxlen=6)
        self.system_gaps = deque(maxlen=64)
        self._unverified = deque(maxlen=self.system_gaps.maxlen)
        self._asr_open = False
        self.recognizer = recognizer
        self.lock = threading.RLock()
        self.delay = delay
        self.active = False
        self.authenticated = None
        self.history = history or History()
        self.probing = False
        self.sid = 0
        self.asr = self.timer = self.drain_timer = None
        self.serial = 0
        self.cancel = threading.Event()
        self.turns = deque(maxlen=self.TURN_LIMIT)
        self.reset()

    def send(self, event, **data):
        self.emit({"event": event, "sid": self.sid, **data})

    def invalidate(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        self.cancel.set()
        self.serial += 1

    def reset(self):
        self.invalidate()
        self.active = False
        if self.drain_timer:
            self.drain_timer.cancel()
            self.drain_timer = None
        self._close_asr()
        for timer, _ in self.deferred_mic.values():
            timer.cancel()
        self.deferred_mic.clear()
        self.played.clear()
        self.system_gaps.clear()
        self._lane_at = {}
        self._unverified.clear()
        # 每路与 Workspace 按键回溯同样保留 512 块，足够覆盖 9 秒长句及排队。
        self._clock_frames = {lane: deque(maxlen=512) for lane in ("mic", "system")}
        self.turns.clear()
        self.count = 0
        self.last_spoken = None
        self.turn_times = {}
        self.turn_starts = {}
        self.turn_channels = {}
        self.turn_epochs = {}
        self.turn_echoes = set()
        self._epoch = 0
        self._boundaries = []
        self.save_failed = False
        self.asr_issues = 0
        self.keep = False
        self.saved_turns = []
        self.source = "text"
        self.draining = self.auto = False
        self.focus_id = 0
        self.sid += 1

    def history_command(self, cmd, msg):
        try:
            if cmd == "read":
                self.send("record", record=self.history.read(msg["id"]))
            else:
                if cmd == "delete":
                    self.history.delete(msg["id"])
                self.send("history", items=self.history.list_sessions())
        except (KeyError, OSError, ValueError, TypeError):
            self.send("notice", message="本机记录不可用，请检查文件权限。")

    def open_asr(self, language):
        # 恢复时更换采集代数并重开识别，保留之前的转写。
        self.system_gaps.clear()
        self._capture_start = self._now()
        self._boundaries.clear()
        self._mark_boundary(-math.inf)
        self._lane_at = {}
        self._unverified.clear()
        for frames in self._clock_frames.values():
            frames.clear()
        self._first_mic = None
        # 保存成功后，上一段窗口外的时间索引不再参与排序。暂停或重试仍需保留。
        if not self.saved_turns and len(self.turn_times) > len(self.turns):
            for index in (self.turn_times, self.turn_starts):
                keep = {t["id"]: index[t["id"]] for t in self.turns}
                index.clear()
                index.update(keep)
        if self.source != "text":
            sid = self.sid
            self._asr_open = True
            try:
                factory = self.recognizer
                if factory is None:
                    from .asr import WhisperASR
                    factory = WhisperASR
                with self.lock:
                    self.asr = factory(lambda ch, text, span=None: self.heard(sid, ch, text, span),
                                       lambda state, message: self.status(sid, state, message),
                                       language="en" if language == "en" else "zh",
                                       **({"timed": True, "mask_padding": self.REQUIRE_AUDIO_SPAN}
                                          if self.recognizer is None else {}))
                    # 识别器也可能在构造返回前同步上报 error。
                    if not self._asr_open:
                        self._close_asr()
            except Exception:
                self.status(sid, "error", "语音模块未能启动，仍可输入文字")

    def _close_asr(self):
        # 先隔离回调，close 抛错或重入也不能阻断 stopped 或污染下一段。
        self._asr_open = False
        asr, self.asr = self.asr, None
        if asr is not None:
            try:
                asr.close()
            except Exception:
                self.asr_issues += 1
                self.send("asr", state="warning", message="语音模块释放异常")

    def status(self, sid, state, message):
        with self.lock:
            if sid != self.sid or not self._asr_open or not (self.active or self.draining):
                return
            if state == "finished":
                if self.draining:
                    self.finish(sid)
                    return
                state, message = "error", "语音识别意外结束，仍可输入文字"
            if state in ("warning", "error"):
                self.asr_issues += 1
            self.send("asr", state=state, message=message)
            if state == "error":
                if self.draining:
                    self.finish(sid)
                else:
                    self.release_asr()

    def _system_missing(self):
        return bool(self.system_gaps) and self.system_gaps[-1][1] == math.inf

    def _mark_boundary(self, at):
        # 不同通道的断点也可能乱序到达。每次恢复创建新代次，不能用回调时
        # 的当前设备代替片段所在的设备。与断流历史使用相同上限。
        i = bisect_right(self._boundaries, (at, self._epoch))
        if i and self._boundaries[i-1][0] == at:
            return
        self._epoch += 1
        self._boundaries.insert(i, (at, self._epoch))
        del self._boundaries[:-self.system_gaps.maxlen]

    def _capture_epoch(self, start, end):
        i = bisect_right(self._boundaries, (start, self._epoch))
        if not i or i < len(self._boundaries) and self._boundaries[i][0] < end:
            return None  # 跨断点或早于保留窗口的片段单独展示，不参与回声删除
        return self._boundaries[i-1][1]

    def _trusted_interval(self, channel, start, end) -> bool:
        """原话入窗时核验完整采集区间。身份更正和迟到回调都不能补足时钟证据。"""
        if (channel not in ("mic", "system") or type(start) not in (int, float)
                or type(end) not in (int, float) or not 0 <= start < end <= self._now()):
            return False
        if any(lane == channel and start < b and a < end for lane, a, b in self._unverified):
            return False
        if not self._lane_at:
            # 直接注入带区间的原话时没有 PCM。正式识别必须先有该路的采集证据。
            return self.source == "text" or self.recognizer is not None
        if start < self._capture_start or start < self._boundaries[0][0]:
            return False
        # 不能从「未命中不可信记录」推断可信。检查每块的正向覆盖，gap 是零长断点。
        covered = None
        for a, b, reliable in self._clock_frames[channel]:
            if b <= start or a >= end:
                continue
            if not reliable:
                return False
            if covered is None:
                if a - start > 2 * math.ulp(b):  # 首帧仅容忍分帧回算的舍入
                    return False
            elif abs(a - covered) > _BLOCK_JITTER_SECONDS + 2 * math.ulp(b):
                return False
            covered = b
        return covered is not None and covered >= end

    def _mic_speaker(self, span):
        if self.source != "both" or (self.REQUIRE_AUDIO_SPAN and not span):
            return "room"
        if span and self._capture_epoch(*span) is None:
            return "room"
        if not self.system_gaps:
            return "me"
        # 与 asr._Channel.feed 同一时基，单位为单调秒。解码和回声等待
        # 可以跨越多次重连，按发声区间与断流区间的交集判定。
        if not span:
            # 仅旧协议在缺少区间时沿用回调时的声道状态。
            return "room" if self._system_missing() else "me"
        start, end = span
        if len(self.system_gaps) == self.system_gaps.maxlen and start < self.system_gaps[0][0]:
            return "room"  # 过旧的片段无法再核实系统声道覆盖情况
        if any(start < resumed and end > lost for lost, resumed in self.system_gaps):
            return "room"
        return "me"

    def _pending_system(self, span):
        """系统有声区间只能说明文字可能还在路上，不能证明两路同文。"""
        if not hasattr(type(self.asr), "system_intervals"):
            return False
        decoded = {interval for _, interval in self.played}
        return any(interval not in decoded and _aligned(span, interval)
                   for interval in self.asr.system_intervals())

    def _mic_overlap(self, words, span):
        """返回 (归属不确定, 疑似回声)。保留原话，由 Workspace 决定是否手选。"""
        # 双路模式仅收到麦克风、连系统首帧或系统原话都没有时，不能核实身份。
        ambiguous = self.REQUIRE_AUDIO_SPAN and not self.played and "system" not in self._lane_at
        epoch = self._capture_epoch(*span)
        for other, interval in self.played:
            if _overlap(span, interval) <= 0:
                continue
            if words == speech_key(other):
                if epoch is not None and self._capture_epoch(*interval) == epoch and _aligned(span, interval):
                    return True, True
                ambiguous = True
            # 两人确实可能同时说不同的话。不能因金额、否定或一个字的差异删句。
            if _aligned(span, interval) and abs(span[1] - interval[1]) <= _ECHO_EDGE_SECONDS:
                ambiguous = True
        return ambiguous or self._pending_system(span), False

    def _recheck_mic(self, text, span):
        # 超过等待窗口才解出系统文字时，只补证据标记，不撤回原话或覆盖用户修订。
        epoch = self._capture_epoch(*span)
        if epoch is None:
            return
        words = speech_key(text)
        for turn in islice(reversed(self.turns), self.played.maxlen):
            i = turn["id"]
            if (self.turn_channels[i] != "mic" or self.turn_epochs[i] != epoch
                    or i in self.turn_echoes or "original" in turn):
                continue
            interval = self.turn_starts[i], self.turn_times[i]
            if _aligned(interval, span) and speech_key(turn["text"]) == words:
                self.turn_echoes.add(i)
                turn["speaker"] = "room"
                if self.keep:
                    turn["suspectedEcho"] = True
                self._project(turn)

    def commit_mic(self, sid, phrase, *, matched_only=False):
        with self.lock:
            if self.sid != sid or phrase not in self.deferred_mic:
                return
            timer, speaker = self.deferred_mic[phrase]
            text, span = phrase
            epoch = self._capture_epoch(*span)
            if self._mic_speaker(span) == "room":
                speaker = "room"
            for ref in reversed(self.played):
                if speaker != "room" and self._capture_epoch(*ref[1]) == epoch:
                    text = without_playback(phrase, ref)
                # 短句只标记、不裁切。两路已有文字就交付，异文插话也应立即参与分段。
                if text != phrase[0] or (_aligned(span, ref[1]) and (
                        speech_key(text) == speech_key(ref[0])
                        or self.REQUIRE_AUDIO_SPAN and len(normalize(text)) < _ECHO_MIN_CHARS)):
                    break
            else:
                if matched_only:
                    return
            del self.deferred_mic[phrase]
            timer.cancel()
            if text != phrase[0]:
                self.send("echo", channel="mic", partial=bool(text))
            if text:
                self.append(speaker, text, "mic", span=span)

    def heard(self, sid, channel, text, span=None):
        with self.lock:
            if sid != self.sid or not self._asr_open or not (self.active or self.draining):
                return
            if span is not None:
                if (isinstance(span, (tuple, list)) and len(span) == 2
                        and all(type(t) in (int, float) and 0 <= t <= float_info.max for t in span)
                        and span[0] < span[1]):
                    span = tuple(span)
                else:
                    span = None
            text = clean(text, 1000)
            if (not text or channel not in ("mic", "system")
                    or self.source not in ("both", channel)):
                return
            speaker = self._mic_speaker(span) if channel == "mic" else "other"
            if self.source == "both" and span:
                phrase = (text, span)
                if channel == "system":
                    self.played.append(phrase)
                    if self.REQUIRE_AUDIO_SPAN:
                        self._recheck_mic(text, span)
                    # 旧协议按到达顺序追加。Workspace 按采集时刻展示，不能让
                    # 乱序到达的无关下一句抢在真正的系统回调前释放麦克风。
                    for pending in list(self.deferred_mic):
                        if not self.REQUIRE_AUDIO_SPAN and pending[1][1] <= span[1]:
                            self.commit_mic(sid, pending, matched_only=pending[1][1] > span[0])
                    self.append(speaker, text, channel, span=span)
                    # 麦克风尾音较晚时，先发系统原话，再发剔除回声后的接话。
                    for pending in list(self.deferred_mic):
                        if self.REQUIRE_AUDIO_SPAN or pending[1][1] > span[1]:
                            self.commit_mic(sid, pending, matched_only=True)
                    return
                no_reference = ("system" not in self._lane_at
                                and not any(_overlap(span, ref) > 0 for _, ref in self.played))
                if (len(normalize(text)) >= _ECHO_MIN_CHARS
                        or self.REQUIRE_AUDIO_SPAN and (no_reference or self._pending_system(span))):
                    if phrase in self.deferred_mic:
                        return
                    # 背压时先交付最早的待定句，避免每次回调都保留一个等待线程。
                    if len(self.deferred_mic) >= self.played.maxlen:
                        self.commit_mic(sid, next(iter(self.deferred_mic)))
                    timer = threading.Timer(_ECHO_WAIT_SECONDS, self.commit_mic, (sid, phrase))
                    timer.daemon = True
                    self.deferred_mic[phrase] = (timer, speaker)
                    self.commit_mic(sid, phrase, matched_only=True)
                    if phrase in self.deferred_mic:
                        timer.start()
                    return
            self.append(speaker, text, channel, span=span)

    def _seen(self, channel, span, epoch, words):
        # 只核对竞态窗口内同一采集片段。交叠、复述和无时钟的原话不可按文案删。
        for turn in islice(reversed(self.turns), self.played.maxlen):
            i = turn["id"]
            if (self.turn_channels[i] == channel and self.turn_epochs[i] == epoch
                    and (self.turn_starts[i], self.turn_times[i]) == span
                    and speech_key(turn.get("original", turn["text"])) == words):
                return True
        return False

    def append(self, speaker, text, channel="typed", *, span=None, action=None):
        key = normalize(text)
        if not key:
            return
        now = self._now()
        start, end = span or (now, now)
        epoch = self._capture_epoch(start, end)
        words = speech_key(text)
        if span and channel != "typed" and self._seen(channel, span, epoch, words):
            return
        if not self.REQUIRE_AUDIO_SPAN:
            if self.last_spoken and channel != "typed":
                lane, last_key, at, previous, prior_epoch = self.last_spoken
                if (lane == channel and last_key == words and epoch == prior_epoch
                        and not (span and previous) and now - at < 4):
                    return
            self.last_spoken = (channel, words, now, span, epoch)
        self.count += 1
        if channel == "mic" and self.source == "both" and span:
            ambiguous, suspect = self._mic_overlap(words, span)
            if ambiguous:
                speaker = "room"
            if suspect:
                self.turn_echoes.add(self.count)
        turn = {"id": self.count, "speaker": speaker, "text": text}
        if len(self.turns) == self.turns.maxlen:
            expired = self.turns[0]["id"]
            self.turn_channels.pop(expired, None)
            self.turn_epochs.pop(expired, None)
            self.turn_echoes.discard(expired)
            if not self.saved_turns or expired < self.saved_turns[0]["id"]:
                self.turn_times.pop(expired, None)
                self.turn_starts.pop(expired, None)
        if epoch is None or (self.REQUIRE_AUDIO_SPAN and channel != "typed" and not span):
            self._epoch += 1
            epoch = self._epoch
        # on_turn 前完成索引。采集元数据不混入历史和发给模型的原话。
        self.turn_epochs[self.count] = epoch
        self.turn_channels[self.count] = channel
        self.turn_starts[self.count] = start
        self.turn_times[self.count] = end
        self.turns.append(turn)
        if self.keep:
            self.saved_turns.append(turn)
        self.on_turn(turn, channel, action, key)

    def ordered(self, turns):
        return sorted(turns, key=lambda t: (self.turn_starts[t["id"]], t["id"]))

    def release_asr(self):
        self._asr_open = False
        for phrase in list(self.deferred_mic):
            self.commit_mic(self.sid, phrase)
        self._close_asr()
        self.played.clear()
        self.system_gaps.clear()
        self.draining = False
        if self.drain_timer:
            self.drain_timer.cancel()
            self.drain_timer = None

    def _track_audio(self, channel, received, size):
        from .asr import MIN_VOICE_SECONDS, interrupted, pcm_start

        start = pcm_start(received, size)
        last = self._lane_at.get(channel)
        if interrupted(last, start):
            self._mark_boundary(last)
        if self.source != "both":
            return
        # 静音块可证明通路有效。设备停止回调却没有发送 gap 时，用另一
        # 路持续到达的音频判定缺帧，避免把断流期间的混合声记为本人。
        if channel == "mic" and self._first_mic is None:
            self._first_mic = start
        last = self._lane_at.get("system")
        if not self._system_missing():
            if interrupted(last, start):
                self._mark_boundary(last)
                self.system_gaps.append((last, math.inf))
            elif (last is None and self._first_mic is not None
                  and received - self._first_mic >= MIN_VOICE_SECONDS):
                # 双路首块可先后到达。系统声道落后到足以形成一条最短语音
                # 时，启动期间已经无法核实归属。
                self.system_gaps.append((self._first_mic, math.inf))
        if channel == "system" and self._system_missing():
            self.system_gaps[-1] = (self.system_gaps[-1][0], received)
            self._mark_boundary(received)

    def _audio_input(self, cmd, msg):
        channel = msg.get("channel")
        if cmd != "flush" and channel not in ("system", "mic"):
            return
        invalid = False
        if cmd in ("pcm", "gap"):
            now = self._now()
            received = msg.get("receivedAt")
            reliable = msg.get("clockReliable", True) is True
            if type(received) not in (float, int) or not 0 < received <= now:
                reliable = "receivedAt" not in msg and reliable
                received = now
            # 同一声道按采集顺序推进。过期帧不能解除新断点、拼接进新句
            # 或推进 Workspace 的按键位置。不同声道的到达顺序不受限制。
            if received < self._lane_at.get(channel, 0):
                if cmd == "pcm":
                    self.asr_issues += 1
                    raise ValueError("音频帧已过期")
                return
        if cmd == "pcm":
            try:
                pcm = base64.b64decode(msg.get("data"), validate=True)
                invalid = bool(len(pcm) % 2)
            except (TypeError, ValueError):
                invalid = True
            if invalid:
                cmd = "gap"
            elif not pcm:
                return
        try:
            if cmd == "gap":
                self._clock_frames[channel].append((received, received, False))
                self._mark_boundary(received)
                if self.source == "both" and channel == "system" and not self._system_missing():
                    self.system_gaps.append((received, math.inf))
                if invalid or msg.get("dropped"):
                    self.asr_issues += 1
                self.asr.discontinuity(channel)
            elif cmd == "pcm":
                from .asr import pcm_start
                start = pcm_start(received, len(pcm))
                # 旧协议可用到达时刻继续听写，但它不能证明成员授权范围。
                self._clock_frames[channel].append((start, received, reliable and "receivedAt" in msg))
                if not reliable:
                    self._unverified.append((channel, start, received))
                    self._mark_boundary(start)
                    self._mark_boundary(received)
                streams = getattr(self.asr, "_channels", None)
                stream = streams.get(channel) if isinstance(streams, dict) else None
                if hasattr(stream, "received_at"):
                    stream.received_at = received
                self.asr.feed(channel, pcm)
                if not self._asr_open:
                    return
                self._track_audio(channel, received, len(pcm))
            else:
                self.asr.flush()
                return
            self._lane_at[channel] = received
            if cmd == "pcm":
                return received
        except Exception:
            self.status(self.sid, "error", "语音模块处理失败，仍可输入文字")
        if invalid:
            # InteractionControl 统一上报格式错误，跳过该帧的位置与端点更新。
            raise ValueError("PCM 格式错误")
