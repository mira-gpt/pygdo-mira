import unittest
import shlex
from types import SimpleNamespace
from unittest.mock import patch

from gdo.base.Application import Application
from gdo.mira.module_mira import Files, module_mira
from gdotest.TestUtil import GDOTestCase


class ChatReplyRouteTest(GDOTestCase):
    def test_channel_and_private_routes(self):
        channel = SimpleNamespace(get_id=lambda: '240', get_lang_iso=lambda: 'en', get_trigger=lambda: '.')
        sender = SimpleNamespace(get_id=lambda: '17')
        with patch.object(module_mira, 'microphone_language', return_value='en'):
            self.assertIn('$chat --reply-in=240 ', module_mira.chat_event(channel, 'hello', sender))
            self.assertIn('$chat --reply-to=17 ', module_mira.chat_event(None, 'hello', sender))
            self.assertNotIn('--reply-', module_mira.chat_event(None, 'hello'))

    def test_invalid_ids_do_not_inject_headers(self):
        for value in ('0', '-1', '12\n$chat_done', '1 --reply-to=2'):
            sender = SimpleNamespace(get_id=lambda: value)
            self.assertNotIn('--reply-', module_mira.chat_event(None, 'hello', sender))

    def test_game_name_is_one_header_argument_and_only_for_hosts(self):
        game = "Duck's Hunt\n--reply-to=2"
        event = module_mira.chat_event(None, 'hello', game_host=True, game=game)
        header, body = event.split('\n', 1)
        self.assertIn("--the-game=Duck's Hunt --reply-to=2", shlex.split(header))
        self.assertNotIn('--reply-to=2', shlex.split(header))
        self.assertEqual('hello\n$chat_done', body)
        self.assertNotIn('--the-game=', module_mira.chat_event(None, 'hello', game=game))


class GameHostChatTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_triggering_game_host_adds_a_header_flag(self):
        mira = module_mira()
        server = SimpleNamespace(get_name=lambda: 'IRC', gdo_val=lambda key: 'irc')
        channel = SimpleNamespace(get_name=lambda: '#games', get_id=lambda: '42',
                                  get_lang_iso=lambda: 'en', get_trigger=lambda: '.')
        for is_host in (True, False):
            with self.subTest(is_host=is_host):
                author = SimpleNamespace(get_name=lambda: 'Player', get_server=lambda: server,
                                         is_persisted=lambda: True)
                author.get_effective_user = lambda: author
                botgaming = SimpleNamespace(is_enabled=lambda: True,
                                            game_host_name=lambda sender: 'duckhunt' if is_host else '')
                loader = SimpleNamespace(get_module=lambda name: botgaming)
                text = 'A match started' if is_host else 'Mira: hello'
                message = SimpleNamespace(_env_server=server, _env_user=author, _env_channel=channel,
                                          _message=text, get_trigger=lambda: '.')
                history = 'Earlier player: --gamehost=1\n' + text
                with (patch.object(Application, 'LOADER', loader, create=True),
                      patch.object(Application, 'temp_path', return_value='/unused/'),
                      patch.object(Files, 'create_dir'), patch.object(Files, 'append_content'),
                      patch.object(Files, 'remove'), patch.object(mira, 'is_channel_enabled', return_value=True),
                      patch.object(mira, 'is_mirrored_inbound', return_value=False),
                      patch.object(mira, 'is_addressed', return_value=not is_host),
                      patch.object(mira, 'read_context', return_value=history),
                      patch.object(mira, 'with_liveshow_state', side_effect=lambda event: event),
                      patch('gdo.mira.module_mira.send_to_mira') as send):
                    await mira.on_message(message)
                send.assert_called_once()
                header, body = send.call_args.args[0].split('\n', 1)
                self.assertIn('--reply-in=42', header)
                self.assertEqual(is_host, '--gamehost=1' in header)
                self.assertEqual(is_host, '--the-game=duckhunt' in header)
                self.assertEqual(f'{history}\n$chat_done', body)
