import base64
import json
import unittest
from unittest.mock import AsyncMock, patch

from avatar_voice.audio import AudioIO, Playback, RATE, Routing
from avatar_voice.protocol import Protocol
from avatar_voice.session import VoiceSession
from avatar_voice.settings import MODELS


class TakeoverOutputTest(unittest.IsolatedAsyncioTestCase):
    def test_release_finishes_operator_audio_before_the_next_reply(self):
        player = Playback(RATE, 1)
        old_model = b"\x10\x01" * 480
        operator = b"\x20\x03" * 480
        new_model = b"\x30\x05" * 480
        player.append(old_model, "old")
        player.switch(True)
        player.append(operator, human=True)
        player.switch(False)
        player.append(new_model, "new")

        out = bytearray(len(operator))
        player.render(out, 480, None, None)
        self.assertEqual(out, operator)
        self.assertEqual(player.sounding_until, 0)
        player.render(out, 480, None, None)
        self.assertEqual(out, new_model)
        self.assertEqual(player.item, "new")
        self.assertGreater(player.sounding_until, 0)

    async def test_text_and_audio_resume_together_after_takeover(self):
        device = {"default_samplerate": RATE, "max_output_channels": 1}
        with patch("avatar_voice.audio.sd.query_devices", return_value=device):
            audio = AudioIO(Routing(1, 2, operator_id=3))
        audio.live = True
        audio.enable(audio.epoch)
        messages = []
        session = VoiceSession(Protocol(MODELS[0], "harema", ""), "", audio.route, False,
                               lambda kind, value: messages.append((kind, value)))
        pcm = (1200).to_bytes(2, "little", signed=True) * (RATE // 50)
        chunk = json.dumps({"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()})

        def transcript(text):
            return json.dumps({"type": "session.output_transcript.delta", "delta": text})

        async def received():
            audio.change_owner(True)
            yield transcript("held")
            yield chunk
            audio.change_owner(False)
            audio.enable(audio.epoch)
            yield transcript("old count after release")
            yield chunk
            for _ in range(3):
                audio._receive(pcm)
            yield transcript("old count during cutoff")
            yield chunk
            self.assertEqual(audio.player.buffered, 0)
            clock.return_value += 0.5
            yield transcript("new answer")
            yield chunk

        with patch("avatar_voice.audio.monotonic", return_value=100.0) as clock:
            await session._receive(audio, received(), AsyncMock())
        self.assertEqual(messages, [("said", "new answer")])
        self.assertEqual(audio.player.buffered, len(pcm))
