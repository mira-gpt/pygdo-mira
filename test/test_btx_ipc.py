import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gdo.audio.method.say import say
from gdo.base.Application import Application
from gdo.base.IPC import IPC
from gdo.base.Render import Mode
from gdo.mira.method.ipc_btx import ipc_btx, queue_btx
from gdo.video.StarWarsIPC import decode_text, encode_text


class BtxIPCTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        Application.mode(Mode.render_cli)

    def test_queue_waits_for_commit(self):
        with (patch.object(Application, 'db') as db,
              patch.object(Application, 'defer_after_commit') as defer,
              patch.object(IPC, 'send_to_dog') as send):
            db.return_value.is_in_transaction.return_value = True
            queue_btx('Pilot', 'Hello.')
        send.assert_not_called()
        callback, event, args = defer.call_args.args
        self.assertIs(send, callback)
        self.assertEqual('mira.ipc_btx', event)
        self.assertEqual('Pilot\nHello.', decode_text(args[0]))

    def test_the_right_ticker_keeps_two_passes(self):
        method = ipc_btx().input('payload', encode_text('Pilot\nHello.'))
        method.empty = MagicMock()
        with (patch.object(Application, 'IS_DOG', True),
              patch('gdo.mira.method.ipc_btx.MicTicker.enqueue') as right,
              patch.object(method, 'queue_presentation') as present):
            method.gdo_execute()
        right.assert_called_once_with('Pilot: Hello.', repeats=2)
        present.assert_called_once_with('Pilot', 'Hello.')

    def modules(self, mic='de', ticker='pl'):
        mira, video = MagicMock(), MagicMock()
        mira.cfg_mira_livemode.return_value = 'show'
        mira.get_config_val.return_value = ticker
        video.get_config_value.return_value = True
        video.current_mic_language.return_value = mic
        return mira, video

    async def test_translates_for_left_once_and_calls_spk_in_mic_language(self):
        mira, video = self.modules()
        video.translate_thought_text = AsyncMock(side_effect=('Cześć', 'Hallo --lang=en'))
        with (patch('gdo.mira.method.ipc_btx.CommentaryTicker.set') as left,
              patch.object(IPC, 'execute_dog_event', new_callable=AsyncMock) as speak):
            await ipc_btx().present(mira, video, 'Pilot', 'Hello', 'pl', 'de')
        self.assertEqual([('Hello', 'auto', 'pl'), ('Hello', 'auto', 'de')],
                         [call.args for call in video.translate_thought_text.await_args_list])
        left.assert_called_once_with('Pilot: Cześć')
        speak.assert_awaited_once_with('audio.say', ['--text=Pilot: Hallo --lang=en', '--lang=de'])
        speech = say()
        speech._raw_args.add_cli_line(speak.await_args.args[1])
        self.assertEqual('Pilot: Hallo --lang=en', speech._raw_args.get_val('text'))
        self.assertEqual('de', speech._raw_args.get_val('lang'))

    async def test_one_translation_if_languages_match_and_falls_back_to_original(self):
        mira, video = self.modules(ticker='de')
        video.translate_thought_text = AsyncMock(return_value=None)
        with (patch('gdo.mira.method.ipc_btx.CommentaryTicker.set') as left,
              patch.object(IPC, 'execute_dog_event', new_callable=AsyncMock) as speak):
            await ipc_btx().present(mira, video, 'Pilot', 'Hello', 'de', 'de')
        video.translate_thought_text.assert_awaited_once_with('Hello', 'auto', 'de')
        left.assert_called_once_with('Pilot: Hello')
        speak.assert_awaited_once_with('audio.say', ['--text=Pilot: Hello', '--lang=de'])

    async def test_going_to_night_during_translation_suppresses_output(self):
        mira, video = self.modules()

        async def translate(*_):
            mira.cfg_mira_livemode.return_value = 'night'
            return 'Hello'

        video.translate_thought_text = AsyncMock(side_effect=translate)
        with (patch('gdo.mira.method.ipc_btx.CommentaryTicker.set') as left,
              patch.object(IPC, 'execute_dog_event', new_callable=AsyncMock) as speak):
            await ipc_btx().present(mira, video, 'Pilot', 'Hello', 'pl', 'de')
        left.assert_not_called()
        speak.assert_not_awaited()
