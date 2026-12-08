import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gdo.mira.module_mira import module_mira


def account(until, effective=None):
    user = SimpleNamespace(get_setting_val=lambda key: {'is_ignored_until': until}[key])
    user.get_effective_user = lambda: effective or user
    return user


class IgnoredUserTest(unittest.IsolatedAsyncioTestCase):
    def test_only_future_expiry_ignores(self):
        for value in (None, '', 'not a date', '2000-01-01 01:00:00'):
            with self.subTest(value=value):
                self.assertFalse(module_mira.is_user_ignored(account(value)))
        self.assertTrue(module_mira.is_user_ignored(account('2999-01-01 01:00:00')))

    def test_linked_or_routed_user_can_be_ignored(self):
        future = '2999-01-01 01:00:00'
        self.assertTrue(module_mira.is_user_ignored(account('', account(future))))
        self.assertTrue(module_mira.is_user_ignored(account(future, account(''))))

    async def test_ignored_message_never_reaches_mira_context(self):
        mira = module_mira()
        message = SimpleNamespace(
            _env_channel=object(),
            _env_server=SimpleNamespace(gdo_val=lambda key: 'irc'),
            _env_user=account(''),
            _env_reply_to=account('2999-01-01 01:00:00'),
            _message='Mira, hello',
            get_trigger=lambda: '$',
        )
        with (
            patch.object(mira, 'is_channel_enabled', return_value=True),
            patch('gdo.mira.module_mira.Files.append_content') as append,
            patch('gdo.mira.module_mira.send_to_mira') as send,
        ):
            await mira.on_message(message)
        append.assert_not_called()
        send.assert_not_called()
