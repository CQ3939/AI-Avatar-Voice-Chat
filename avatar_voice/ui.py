import ctypes
import math
import os
import queue
import threading
import tkinter as tk
from array import array
from ctypes import wintypes
from tkinter import messagebox, ttk

import sounddevice as sd

from .audio import Routing, audio_worker_com, clients, devices
from .protocol import Protocol
from .session import VoiceSession
from .settings import (AUTO_LANGUAGE, LANGUAGES, MODELS, PERSONA, load_settings, remember_key,
                       save_settings, saved_key, voices)


DESKTOP = "桌面试聊"
VR = "VRChat 角色"
MIC = "输入设备"
PROCESS = "指定 VRChat 客户端"
NO_OPERATOR = "（关闭人工接管）"


def game_in_foreground(pids):
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(user32.GetForegroundWindow()), ctypes.byref(pid))
    return pid.value in pids


def game_hotkey_down(name, pids):
    pressed = ctypes.windll.user32.GetAsyncKeyState(0x70 + int(name[1:]) - 1) & 0x8000
    return bool(pressed) and game_in_foreground(pids)


class Window:
    def __init__(self, root):
        self.root = root
        self.config = load_settings()
        self.worker = None
        self.events = queue.SimpleQueue()
        self.testing = self.closing = False
        self.active_mode = self.config.get("mode", DESKTOP)
        self.lockable = []
        self.root.title("Avatar Voice · 实时语音")
        self.root.minsize(670, 585)
        self.root.geometry("790x650")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style()
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 19, "bold"))
        style.configure("Status.TLabel", foreground="#155e63")
        style.configure("Hint.TLabel", foreground="#515b64")
        self.mode = tk.StringVar(value=self.active_mode)
        self.status = tk.StringVar(value="未连接")
        self.kind = tk.StringVar()
        self.input = tk.StringVar()
        self.output = tk.StringVar()
        self.operator = tk.StringVar()
        self.monitor_on = tk.BooleanVar()
        self.monitor_device = tk.StringVar()
        self.pid = tk.StringVar()
        self.model = tk.StringVar(value=self.config.get("model", MODELS[0]))
        if self.model.get() not in MODELS:
            self.model.set(MODELS[0])
        self.voice = tk.StringVar()
        self.voice_model = None
        self.language = tk.StringVar(value=self.config.get("language", AUTO_LANGUAGE))
        self.names = tk.StringVar(value=self.config.get("names", "小澪、みお、Mio"))
        self.hotkey = tk.StringVar(value=self.config.get("hotkey", "F8"))
        self.osc = tk.BooleanVar(value=self.config.get("osc", False))
        try:
            stored = saved_key()
            credential_error = ""
        except OSError:
            stored = ""
            credential_error = "无法读取 Windows 凭据。请在保存它的 Windows 用户下启动，或在模型页输入密钥。"
        except Exception as exc:
            stored = ""
            credential_error = f"无法读取 Windows 凭据（{type(exc).__name__}）。可在模型页输入密钥。"
        self.stored_key = stored
        self.key = tk.StringVar(value=stored or os.getenv("OPENAI_API_KEY", ""))
        self.remember = tk.BooleanVar(value=bool(stored))
        self.last_heard = tk.StringVar()
        self.last_said = tk.StringVar()
        self.error_text = tk.StringVar(value=credential_error)
        self.hint = tk.StringVar()
        outer = ttk.Frame(root, padding=(22, 16))
        outer.pack(fill="both", expand=True)
        top = ttk.Frame(outer)
        top.pack(fill="x", pady=(0, 12))
        ttk.Label(top, text="Avatar Voice", style="Title.TLabel").pack(side="left")
        ttk.Label(top, textvariable=self.status, style="Status.TLabel").pack(side="right")
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True)
        self.audio_page = ttk.Frame(self.tabs, padding=(15, 12))
        self.model_page = ttk.Frame(self.tabs, padding=(15, 12))
        self.tabs.add(self.audio_page, text="  语音与设备  ")
        self.tabs.add(self.model_page, text="  模型与角色  ")
        for page in (self.audio_page, self.model_page):
            page.columnconfigure(1, weight=1)
        self._audio_page()
        self._model_page()
        self.set_voices()
        self.refresh()
        self.load_mode()
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(12, 0))
        self.start_btn = ttk.Button(bar, text="开始对话", command=self.start)
        self.start_btn.pack(side="right", ipadx=12, ipady=2)
        self.stop_btn = ttk.Button(bar, text="结束", command=self.stop, state="disabled")
        self.stop_btn.pack(side="right", padx=6, ipady=2)
        self.meter = ttk.Progressbar(bar, maximum=100, length=110)
        self.meter.pack(side="left", padx=(0, 7))
        ttk.Label(bar, text="输入电平", style="Hint.TLabel").pack(side="left")
        self.root.after(30, self.tick)

    def row(self, page, row, label, widget):
        ttk.Label(page, text=label).grid(row=row, column=0, sticky="nw", pady=5, padx=(0, 12))
        widget.grid(row=row, column=1, sticky="ew", pady=4)

    def combo(self, page, row, label, var, values=(), action=None):
        box = ttk.Combobox(page, textvariable=var, values=values, state="readonly")
        self.row(page, row, label, box)
        self.lockable.append((box, "readonly"))
        if action:
            box.bind("<<ComboboxSelected>>", lambda _: action())
        return box

    def _audio_page(self):
        p = self.audio_page
        self.combo(p, 0, "使用模式", self.mode, (DESKTOP, VR), self.switch_mode)
        self.source_box = self.combo(p, 1, "收音来源", self.kind, (MIC, PROCESS), self.enable_controls)
        self.input_box = self.combo(p, 2, "AI 收听设备", self.input)
        self.process_box = self.combo(p, 3, "AI 客户端进程", self.pid)
        self.output_box = self.combo(p, 4, "角色声音输出", self.output)
        self.operator_box = self.combo(p, 5, "接管麦克风", self.operator)
        self.key_box = self.combo(p, 6, "按住接管", self.hotkey, ("F6", "F7", "F8", "F9", "F10"))
        self.monitor_check = ttk.Checkbutton(p, text="监听 AI 语音", variable=self.monitor_on,
                                             command=self.change_monitor)
        self.monitor_check.grid(row=7, column=0, sticky="w", pady=4)
        monitor_row = ttk.Frame(p)
        monitor_row.grid(row=7, column=1, sticky="ew", pady=4)
        ttk.Label(monitor_row, text="监听耳机").pack(side="left", padx=(0, 6))
        self.monitor_box = ttk.Combobox(monitor_row, textvariable=self.monitor_device, state="readonly")
        self.monitor_box.pack(side="left", fill="x", expand=True)
        self.monitor_box.bind("<<ComboboxSelected>>", lambda _: self.change_monitor())
        actions = ttk.Frame(p)
        actions.grid(row=8, column=1, sticky="w", pady=(1, 5))
        for label, callback in (("刷新设备与进程", self.refresh), ("播放测试音", self.test_output)):
            btn = ttk.Button(actions, text=label, command=callback)
            btn.pack(side="left", padx=(0, 7))
            self.lockable.append((btn, "normal"))
        ttk.Label(p, textvariable=self.hint, style="Hint.TLabel",
                  wraplength=570).grid(row=9, columnspan=2, sticky="w", pady=(6, 8))
        self.row(p, 10, "最近听到", ttk.Label(p, textvariable=self.last_heard, wraplength=480))
        self.row(p, 11, "角色回应", ttk.Label(p, textvariable=self.last_said, wraplength=480))
        ttk.Label(p, textvariable=self.error_text, foreground="#9a352a",
                  wraplength=605).grid(row=12, columnspan=2, sticky="w", pady=4)

    def _model_page(self):
        p = self.model_page
        entry = ttk.Entry(p, textvariable=self.key, show="●")
        self.row(p, 0, "OpenAI API Key", entry)
        self.lockable.append((entry, "normal"))
        cb = ttk.Checkbutton(p, text="使用 Windows 凭据管理器记住密钥", variable=self.remember)
        cb.grid(row=1, column=1, sticky="w", pady=3)
        self.lockable.append((cb, "normal"))
        self.combo(p, 2, "实时语音模型", self.model, MODELS, self.set_voices)
        self.voice_box = self.combo(p, 3, "角色音色", self.voice)
        self.combo(p, 4, "回复语言", self.language, list(LANGUAGES))
        self.persona = tk.Text(p, height=5, wrap="word", relief="solid", borderwidth=1,
                               font=("Microsoft YaHei UI", 10), padx=6, pady=6)
        self.row(p, 5, "角色设定", self.persona)
        self.persona.insert("1.0", self.config.get("persona", PERSONA))
        self.lockable.append((self.persona, "normal"))
        names = ttk.Entry(p, textvariable=self.names)
        self.row(p, 6, "房间角色称呼", names)
        self.lockable.append((names, "normal"))
        cb = ttk.Checkbutton(p, text="启用本机 OSC 联动（接收 9020 / 发送 9021）", variable=self.osc)
        cb.grid(row=7, column=1, sticky="w", pady=8)
        self.lockable.append((cb, "normal"))

    def set_voices(self):
        model = self.model.get()
        if self.voice_model and self.voice.get() in voices(self.voice_model):
            self.config.setdefault("voices", {})[self.voice_model] = self.voice.get()
        self.voice_model = model
        options = voices(model)
        self.voice_box["values"] = options
        self.voice.set(self.config.get("voices", {}).get(model, options[0]))
        if self.voice.get() not in options:
            self.voice.set(options[0])

    def refresh(self):
        self.inputs, self.outputs, self.default_input, self.default_output = devices()
        self.processes = clients()
        for box, names in ((self.input_box, self.inputs), (self.operator_box, [NO_OPERATOR, *self.inputs]),
                           (self.output_box, self.outputs), (self.monitor_box, self.outputs),
                           (self.process_box, self.processes)):
            box["values"] = list(names)
        if self.pid.get() not in self.processes:
            self.pid.set(next(iter(self.processes)) if len(self.processes) == 1 else "")

    @staticmethod
    def default_device(mapping, index):
        return next((n for n, i in mapping.items() if i == index), next(iter(mapping), ""))

    def load_mode(self):
        prev = self.config.get("routes", {}).get(self.mode.get(), {})
        vr = self.mode.get() == VR
        self.kind.set(prev.get("source", PROCESS) if vr else MIC)
        input_name = self.default_device(self.inputs, self.default_input)
        self.input.set(prev.get("input", input_name))
        self.operator.set(prev.get("operator", NO_OPERATOR))
        self.monitor_on.set(vr and prev.get("monitor_enabled", False))
        self.monitor_device.set(prev.get("monitor_output", self.default_device(self.outputs, self.default_output)))
        out = self.default_device(self.outputs, self.default_output)
        if vr:
            out = next((n for n in self.outputs if n.upper().startswith("CABLE INPUT")),
                       next((n for n in self.outputs if n.startswith("VoiceMeeter Aux Input")), ""))
        self.output.set(prev.get("output", out))
        self.enable_controls()

    def save_route(self):
        self.config.setdefault("routes", {})[self.active_mode] = {
            "source": self.kind.get(), "input": self.input.get(), "output": self.output.get(),
            "operator": self.operator.get()}
        if self.active_mode == VR:
            self.config["routes"][VR].update(monitor_enabled=self.monitor_on.get(),
                                             monitor_output=self.monitor_device.get())

    def switch_mode(self):
        self.save_route()
        self.active_mode = self.mode.get()
        self.load_mode()

    def enable_controls(self):
        locked = self.worker is not None or self.testing
        for widget, state in self.lockable:
            widget.configure(state="disabled" if locked else state)
        vr = self.mode.get() == VR
        process = vr and self.kind.get() == PROCESS
        if not vr or locked:
            for box in (self.source_box, self.operator_box, self.key_box):
                box.configure(state="disabled")
        self.process_box.configure(state="readonly" if process and not locked else "disabled")
        self.input_box.configure(state="readonly" if not process and not locked else "disabled")
        monitor_available = vr and not self.testing and not self.closing
        self.monitor_check.configure(state="normal" if monitor_available else "disabled")
        self.monitor_box.configure(state="readonly" if monitor_available else "disabled")
        self.hint.set("选择 AI 客户端 PID。若使用 VoiceMeeter Banana，把 AUX 送到独立 B2，"
                      "AI 账号麦克风选 VoiceMeeter Aux Output。需要 F8 时选择实体接管麦克风。"
                      if vr else "对着所选麦克风说话，AI 的回答会从所选耳机或音箱播放。")

    def selected_monitor(self):
        if self.mode.get() != VR or not self.monitor_on.get():
            return None
        device = self.outputs.get(self.monitor_device.get())
        if device is None:
            raise ValueError("请选择可用的监听耳机。")
        if device == self.outputs.get(self.output.get()):
            raise ValueError("监听耳机和角色声音输出须使用不同设备。")
        return device

    def change_monitor(self):
        try:
            device = self.selected_monitor()
        except ValueError as exc:
            self.error_text.set(str(exc))
            self.monitor_on.set(False)
            device = None
        if self.worker:
            self.worker.set_monitor(device)

    def persist(self):
        self.save_route()
        self.config.update(mode=self.mode.get(), model=self.model.get(), language=self.language.get(),
                           persona=self.persona.get("1.0", "end").strip(), hotkey=self.hotkey.get(),
                           osc=self.osc.get(), names=self.names.get().strip())
        self.config.setdefault("voices", {})[self.model.get()] = self.voice.get()
        save_settings(self.config)

    def test_output(self):
        index = self.outputs.get(self.output.get())
        if index is None:
            messagebox.showinfo("测试音", "请先选择输出设备。")
            return
        def play():
            try:
                row = sd.query_devices(index, "output")
                rate = round(row["default_samplerate"])
                n = rate // 3
                samples = array("h", (round(2400 * math.sin(2 * math.pi * 523.25 * i / rate)
                                            * math.sin(math.pi * i / n)**2) for i in range(n)))
                with audio_worker_com(), sd.RawOutputStream(device=index, samplerate=rate, channels=1, dtype="int16",
                                        extra_settings=sd.WasapiSettings(auto_convert=True)) as out:
                    out.write(samples.tobytes())
            except Exception as exc:
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("test_done", None))
        self.testing = True
        self.enable_controls()
        self.start_btn.configure(state="disabled")
        threading.Thread(target=play, daemon=True).start()

    def start(self):
        if self.worker or self.testing:
            return
        try:
            key = self.key.get().strip()
            if not key:
                self.tabs.select(self.model_page)
                raise ValueError("请先填写 OpenAI API Key。")
            process = self.mode.get() == VR and self.kind.get() == PROCESS
            pid = self.processes.get(self.pid.get()) if process else None
            if process and pid not in clients().values():
                raise ValueError("请打开 VRChat，刷新列表并选择 AI 账号的进程。")
            def selected(mapping, var, label):
                if var.get() not in mapping:
                    raise ValueError("请选择可用的" + label + "。")
                return mapping[var.get()]
            out = selected(self.outputs, self.output, "声音输出设备")
            mic = None if process else selected(self.inputs, self.input, "收音设备")
            operator = (selected(self.inputs, self.operator, "接管麦克风")
                        if self.mode.get() == VR and self.operator.get() != NO_OPERATOR else None)
            monitor = self.selected_monitor()
            self.persist()
            to_store = key if self.remember.get() else ""
            if to_store != self.stored_key:
                remember_key(to_store)
                self.stored_key = to_store
            names = (self.names.get().strip() or "小澪、みお、Mio") if self.mode.get() == VR else None
            protocol = Protocol(self.model.get(), self.voice.get(), self.config["persona"], names,
                                language=self.language.get())
            self.worker = VoiceSession(protocol, key, Routing(mic, out, pid, operator, monitor),
                                       self.osc.get(), lambda k, v: self.events.put((k, v)))
            self.error_text.set("")
            self.last_heard.set("" if protocol.live else "当前模式仅显示角色回应")
            self.last_said.set("")
            self.status.set("正在打开音频设备…")
            self.tabs.select(self.audio_page)
            self.enable_controls()
            self.start_btn.configure(state="disabled")
            self.stop_btn.configure(state="normal")
            self.worker.start()
        except Exception as exc:
            messagebox.showerror("启动对话", str(exc))

    def stop(self):
        if self.worker:
            self.worker.stopping.set()
            self.status.set("正在结束…")
            self.stop_btn.configure(state="disabled")

    def tick(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind in ("said", "heard"):
                var = self.last_said if kind == "said" else self.last_heard
                var.set((var.get() + value)[-85:])
            elif kind == "reply_started":
                self.last_said.set("")
            elif kind == "status":
                self.status.set(value)
            elif kind in ("error", "warning"):
                self.error_text.set(value)
            elif kind == "monitor_error":
                device, message = value
                if self.monitor_on.get() and self.outputs.get(self.monitor_device.get()) == device:
                    self.monitor_on.set(False)
                    self.error_text.set(message)
            elif kind in ("ended", "test_done"):
                self.testing = False
                self.worker = None
                self.meter["value"] = 0
                self.status.set("未连接")
                self.start_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                self.enable_controls()
        if self.worker and self.worker.audio and not self.worker.stopping.is_set():
            audio = self.worker.audio
            self.meter["value"] = min(100, audio.level / 100)
            if self.mode.get() == VR and self.worker.routing.operator_id is not None:
                self.worker.takeover(game_hotkey_down(self.hotkey.get(), self.processes.values()))
        if self.closing and not self.worker and not self.testing:
            self.root.destroy()
        else:
            self.root.after(25, self.tick)

    def close(self):
        self.closing = True
        try:
            self.persist()
        except OSError as exc:
            messagebox.showerror("无法保存设置", str(exc))
        self.stop()
