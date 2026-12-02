import asyncio
import base64
import json
from contextlib import suppress
from threading import Event, Thread
from time import monotonic

from pythonosc.dispatcher import Dispatcher
from pythonosc.osc_server import AsyncIOOSCUDPServer
from pythonosc.udp_client import SimpleUDPClient
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from .audio import AudioIO, audio_worker_com
from .room import RoomTurn


class VoiceSession(Thread):
    def __init__(self, protocol, key, routing, osc, notify):
        super().__init__(daemon=True)
        self.protocol, self.key = protocol, key
        self.routing, self.osc, self.notify = routing, osc, notify
        self.stopping = Event()
        self.audio = None
        self.context = None
        self.ready = False
        self.final_usage = False
        self.response_id = None
        self.blocked_response = None
        self.response_active = False
        self.osc_sender = None
        self.room_turn = RoomTurn() if protocol.live and protocol.room else None

    def takeover(self, pressed):
        if self.audio and self.routing.operator_id is not None:
            self.audio.change_owner(pressed)

    def set_monitor(self, device):
        audio = self.audio
        if audio is None:
            self.routing.monitor_id = device
        else:
            audio.request_monitor(device)

    async def _sync_monitor(self, audio):
        device = self.routing.monitor_id
        failure = audio.monitor_failure
        audio.monitor_failure = None
        if failure and failure[0] == device:
            self.set_monitor(None)
            self.notify("monitor_error", failure)
            device = None
        if device == audio.monitor_id:
            return
        try:
            def open_on_worker():
                with audio_worker_com():
                    audio.open_monitor(device)
            await asyncio.to_thread(open_on_worker)
        except Exception as exc:
            if device == self.routing.monitor_id:
                self.set_monitor(None)
                self.notify("monitor_error", (device, f"无法打开监听耳机：{exc}"))

    def run(self):
        try:
            with audio_worker_com():
                asyncio.run(self._run())
        except InvalidStatus as exc:
            status = exc.response.status_code
            hints = {401: "请检查项目 API Key。", 403: "请检查项目的模型权限。",
                     429: "请检查项目额度和速率限制。"}
            self.notify("error", f"OpenAI 握手返回 HTTP {status}。{hints.get(status, '')}")
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            self.notify("error", message.replace(self.key, "••••") if self.key else message)
        finally:
            self.key = ""
            self.notify("ended", None)

    def _receive_context(self, _address, *args):
        if self.ready and self.audio and not self.audio.held and len(args) == 1 and isinstance(args[0], str):
            if not self.context.full() and args[0].strip():
                self.context.put_nowait("观察到的角色动作：" + args[0].strip()[:240])

    async def _run(self):
        transport = sender = task = None
        last_flags = {}
        self.context = asyncio.Queue(maxsize=8)
        try:
            if self.osc:
                dispatcher = Dispatcher()
                dispatcher.map("/avatar/context", self._receive_context)
                server = AsyncIOOSCUDPServer(("127.0.0.1", 9020), dispatcher, asyncio.get_running_loop())
                transport, _ = await server.create_serve_endpoint()
                sender = SimpleUDPClient("127.0.0.1", 9021)
                self.osc_sender = sender
            with AudioIO(self.routing) as audio:
                self.audio = audio
                audio.live = self.protocol.live
                await self._sync_monitor(audio)
                self.notify("status", "正在连接 OpenAI…")
                task = asyncio.create_task(self._conversation(audio))
                try:
                    while not self.stopping.is_set():
                        await self._sync_monitor(audio)
                        if audio.error:
                            raise RuntimeError(f"音频设备异常：{audio.error}")
                        if task.done():
                            await task
                            raise ConnectionError("语音连接已结束，可以重新开始。")
                        if sender:
                            flags = {"takeover": audio.held, "input_active": audio.level > 250,
                                     "speaking": not audio.held and audio.player.sounding_until > monotonic()}
                            for key, value in flags.items():
                                if last_flags.get(key) != value:
                                    sender.send_message("/voice/" + key, int(value))
                            last_flags = flags
                        await asyncio.sleep(0.02)
                finally:
                    audio.change_owner(False)
                    audio.interrupt_playback()
                    self.ready = False
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        finally:
            self.audio = None
            self.osc_sender = None
            if transport:
                transport.close()
            if sender:
                for key in ("speaking", "input_active", "takeover"):
                    sender.send_message("/voice/" + key, 0)
                sender.close()

    async def _conversation(self, audio):
        p = self.protocol
        async with connect(p.url, additional_headers={"Authorization": "Bearer " + self.key},
                           compression=None, open_timeout=12, close_timeout=2, max_size=8 << 20) as ws:
            async def send(obj):
                await ws.send(json.dumps(obj, ensure_ascii=False))

            await send(p.start)
            children = []
            self.final_usage = False
            try:
                async with asyncio.timeout(18):
                    while True:
                        event = json.loads(await ws.recv())
                        self._check(event)
                        if event["type"] == p.ready_event:
                            break
                self.ready = True
                audio.enable(audio.epoch)
                self.notify("status", "人工接管中" if audio.held else "已连接 · 可以说话")
                children = [asyncio.create_task(self._upload(audio, send)),
                            asyncio.create_task(self._receive(audio, ws, send))]
                done, _ = await asyncio.wait(children, return_when=asyncio.FIRST_COMPLETED)
                for completed in done:
                    await completed
            finally:
                for child in children:
                    child.cancel()
                await asyncio.gather(*children, return_exceptions=True)
                if p.live and not self.final_usage:
                    with suppress(Exception):
                        async with asyncio.timeout(4):
                            await send({"type": "session.close"})
                            while not self.final_usage:
                                self._usage(json.loads(await ws.recv()))

    def _usage(self, event):
        kind = event["type"]
        if kind in ("session.usage.updated", "session.closed"):
            self.final_usage = kind == "session.closed"
            if "usage" in event:
                self.notify("usage", (kind, event["usage"]))
        elif kind == "response.done" and event["response"].get("usage"):
            self.notify("usage", (kind, event["response"]["usage"]))

    def _check(self, event):
        if event.get("type") == "error":
            error = event.get("error", {})
            # A turn can finish on the server while a local interruption is in flight.
            if (error.get("event_id") or "").startswith(("truncate-", "cancel-")):
                self.notify("warning", "服务端未应用该次打断：" + error.get("message", "回合已结束"))
                return
            raise RuntimeError(error.get("message", str(error)))

    async def _truncate(self, position, send):
        item, ms = position
        if item:
            await send({"type": "conversation.item.truncate", "event_id": "truncate-" + item,
                        "item_id": item, "content_index": 0, "audio_end_ms": ms})

    async def _change_owner(self, audio, change, send):
        epoch, held, position = change
        if self.room_turn is not None:
            self.room_turn = RoomTurn()
        if self.protocol.live:
            await send({"type": "session.input_audio.mute" if held else "session.input_audio.unmute"})
            if held:
                await send({"type": "session.instructions.append", "delegation_id": None,
                            "content": "A human has taken over the microphone. End your current reply now, "
                                       "without an acknowledgment. Wait silently for new speech. Then answer "
                                       "the new question normally using the earlier conversation as context."})
        elif held:
            self.blocked_response = self.response_id
            if self.response_active:
                await send({"type": "response.cancel", "event_id": "cancel-" + self.response_id,
                            "response_id": self.response_id})
            await self._truncate(position, send)
            await send({"type": "input_audio_buffer.clear"})
        if held:
            while not self.context.empty():
                self.context.get_nowait()
        else:
            audio.enable(epoch)
        self.notify("status", "人工接管中" if held else "已连接 · 可以说话")

    async def _upload(self, audio, send):
        while True:
            for change in audio.take_changes():
                await self._change_owner(audio, change, send)
            if audio.listen:
                epoch = audio.epoch
                for chunk in audio.drain():
                    if audio.epoch != epoch:
                        break
                    await send(self.protocol.audio(chunk))
                if not audio.held and not self.context.empty():
                    observation = self.context.get_nowait()
                    await send(self.protocol.observation(observation))
                    if self.osc_sender:
                        self.osc_sender.send_message("/voice/context_sent", observation)
            await asyncio.sleep(0.01)

    async def _receive(self, audio, ws, send):
        async for raw in ws:
            event = json.loads(raw)
            self._check(event)
            kind = event["type"]
            self._usage(event)
            if kind == "response.created":
                self.response_id = event["response"]["id"]
                self.response_active = True
                if audio.held:
                    self.blocked_response = self.response_id
                self.notify("reply_started", None)
            elif kind == "response.done":
                response = event["response"]
                if response.get("id") == self.response_id:
                    self.response_active = False
                if response.get("status") == "failed":
                    detail = (response.get("status_details") or {}).get("error") or {}
                    raise RuntimeError(detail.get("message", "模型未能生成本轮回复。"))
            elif kind in ("response.output_audio.delta", "session.output_audio.delta"):
                if self.blocked_response and event.get("response_id") == self.blocked_response:
                    continue
                pcm = base64.b64decode(event["delta"])
                if self.room_turn is None or not self.room_turn.discard(pcm):
                    audio.play_model(pcm, event.get("item_id"))
            elif kind == "input_audio_buffer.speech_started" and not audio.held:
                self.blocked_response = self.response_id
                await self._truncate(audio.interrupt_playback(), send)
            elif kind == "session.closed":
                return
            elif kind == "response.output_item.done":
                item = event["item"]
                if item["type"] == "function_call" and item.get("name") == "wait_for_user":
                    await send({"type": "conversation.item.create", "item": {
                        "type": "function_call_output", "call_id": item["call_id"], "output": "{}"}})
            elif kind == "session.input_transcript.delta":
                self.notify("heard", event["delta"])
                if self.room_turn is not None and audio.listen and not audio.held and self.room_turn.hear(event):
                    audio.interrupt_playback(model_only=True)
                    self.notify("room_wait", None)
                    await send(self.protocol.observation(
                        "The short counterquestion follows the other players' conversation. "
                        "Your voice is silent for this exchange. Resume when someone clearly addresses you."))
            elif (kind in ("response.output_audio_transcript.delta", "session.output_transcript.delta")
                  and audio.accepts_model_output()
                  and (self.room_turn is None or not self.room_turn.holding())
                  and (not self.blocked_response or event.get("response_id") != self.blocked_response)):
                if self.room_turn is not None:
                    self.room_turn.spoke(event)
                self.notify("said", event["delta"])
