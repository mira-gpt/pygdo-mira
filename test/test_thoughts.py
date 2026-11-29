from importlib import import_module
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch

from gdo.base.Application import Application
from gdo.base.Render import Mode


command = import_module('gdo.mira.method.thoughts')


class ThoughtsTest(IsolatedAsyncioTestCase):
    async def run_command(self, *positionals, transactional=False, whisper=('de', 'en')):
        with patch.object(Application, 'get_mode', return_value=Mode.render_cli):
            method = command.thoughts()
            method._raw_args.pargs.extend(positionals)
            method.reply = Mock()
            method.err = Mock()
            audio = SimpleNamespace(get_config_val=Mock(return_value='en'), save_config_val=AsyncMock())
            mira = SimpleNamespace(save_config_val=AsyncMock())
            video = SimpleNamespace(save_config_val=AsyncMock())
            db = SimpleNamespace(is_in_transaction=lambda: transactional)
            with (patch.object(command.module_audio, 'instance', return_value=audio),
                  patch.object(command.module_mira, 'instance', return_value=mira),
                  patch.object(command.module_video, 'instance', return_value=video),
                  patch.object(command, 'whisper_languages', return_value=whisper),
                  patch.object(Application, 'db', return_value=db),
                  patch.object(Application, 'defer_after_commit') as defer,
                  patch.object(command.IPC, 'send_to_dog') as send):
                await method.gdo_execute()
                if transactional and not method.err.called:
                    defer.assert_called_once_with(send, 'video.ipc_thoughts', ['1', '1'])
                    send.assert_not_called()
            return method, audio, mira, video, send

    async def test_all_four_arguments_are_positional(self):
        method, audio, mira, video, _ = await self.run_command('1', 'de', 'en', '1', transactional=True)
        self.assertEqual([1, 2, 3, 4], [field._position for field in method.parameters().values()])
        self.assertEqual('owner', method.gdo_user_permission())
        self.assertEqual([call('audio_microphone_language', 'de'), call('audio_microphone', '1')],
                         audio.save_config_val.await_args_list)
        mira.save_config_val.assert_awaited_once_with('mira_ticker_baselang', 'en')
        video.save_config_val.assert_awaited_once_with('video_thoughts_translate', '1')

    async def test_defaults_keep_voice_and_leave_microphone_off(self):
        _, audio, mira, video, send = await self.run_command('1')
        audio.save_config_val.assert_awaited_once_with('audio_microphone', '0')
        mira.save_config_val.assert_not_awaited()
        video.save_config_val.assert_awaited_once_with('video_thoughts_translate', '0')
        send.assert_called_once_with('video.ipc_thoughts', ['1', '1'])

    async def test_null_base_does_not_change_ticker_language(self):
        _, audio, mira, video, send = await self.run_command('0', 'de', 'null', '1')
        audio.save_config_val.assert_awaited_with('audio_microphone', '1')
        mira.save_config_val.assert_not_awaited()
        video.save_config_val.assert_awaited_once_with('video_thoughts_translate', '0')
        send.assert_called_once_with('video.ipc_thoughts', ['0', '0'])

    async def test_unsupported_transcription_does_not_change_settings(self):
        method, audio, mira, video, send = await self.run_command('1', 'de', 'en', '1', whisper=('en',))
        method.err.assert_called_once_with('audio_mic_language_unsupported', ('de',))
        for module in (audio, mira, video):
            module.save_config_val.assert_not_awaited()
        send.assert_not_called()
