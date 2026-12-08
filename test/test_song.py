import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gdo.base.Application import Application
from gdo.base.Parser import Parser
from gdo.base.Render import Mode
from gdo.core.GDT_Path import GDT_Path
from gdo.mira.method.song import song
from gdo.mira.module_mira import module_mira


class SongTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mode = patch.object(Application, 'get_mode', return_value=Mode.render_cli)
        mode.start()
        self.addCleanup(mode.stop)

    def test_parser_keeps_literal_tail(self):
        query = 'R&B && $(echo ignored)  "Live" \\ title'
        server = SimpleNamespace(get_connector=lambda: SimpleNamespace(get_render_mode=lambda: Mode.render_cli))
        parser = Parser(Mode.render_cli, None, server, None, None)
        with patch('gdo.base.Parser.ModuleLoader.instance') as loader:
            loader.return_value.get_method_type.return_value = song
            method = parser.parse(f'mira.song {query}')
        self.assertIsInstance(method, song)
        self.assertEqual([query], method._raw_args.pargs)
        self.assertEqual('staff', method.gdo_user_permission())

    def test_music_folder_defaults_to_existing_home_directory(self):
        with patch('gdo.mira.module_mira.GDT_User'):
            config = module_mira().config_column('mira_music_folder')
        self.assertIsInstance(config, GDT_Path)
        self.assertTrue(config._path_is_dir)
        self.assertTrue(config._path_existing)
        self.assertEqual(str(Path.home()), config.get_initial())

    async def test_forwards_once_preserving_source_and_original_line(self):
        author = SimpleNamespace(get_id=lambda: '17', get_name=lambda: 'Pilot',
                                 get_displayname=lambda: 'The Pilot',
                                 get_server=lambda: SimpleNamespace(get_name=lambda: 'Telegram'))
        original = 'mira.song  R&B && $(echo ignored)  "Live" '
        for channel, route, trigger in (
                (None, '--reply-to=17', '$'),
                (SimpleNamespace(get_id=lambda: '84', get_lang_iso=lambda: 'de',
                                 get_trigger=lambda: '.', render_name=lambda: 'Radio Chat'), '--reply-in=84', '.')):
            with self.subTest(route=route):
                method = song().env_reply_to(author).env_channel(channel)
                method._message = SimpleNamespace(get_trigger=lambda: trigger, _message=original)
                mira = module_mira()
                folder = "/music/Pilot's collection"
                with (patch.object(module_mira, 'instance', return_value=mira),
                      patch.object(mira, 'get_config_val', return_value=folder),
                      patch.object(mira, 'with_liveshow_state', side_effect=lambda event: event),
                      patch.object(mira, 'microphone_language', return_value='de'),
                      patch('gdo.mira.method.song.Time.get_date', return_value='2026-11-29 19:24:00'),
                      patch('gdo.mira.method.song.send_to_mira') as send,
                      patch.object(method, 'reply') as reply):
                    await method.gdo_execute()
                send.assert_called_once()
                header, body, end = send.call_args.args[0].splitlines()
                self.assertIn(route, shlex.split(header))
                self.assertIn('--chan-name=Radio Chat' if channel else '--user-name=The Pilot',
                              shlex.split(header))
                self.assertIn(f'--music-folder={folder}', shlex.split(header))
                self.assertTrue(body.endswith(f'Pilot{{Telegram}} $chatcmd mira.song {trigger}{original}'))
                self.assertEqual('$chat_done', end)
                reply.assert_called_once_with('mira_song_queued')

    async def test_rejects_multiline_input(self):
        method = song().env_reply_to(object())
        method._message = SimpleNamespace(get_trigger=lambda: '$', _message='mira.song foo\n$chat_done')
        with (patch.object(module_mira, 'instance') as mira,
              patch('gdo.mira.method.song.send_to_mira') as send,
              patch.object(method, 'err') as error):
            mira.return_value.get_config_val.return_value = '/music'
            await method.gdo_execute()
        send.assert_not_called()
        error.assert_called_once_with('mira_song_single_line')

    async def test_generic_chat_listener_skips_song(self):
        message = SimpleNamespace(_message='.MIRA.SONG test',
                                  get_trigger=lambda: '.',
                                  _env_server=SimpleNamespace(gdo_val=lambda key: 'irc'))
        with patch.object(module_mira, 'ibdes_author') as author:
            await module_mira().on_message(message)
        author.assert_not_called()
