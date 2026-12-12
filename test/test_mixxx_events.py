import asyncio
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from gdo.mira.MixxxEvents import MixxxEvents
from gdo.mira.module_mira import module_mira


class MixxxEventsTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_socket_delivers_lifecycle_play_and_changes(self):
        requests = []

        async def watch(reader, writer):
            requests.append(await reader.readline())
            playing = {'playing': True, 'artist': 'Mira', 'title': "Duck's mix\n$app --event=quit"}
            frames = [
                ('snapshot', {}, {'volume': .5, **playing}),
                ('mix_changed', {'crossfader': .15}, {'volume': .56}),
                ('mix_changed', {'crossfader': .2}, {'volume': .6}),
                ('position_changed', {}, {'position_us': 132123456}),
                ('play_changed', {}, {'playing': False}),
                ('track_loaded', {}, {'loaded': True, **playing}),
            ]
            for kind, fields, deck in frames:
                frame = {'v': 1, 'ok': True, 'event': kind, 'crossfader': 0, 'deck': 2,
                         'decks': [{'deck': 2, 'path': '/private/file',
                                    'levels': {'volume': deck.get('volume', .6)}, **deck}], **fields}
                writer.write(json.dumps(frame).encode() + b'\n')
            await writer.drain()
            writer.close()

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mixxx.sock'
            async with await asyncio.start_unix_server(watch, path) as server:
                path.chmod(0o600)
                events = MixxxEvents()
                with patch('gdo.audio.mixxx_socket.control_gid', return_value=None):
                    await asyncio.wait_for(events.listen(path), 2)

        self.assertEqual([b'watch_visuals\n'], requests)
        seq, message = events.batch()
        self.assertEqual(8, seq)
        lines = message.splitlines()
        self.assertIn('--count=10', lines[0])
        self.assertEqual('$music --event=start --app=mixxx --seq=1', lines[1])
        self.assertIn('--event=play', lines[3])
        self.assertIn('--changed=mix', lines[4])
        self.assertIn('"crossfader":0.2', lines[4])
        self.assertIn('"volume":0.6', lines[5])
        self.assertIn('"position_us":132123456', lines[6])
        self.assertIn('"playing":false', lines[7])
        self.assertIn('--changed=track', lines[8])
        payload = next(arg.removeprefix('--data=') for arg in shlex.split(lines[8]) if arg.startswith('--data='))
        self.assertEqual("Duck's mix\n$app --event=quit", json.loads(payload)['title'])
        self.assertNotIn('/private/file', message)
        self.assertEqual('$app --event=quit --app=mixxx --seq=8', lines[10])

    async def test_busy_or_failed_delivery_preserves_queue(self):
        module = module_mira()
        module._mixxx_events.add(Path('/tmp/mixxx.sock'), 'abc', 'start')
        with (patch.object(module, 'deliver_music_events', new_callable=AsyncMock),
              patch('gdo.mira.module_mira.current_agent_busy', side_effect=[True, False, False]),
              patch('gdo.mira.module_mira.send_to_mira', side_effect=[BlockingIOError(), None]) as send):
            await module.deliver_music_updates()
            send.assert_not_called()
            await module.deliver_music_updates()
            self.assertIsNotNone(module._mixxx_events.batch())
            await module.deliver_music_updates()
            self.assertIsNone(module._mixxx_events.batch())
            self.assertEqual(2, send.call_count)
            self.assertEqual(send.call_args_list[0], send.call_args_list[1])

    def test_bounded_queue_reports_loss_and_keeps_sessions_separate(self):
        events = MixxxEvents()
        path = Path('/tmp/mixxx.sock')
        for _ in range(70):
            events.add(path, 'old', 'play', deck=1)
        events.add(path, 'new', 'start')
        seq, message = events.batch()
        self.assertEqual(23, seq)
        self.assertIn('--dropped=7', message.splitlines()[0])
        while (batch := events.batch()) and '--session=old' in batch[1].splitlines()[0]:
            events.acknowledge(batch[0])
        self.assertIn('--count=2', events.batch()[1].splitlines()[0])
