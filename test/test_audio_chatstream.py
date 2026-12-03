import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from gdo.mira.module_mira import module_mira


class AudioChatStreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_microphone_event_uses_agent_bridge_without_interrupt(self):
        event = '$chatstream 12 --lang=en --call=mic --seq=0 --status=final --user=42\nHello'
        with patch('gdo.mira.module_mira.send_to_mira') as send, \
                patch.object(module_mira, 'cfg_mira_livemode', return_value='discuss'):
            await module_mira().on_audio_chatstream(event)
        send.assert_called_once_with(event.replace('\n', ' --ticker-baselang=en --live=discuss --show-host=unknown\n', 1), interrupt=False)

    def test_state_reports_off_and_unknown(self):
        mira = module_mira()
        event = '$chat --lang=en\nhello\n$chat_done'
        with patch.object(mira, 'cfg_mira_livemode', return_value='off'), \
             patch.object(mira, 'microphone_language', return_value='de'):
            self.assertEqual('$chat --lang=en --mic-lang=de --ticker-baselang=en --live=off --show-host=unknown\nhello\n$chat_done', mira.with_liveshow_state(event))
        with patch.object(mira, 'cfg_mira_livemode', side_effect=RuntimeError('unavailable')):
            self.assertIn('--live=unknown', mira.with_liveshow_state(event))

    def test_legacy_setting_and_explicit_modes(self):
        mira = module_mira()
        with patch.object(mira, 'get_config_val', return_value=None), patch.object(mira, 'get_config_value', return_value=True):
            self.assertEqual('show', mira.cfg_mira_livemode())
        with patch.object(mira, 'get_config_val', return_value=None), patch.object(mira, 'get_config_value', return_value=False):
            self.assertEqual('off', mira.cfg_mira_livemode())
        with patch.object(mira, 'get_config_val', return_value='cohost'):
            self.assertEqual('show', mira.cfg_mira_livemode())
        for mode in ('off', 'work', 'show', 'stream', 'discuss', 'recording', 'night'):
            with patch.object(mira, 'get_config_val', return_value=mode):
                self.assertEqual(mode, mira.cfg_mira_livemode())
        with patch.object(mira, 'get_config_val', return_value='night'):
            self.assertIn('--live=night', mira.with_liveshow_state('$chat\nhello\n$chat_done'))

    async def test_recording_is_forwarded_to_agent(self):
        event = '$chatstream 12 --lang=en --call=mic --seq=0 --status=final --user=42\nHello'
        with patch('gdo.mira.module_mira.send_to_mira') as send, \
                patch.object(module_mira, 'cfg_mira_livemode', return_value='recording'):
            await module_mira().on_audio_chatstream(event)
        send.assert_called_once_with(event.replace('\n', ' --ticker-baselang=en --live=recording --show-host=unknown\n', 1), interrupt=False)

    def test_host_is_quoted_and_bad_values_are_rejected(self):
        mira = module_mira()
        host = MagicMock()
        host.get_name.return_value = 'Giz More'
        with patch.object(mira, 'cfg_mira_livemode', return_value='recording'), \
             patch.object(mira, 'get_config_value', return_value=host), \
             patch.object(mira, 'microphone_language', return_value='en'):
            self.assertEqual("$chat --mic-lang=en --ticker-baselang=en --live=recording --show-host='Giz More'\nbody",
                             mira.with_liveshow_state('$chat\nbody'))
        host.get_name.return_value = 'x\nforged'
        with patch.object(mira, 'cfg_mira_livemode', return_value='recording'), \
             patch.object(mira, 'get_config_value', return_value=host):
            self.assertIn('--show-host=unknown', mira.with_liveshow_state('$chat\nbody'))

    def test_ticker_language_is_configurable_and_not_duplicated(self):
        mira = module_mira()
        with patch.object(mira, 'cfg_mira_livemode', return_value='show'), \
                patch.object(mira, 'get_config_val', return_value='de'), \
                patch.object(mira, 'get_config_value', return_value=None):
            event = mira.with_liveshow_state('$chatstream 12 --lang=ar\nhello')
            self.assertIn('--ticker-baselang=de', event.split('\n')[0])
            existing = mira.with_liveshow_state('$chatstream 12 --ticker-baselang=fr\nhello')
            self.assertEqual(1, existing.count('--ticker-baselang='))
            self.assertIn('--ticker-baselang=fr', existing)

    def test_goal_event_keeps_message_after_flags(self):
        mira = module_mira()
        with patch.object(mira, 'cfg_mira_livemode', return_value='off'), \
             patch.object(mira, 'get_config_value', return_value=None):
            self.assertEqual('intro\n\n$chatgoal --live=off --show-host=unknown task',
                             mira.with_liveshow_state('intro\n\n$chatgoal task'))
            self.assertEqual('$chatstreambegin 12 --live=off --show-host=unknown',
                             mira.with_liveshow_state('$chatstreambegin 12'))

    def test_heartbeat_keeps_channel_language_and_gets_show_context(self):
        mira = module_mira()
        channel = SimpleNamespace(get_id=lambda: 84, get_lang_iso=lambda: 'de')
        host = SimpleNamespace(get_name=lambda: 'Giz More')
        payload = '#84 Example: hello\n$chat_done'
        with patch.object(mira, 'cfg_mira_livemode', return_value='show'), \
             patch.object(mira, 'get_config_val', return_value='en'), \
             patch.object(mira, 'get_config_value', return_value=host), \
             patch.object(mira, 'microphone_language', return_value='pl'):
            event = mira.with_liveshow_state(mira.heartbeat_event(channel, payload))
        self.assertEqual(
            "$heartbeat #84 --lang=de --mic-lang=pl --ticker-baselang=en"
            " --live=show --show-host='Giz More'\n" + payload,
            event,
        )
