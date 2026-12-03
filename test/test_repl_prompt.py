import unittest
from unittest.mock import patch

from gdo.mira.util import send_repl_prompt


class ReplPromptTest(unittest.TestCase):
    @patch('gdo.mira.util.write_chat_event_env')
    @patch('gdo.mira.util.tmux_target', return_value='mira-codex:0.0')
    @patch('gdo.mira.util.tmux_command', return_value=['tmux'])
    @patch('gdo.mira.util.subprocess.run')
    def test_sends_literal_text_and_only_one_enter(self, run, command, target, metadata):
        text = '  Grüß dich\n$chat_done  '
        send_repl_prompt(text)
        load, paste, delete = run.call_args_list
        self.assertEqual(text, load.kwargs['input'])
        name = load.args[0][3]
        self.assertEqual(['tmux', 'paste-buffer', '-r', '-p', '-t', 'mira-codex:0.0',
                          '-b', name, ';', 'send-keys', '-t', 'mira-codex:0.0', 'Enter'], paste.args[0])
        self.assertEqual(['tmux', 'delete-buffer', '-b', name], delete.args[0])
        metadata.assert_not_called()

    def test_rejects_terminal_controls(self):
        with patch('gdo.mira.util.tmux_command') as command:
            for text in ('\x00', '\x03', 'hello\x1b[201~', '  '):
                with self.subTest(text=text), self.assertRaises(ValueError):
                    send_repl_prompt(text)
            command.assert_not_called()
