import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gdo.mira.util import send_to_mira, write_chat_event_env


class ChatEventEnvTest(unittest.TestCase):
    def test_replaces_metadata_without_copying_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mira.env'
            write_chat_event_env('$chat --reply-in=52 --lang=de --trigger=$\nprivate body\n$chat_done', path)
            self.assertIn('MIRA_CHAT_REPLY_IN=52\n', path.read_text())
            self.assertIn("MIRA_CHAT_TRIGGER='$'\n", path.read_text())
            self.assertNotIn('private body', path.read_text())
            self.assertEqual(0o640, path.stat().st_mode & 0o777)
            write_chat_event_env('$chat --reply-to=17 --show-host="Giz More"\nprivate body\n$chat_done', path)
            self.assertIn("MIRA_CHAT_SHOW_HOST='Giz More'\n", path.read_text())
            self.assertIn('MIRA_CHAT_REPLY_TO=17\n', path.read_text())
            self.assertNotIn('MIRA_CHAT_REPLY_IN', path.read_text())

    def test_ignores_incomplete_and_other_events(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mira.env'
            write_chat_event_env('$chat --lang=de\nnot done', path)
            write_chat_event_env('$chatjoin --lang=en\n$chat_done', path)
            self.assertFalse(path.exists())

    def test_delivery_records_final_header_before_enter(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mira.env'

            def tmux(command, **kwargs):
                if command[-1] == 'Enter':
                    self.assertIn('MIRA_CHAT_YOU_BUSY=1\n', path.read_text())

            with patch('gdo.mira.util.CHAT_EVENT_ENV', path), \
                 patch('gdo.mira.util.tmux_command', return_value=['tmux']), \
                 patch('gdo.mira.util.subprocess.run', side_effect=tmux), \
                 patch('gdo.mira.util.time.sleep'):
                send_to_mira('$chat --lang=de\nhello\n$chat_done',
                             target='test:0.0', interrupt=False, busy=True)
