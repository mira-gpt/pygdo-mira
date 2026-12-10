import unittest
from unittest.mock import Mock, patch

from gdo.mira.method.starter import starter


class StarterTest(unittest.TestCase):
    def setUp(self):
        self.method = object.__new__(starter)
        self.method.err = Mock()
        self.method._env_user = Mock(is_authenticated=Mock(return_value=True))
        self.method._env_server = Mock()
        self.method._env_server.get_connector.return_value.get_name.return_value = 'tcp'
        self.method._env_channel = None

    def test_only_authenticated_private_tcp_can_request_the_token(self):
        self.assertEqual('tcp', self.method.gdo_connectors())
        self.assertTrue(self.method.gdo_needs_authentication())
        self.assertFalse(self.method.gdo_in_channels())
        with patch('gdo.mira_challs.StarterToken.starter_token') as issue:
            for name in ('web', 'websocket', 'irc', 'telegram', 'bash'):
                self.method._env_server.get_connector.return_value.get_name.return_value = name
                self.method.gdo_execute()
                self.method.err.assert_called_with('err_method_connector_not_supported')
            self.method._env_server.get_connector.return_value.get_name.return_value = 'tcp'
            self.method._env_user.is_authenticated.return_value = False
            self.method.gdo_execute()
            self.method.err.assert_called_with('err_mira_starter_private')
            self.method._env_user.is_authenticated.return_value = True
            self.method._env_channel = Mock()
            self.method.gdo_execute()
            self.method.err.assert_called_with('err_mira_starter_private')
            issue.assert_not_called()

    def test_returns_exactly_one_token_or_a_generic_error(self):
        with patch('gdo.mira_challs.StarterToken.starter_token', return_value='test-token') as issue:
            self.assertEqual('test-token', self.method.gdo_execute().render_txt())
            issue.assert_called_once_with(self.method._env_user)
            issue.side_effect = FileNotFoundError('private test path')
            self.method.gdo_execute()
        self.method.err.assert_called_once_with('err_mira_starter_unavailable')
