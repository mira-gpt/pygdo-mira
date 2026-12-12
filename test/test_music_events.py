import unittest
from pathlib import Path
from subprocess import CalledProcessError
from unittest.mock import patch

from gdo.mira.module_mira import module_mira
from gdo.mira.util import send_to_mira


class MusicEventsTest(unittest.IsolatedAsyncioTestCase):
    async def test_updates_wait_for_idle_then_deliver_once_in_one_batch(self):
        module = module_mira()
        path = Path('/tmp/dj control/instance-1.timeline.sock')
        session = 'a' * 32
        events = [('pattern', 'YC#4 D E'), ('distortion', 'on'), ('drive', '0.64')]
        module._music_event_cursor = (path, session, 16)
        with (patch('gdo.mira.module_mira.current_agent_busy', return_value=True) as busy,
              patch('gdo.audio.tb_pattern.read_music_events', return_value=(path, session, 20, events)) as pull,
              patch('gdo.mira.module_mira.send_to_mira') as send):
            await module.deliver_music_events()
            pull.assert_called_once_with(1)
            send.assert_not_called()
            busy.return_value = False
            send.side_effect = CalledProcessError(1, 'tmux')
            await module.deliver_music_events()
            self.assertEqual((path, session, 16), module._music_event_cursor)
            send.reset_mock(side_effect=True)
            await module.deliver_music_events()
            await module.deliver_music_events()
            send.assert_called_once_with(
                f"$events --count=3 --sock='{path}' --session={session} --dropped=1\n"
                '$music --event=303 --changed=pattern --value="YC#4 D E" --seq=18\n'
                '$music --event=303 --changed=distortion --value="on" --seq=19\n'
                '$music --event=303 --changed=drive --value="0.64" --seq=20\n'
                '$events_done',
                require_idle=True,
            )
            self.assertEqual((path, session, 20), module._music_event_cursor)

    async def test_lifecycle_can_be_buffered_entirely_while_busy(self):
        module = module_mira()
        path = Path('/tmp/dj/instance-1.timeline.sock')
        session = 'b' * 32
        snapshot = (path, session, 1, [('lifecycle', 'start')])
        with (patch('gdo.mira.module_mira.current_agent_busy', return_value=True) as busy,
              patch('gdo.audio.tb_pattern.read_music_events', side_effect=[
                  snapshot, TimeoutError, FileNotFoundError, FileNotFoundError, FileNotFoundError,
              ]),
              patch('gdo.mira.module_mira.send_to_mira') as send):
            await module.deliver_music_events()
            await module.deliver_music_events()
            self.assertFalse(module._music_ended_sessions)
            await module.deliver_music_events()
            send.assert_not_called()
            busy.return_value = False
            await module.deliver_music_events()
            await module.deliver_music_events()
            send.assert_called_once_with(
                f'$events --count=4 --sock={path} --session={session}\n'
                '$music --event=start --app=tb303 --seq=1\n'
                '$app --event=start --app=tb303 --seq=1\n'
                '$music --event=quit --app=tb303 --seq=2\n'
                '$app --event=quit --app=tb303 --seq=2\n'
                '$events_done',
                require_idle=True,
            )

    def test_delivery_rechecks_idle_before_ctrl_c(self):
        with (patch('gdo.mira.util.current_agent_busy', side_effect=[False, True]),
              patch('gdo.mira.module_mira.module_mira.instance') as configured,
              patch('gdo.mira.util.tmux_command', return_value=['tmux']),
              patch('gdo.mira.util.subprocess.run') as run):
            configured.return_value.get_config_value.return_value = True
            with self.assertRaises(BlockingIOError):
                send_to_mira('$events --count=1\n$events_done', target='test', require_idle=True)
            run.assert_not_called()
