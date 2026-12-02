import base64
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from avatar_voice.audio import AudioIO, RATE, Routing
from avatar_voice.protocol import Protocol
from avatar_voice.room import RoomTurn
from avatar_voice.session import VoiceSession
from avatar_voice.settings import MODELS


def fragment(text, start, end):
    return {"delta": text, "start_ms": start, "end_ms": end}


class RoomTurnTests(unittest.IsolatedAsyncioTestCase):
    def test_model_only_cutoff_preserves_operator_audio(self):
        with patch("avatar_voice.audio.sd.query_devices", return_value={"default_samplerate": RATE, "max_output_channels": 1}):
            audio = AudioIO(Routing(1, 2, operator_id=3))
        audio.change_owner(True)
        voice = (1200).to_bytes(2, "little", signed=True) * 480
        audio._receive(voice, source=False, operator=True)
        audio.interrupt_playback(model_only=True)
        output = bytearray(len(voice))
        audio.player.render(output, 480, None, None)
        self.assertEqual(output, voice)

    def test_direct_question_and_answer_to_the_avatar_stay_audible(self):
        for text in ("你呢？", "What about you?", "そっちは？"):
            with self.subTest(text=text):
                other_players = RoomTurn()
                other_players.hear(fragment("Lin and Ming are talking.", 100, 800))
                self.assertTrue(other_players.hear(fragment(text, 4000, 4500)))
                turn = RoomTurn()
                turn.hear(fragment("Mio, which one?", 100, 800))
                turn.spoke(fragment("I like jazz.", 1500, 2100))
                self.assertFalse(turn.hear(fragment(text, 4000, 4500)))
                self.assertFalse(turn.quiet)

    def test_partial_words_punctuation_and_explicit_name(self):
        turn = RoomTurn()
        turn.hear(fragment("林同学，我也喜欢。", 1100, 2800))
        turn.hear(fragment("你", 6000, 6200))
        self.assertTrue(turn.hear(fragment("呢？", 6200, 6420)))
        self.assertFalse(turn.hear(fragment("？", 7900, 7950)))
        self.assertTrue(turn.quiet)
        self.assertFalse(turn.hear(fragment("小澪，你呢？", 9200, 9840)))
        self.assertFalse(turn.quiet)

    async def test_unheard_reply_and_its_tail_do_not_reach_playback_or_captions(self):
        notify, send, audio = Mock(), AsyncMock(), Mock()
        audio.listen, audio.held = True, False
        audio.accepts_model_output.return_value = True
        protocol = Protocol(MODELS[0], "harema", "", room_names="小澪")
        worker = VoiceSession(protocol, "", None, False, notify)
        pcm = (1100).to_bytes(2, "little", signed=True)*480
        data = {"type": "session.output_audio.delta", "delta": base64.b64encode(pcm).decode()}
        def incoming(text, start, end):
            return json.dumps({"type": "session.input_transcript.delta", **fragment(text, start, end)})
        def caption(text, start, end):
            return json.dumps({"type": "session.output_transcript.delta", **fragment(text, start, end)})
        async def events():
            yield incoming("阿明，你说得对。", 1000, 2200)
            yield incoming("你呢？", 5500, 5900)
            yield json.dumps(data)
            yield caption("插话", 6300, 6800)
            clock.return_value += .1
            yield incoming("小澪，说个水果。", 7200, 8200)
            yield json.dumps(data)
            clock.return_value += .5
            yield json.dumps(data)
            yield caption("苹果", 9000, 9500)
        with patch("avatar_voice.room.monotonic", return_value=20.) as clock:
            await worker._receive(audio, events(), send)
        audio.interrupt_playback.assert_called_once_with(model_only=True)
        audio.play_model.assert_called_once_with(pcm, None)
        self.assertEqual([c.args[1] for c in notify.call_args_list if c.args[0] == "said"], ["苹果"])
        send.assert_awaited_once()
