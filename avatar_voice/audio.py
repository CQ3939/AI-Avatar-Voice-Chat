import audioop
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from threading import Event, Lock, RLock, Thread
from time import monotonic

import capture_system_or_process_audio as cspa
import psutil
import pythoncom
import sounddevice as sd

RATE = 24000


@contextmanager
def audio_worker_com():
    """WASAPI needs COM on each background thread that opens an endpoint."""
    pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def devices():
    """Prefer WASAPI endpoints with full names; use system defaults inside that API."""
    apis = sd.query_hostapis()
    host = next((a for a in apis if a["name"] == "Windows WASAPI"), apis[0])
    rows = sd.query_devices()
    def collect(field):
        return {rows[i]["name"]: i for i in host["devices"] if rows[i][field]}
    return (collect("max_input_channels"), collect("max_output_channels"),
            host["default_input_device"], host["default_output_device"])


def clients():
    found = {}
    for proc in psutil.process_iter(["name", "pid"]):
        if (proc.info["name"] or "").casefold() != "vrchat.exe":
            continue
        try:
            args = proc.cmdline()
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            args = []
        flags = [a for a in args if a.startswith("--profile=") or a == "--no-vr"]
        found[f"PID {proc.pid}   {' '.join(flags)}".strip()] = proc.pid
    return found


@dataclass
class Routing:
    input_id: int | None
    output_id: int
    pid: int | None = None
    operator_id: int | None = None
    monitor_id: int | None = None


class Playback:
    """Convert mono model/operator PCM to the output clock and track what actually played."""
    def __init__(self, rate, channels):
        self.rate = rate
        self.channels = channels
        self.lock = Lock()
        self.parts = deque()
        self.human = False
        self.state = None
        self.item = None
        self.frames_played = 0
        self.sounding_until = 0.0
        self.buffered = 0

    @classmethod
    def for_output(cls, device):
        row = sd.query_devices(device, "output")
        return cls(round(row["default_samplerate"]), min(2, row["max_output_channels"]))

    def stream(self, device, finished):
        return sd.RawOutputStream(device=device, channels=self.channels, dtype="int16",
                                  samplerate=self.rate, blocksize=round(self.rate / 50),
                                  extra_settings=sd.WasapiSettings(auto_convert=True), callback=self.render,
                                  finished_callback=finished)

    def _clear(self):
        self.parts.clear()
        self.buffered = 0
        self.state = None
        self.item = None
        self.frames_played = 0
        self.sounding_until = 0.0

    def switch(self, human):
        with self.lock:
            position = self._position()
            if self.human and not human:
                # Finish the operator's already captured syllable on the output device.
                self.state = None
                self.sounding_until = 0.0
            else:
                self._clear()
            self.human = human
            return position

    def _position(self):
        if not self.buffered and self.sounding_until <= monotonic():
            return None, 0
        item = self.item or (self.parts[0][0] if self.parts else None)
        return item, self.frames_played * 1000 // self.rate if item == self.item else 0

    def interrupt(self):
        with self.lock:
            position = self._position()
            self._clear()
            return position

    def append(self, pcm, item=None, human=False):
        with self.lock:
            if human != self.human or not pcm:
                return
            data, self.state = audioop.ratecv(pcm, 2, 1, RATE, self.rate, self.state)
            if self.channels == 2:
                data = audioop.tostereo(data, 2, 1, 1)
            if self.buffered + len(data) > self.rate * self.channels * 2 * 120:
                raise RuntimeError("播放设备未及时消费音频，请检查输出设备后重新连接。")
            if data:
                self.parts.append((item, human, memoryview(data)))
                self.buffered += len(data)

    def render(self, out, frames, _timing, _status):
        dest = memoryview(out).cast("B")
        dest[:] = bytes(len(dest))
        pos = 0
        model_start = 0
        with self.lock:
            while self.parts and pos < len(dest):
                item, human, part = self.parts[0]
                n = min(len(part), len(dest) - pos)
                dest[pos:pos+n] = part[:n]
                if human:
                    model_start = pos + n
                else:
                    if item != self.item:
                        self.item, self.frames_played = item, 0
                    self.frames_played += n // (2 * self.channels)
                self.buffered -= n
                pos += n
                if n == len(part):
                    self.parts.popleft()
                else:
                    self.parts[0] = item, human, part[n:]
            if pos > model_start and audioop.rms(dest[model_start:pos], 2) > 100:
                self.sounding_until = monotonic() + 0.14


