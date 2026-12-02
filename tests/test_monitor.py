import unittest
from unittest.mock import patch

from avatar_voice.audio import AudioIO, Playback, RATE, Routing
from avatar_voice.protocol import Protocol
from avatar_voice.session import VoiceSession
from avatar_voice.settings import MODELS


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch('avatar_voice.audio.sd.query_devices', return_value={
            'default_samplerate': RATE, 'max_output_channels': 1}))
        self.stream = self.enterContext(patch.object(Playback, 'stream'))
        self.audio = AudioIO(Routing(1, 2, operator_id=3))
        self.addCleanup(self.audio.close_monitor)
        self.events = []
        self.session = VoiceSession(Protocol(MODELS[0], 'harema', ''), '', self.audio.route, False,
                                    lambda kind, data: self.events.append((kind, data)))
        self.session.audio = self.audio
        self.audio.enable(self.audio.epoch)
        self.model = b'\x23\x03' * 480
        self.operator = b'\x71\x09' * 480
        self.silence = bytes(960)

    @staticmethod
    def rendered(player):
        block = bytearray(960)
        player.render(block, 480, None, None)
        return block

    async def test_switch_and_takeover_deliver_each_source_once(self):
        await self.session._sync_monitor(self.audio)
        self.stream.assert_not_called()
        self.session.set_monitor(7)
        await self.session._sync_monitor(self.audio)
        monitor = self.audio.monitor
        self.audio.play_model(self.model)
        self.assertEqual(self.rendered(self.audio.player), self.model)
        self.assertEqual(self.rendered(monitor), self.model)
        self.assertEqual(self.rendered(self.audio.player), self.silence)
        self.audio.play_model(self.model)
        self.audio.change_owner(True)
        self.audio._receive(self.operator, False, True)
        self.audio.play_model(self.model)
        self.assertEqual(self.rendered(self.audio.player), self.operator)
        self.assertEqual(self.rendered(monitor), self.silence)
        self.audio.change_owner(False)
        self.audio.enable(self.audio.epoch)
        self.audio.play_model(self.model)
        self.session.set_monitor(None)
        self.assertEqual(self.rendered(monitor), self.silence)
        self.assertEqual(self.rendered(self.audio.player), self.model)
        await self.session._sync_monitor(self.audio)
        self.assertIsNone(self.audio.monitor)

    async def test_device_change_and_disconnection_leave_main_output_available(self):
        self.session.set_monitor(7)
        await self.session._sync_monitor(self.audio)
        old_finished = self.stream.call_args.args[1]
        self.session.set_monitor(8)
        await self.session._sync_monitor(self.audio)
        old_finished()
        self.assertEqual(self.audio.monitor_id, 8)
        self.assertIsNone(self.audio.monitor_failure)
        self.stream.call_args.args[1]()
        await self.session._sync_monitor(self.audio)
        self.assertIsNone(self.audio.monitor)
        self.assertEqual(self.events[-1][0], 'monitor_error')
        self.session.set_monitor(self.audio.route.output_id)
        await self.session._sync_monitor(self.audio)
        self.assertIsNone(self.audio.monitor)
        self.assertIsNone(self.audio.route.monitor_id)
        self.audio.play_model(self.model)
        self.assertEqual(self.rendered(self.audio.player), self.model)
