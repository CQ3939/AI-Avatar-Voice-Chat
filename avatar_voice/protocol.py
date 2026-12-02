import base64

from .settings import AUTO_LANGUAGE, LANGUAGES, MODELS

PCM = {"type": "audio/pcm", "rate": 24000}


class Protocol:
    def __init__(self, model, voice, instructions, room_names=None, *, language=AUTO_LANGUAGE):
        self.live = model == MODELS[0]
        self.room = bool(room_names)
        instructions += ("\nListen through the end of the speaker's utterance, including a short pause. "
                         "If they revise a question, discard the unfinished answer and respond only to "
                         "their final request in the selected language.")
        if room_names:
            instructions += (
                f"\n你在多人房间里，你的名字和常用称呼是 {room_names}。只听到混音。"
                "玩家直接向你提问，或接着回答你上一句时，自然接话，无需再次喊名字。"
                "两人互相谈论你、喊另一人的名字、讲话重叠且对象不清时，保持安静听下去。"
                "两人抢同一个话轮时，即使听到“你呢”或“等一下”，也让玩家之间先说完。"
                "对象不清时保持无声，包括不说“嗯”“我在听”或其外语对应说法。"
                "刚才是两位玩家互聊时，随后一句没有称呼的反问仍由他们相互回答；等其中一位重新向你说话。"
                "下一句明确对你说时恢复正常交流。不要仅凭听见自己的名字就开口。"
            )
            if not self.live:
                instructions += "应安静时仅调用 wait_for_user，不要生成任何语音。"
        language_rule = LANGUAGES[language]
        instructions += "\n" + language_rule
        self.ready_event = "session.started" if self.live else "session.updated"
        if self.live:
            self.url = "wss://api.openai.com/v1/live/sessions"
            self.start = {"type": "session.start", "session": {
                "model": model, "instructions": instructions, "store": False,
                "delegation": {"type": "client"},
                "audio": {"format": PCM, "output": {"voice": voice}},
            }}
            if language != AUTO_LANGUAGE:
                self.start["session"]["input"] = [{"role": "developer", "content": [
                    {"type": "input_text", "text": language_rule}]}]
        else:
            self.url = "wss://api.openai.com/v1/realtime?model=" + model
            self.start = {"type": "session.update", "session": {
                "type": "realtime", "instructions": instructions, "output_modalities": ["audio"],
                "audio": {
                    "input": {"format": PCM, "turn_detection": {
                        "type": "server_vad", "silence_duration_ms": 600,
                        "create_response": True, "interrupt_response": True}},
                    "output": {"format": PCM, "voice": voice},
                },
            }}
            if room_names:
                self.start["session"]["tools"] = [{
                    "type": "function", "name": "wait_for_user",
                    "description": "End this turn silently when the speakers are talking to each other, "
                                   "the addressee is unclear, or the audio is only background sound.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                }]

    def audio(self, pcm):
        kind = "session.input_audio.append" if self.live else "input_audio_buffer.append"
        return {"type": kind, "audio": base64.b64encode(pcm).decode("ascii")}

    def observation(self, text):
        if self.live:
            return {"type": "session.thinking.append", "delegation_id": None, "content": text}
        return {"type": "conversation.item.create", "item": {
            "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": text}],
        }}