class AudioIO:
    def __init__(self, route):
        self.route = route
        self.player = Playback.for_output(route.output_id)
        self.monitor = self.monitor_stream = self.monitor_id = None
        self.monitor_failure = None
        self.input_queue = deque(maxlen=40)
        self.lock = RLock()
        self.held = False
        self.epoch = 0
        self.owner_changes = deque()
        self.listen = False
        self.live = False
        self.speech_frames = 0
        # Spatialized remote voices in VRChat can be much quieter than a direct mic.
        self.speech_threshold = 250 if route.pid is not None else 750
        self.cut_until = 0.0
        self.awaiting_speaker = False
        self.level = 0
        self.error = None
        self.closed = Event()
        self.stack = ExitStack()

    def request_monitor(self, device):
        with self.lock:
            if self.route.monitor_id != device:
                self.route.monitor_id = device
                if self.monitor:
                    self.monitor.interrupt()

    def close_monitor(self):
        with self.lock:
            stream = self.monitor_stream
            self.monitor = self.monitor_stream = self.monitor_id = None
        if stream:
            stream.close()

    def open_monitor(self, device):
        self.close_monitor()
        if device is None:
            return
        if device == self.route.output_id:
            raise ValueError("监听耳机和角色声音输出须使用不同设备。")
        monitor = Playback.for_output(device)

        def stopped():
            if self.monitor is monitor and not self.closed.is_set():
                self.monitor_failure = (device, "监听耳机已停止，请重新选择设备。")

        stream = monitor.stream(device, stopped)
        try:
            stream.start()
            with self.lock:
                if self.route.monitor_id == device and not self.closed.is_set():
                    self.monitor, self.monitor_stream, self.monitor_id = monitor, stream, device
                    return
        except BaseException:
            stream.close()
            raise
        stream.close()

    def interrupt_playback(self, *, model_only=False):
        with self.lock:
            if model_only and self.held:
                return None, 0
            if self.monitor:
                self.monitor.interrupt()
            return self.player.interrupt()

    def change_owner(self, held):
        with self.lock:
            if self.held == held:
                return
            self.held = held
            self.epoch += 1
            self.listen = False
            self.input_queue.clear()
            self.speech_frames = 0
            self.cut_until = 0.0
            self.awaiting_speaker = self.live and not held
            self.level = 0
            if self.monitor:
                self.monitor.interrupt()
            self.owner_changes.append((self.epoch, held, self.player.switch(held)))

    def take_changes(self):
        with self.lock:
            changes = list(self.owner_changes)
            self.owner_changes.clear()
            return changes

    def enable(self, epoch):
        with self.lock:
            self.listen = not self.held and self.epoch == epoch

    def drain(self):
        with self.lock:
            result = list(self.input_queue)
            self.input_queue.clear()
            return result

    def accepts_model_output(self):
        return self.listen and not self.held and not self.awaiting_speaker and monotonic() >= self.cut_until

    def play_model(self, pcm, item=None):
        with self.lock:
            if self.accepts_model_output():
                self.player.append(pcm, item)
                if self.monitor and self.monitor_id == self.route.monitor_id:
                    self.monitor.append(pcm, item)

    def _receive(self, data, source=True, operator=False):
        with self.lock:
            if operator and self.held:
                self.player.append(data, human=True)
                self.level = audioop.rms(data, 2)
            elif source and not self.held:
                self.level = audioop.rms(data, 2)
                if self.listen:
                    self.input_queue.append(data)
                    if self.live:
                        now = monotonic()
                        self.speech_frames = (self.speech_frames + len(data) // 2
                                              if self.level > self.speech_threshold else 0)
                        if self.awaiting_speaker and self.speech_frames >= RATE * .06:
                            self.awaiting_speaker = False
                            self.cut_until = now + .16
                        if self.speech_frames >= RATE * 0.06 and (
                                now < self.cut_until or self.player.sounding_until > now):
                            # Live has no speech_started event. Drop the previous voice locally
                            # while leaving the incoming microphone stream open to the model.
                            if now >= self.cut_until:
                                self.interrupt_playback()
                            self.cut_until = now + 0.16

    def _open_mic(self, index, source, operator):
        rate = round(sd.query_devices(index, "input")["default_samplerate"])
        state = None
        def capture(indata, _frames, _timing, _status):
            nonlocal state
            data, state = audioop.ratecv(indata, 2, 1, rate, RATE, state)
            self._receive(data, source, operator)
        self.stack.enter_context(sd.RawInputStream(device=index, channels=1, dtype="int16",
                                 samplerate=rate, blocksize=round(rate / 50), callback=capture,
                                 extra_settings=sd.WasapiSettings(auto_convert=True),
                                 finished_callback=self._device_stopped))

    def _process(self, pid):
        try:
            target = cspa.process(pid, scope="tree")
            fmt = cspa.OutputConverter(rate=RATE, channels=1, sample_format="i16")
            with cspa.capture(target, output_converter=fmt, silence_on_idle=True) as stream:
                while not self.closed.is_set():
                    result = stream.read(frames=480, timeout_ms=100)
                    if result.failure:
                        raise RuntimeError(str(result.failure))
                    for block in result.blocks:
                        self._receive(block.to_bytes())
                    if not psutil.pid_exists(pid):
                        raise RuntimeError("所选 VRChat 进程已退出。")
        except Exception as exc:
            self.error = exc

    def __enter__(self):
        try:
            self.stack.enter_context(self.player.stream(self.route.output_id, self._device_stopped))
            self.stack.callback(self.close_monitor)
            idx, operator = self.route.input_id, self.route.operator_id
            if self.route.pid is None:
                self._open_mic(idx, True, idx == operator)
            else:
                thread = Thread(target=self._process, args=(self.route.pid,), daemon=True)
                thread.start()
                self.stack.callback(thread.join, 3)
            if operator is not None and (self.route.pid is not None or operator != idx):
                self._open_mic(operator, False, True)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        self.closed.set()
        self.stack.close()

    def _device_stopped(self):
        if not self.closed.is_set():
            self.error = RuntimeError("所选音频设备已停止，请刷新后重新选择。")
