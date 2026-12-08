import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gdo.mira.method.ipc_diary import ipc_diary
from gdo.mira.module_mira import module_mira


class DiaryIPCTest(unittest.TestCase):
    def test_listener_routes_only_to_mira(self):
        instance = SimpleNamespace(is_enabled=lambda: True, cfg_agent_name=lambda: 'other-agent')
        with patch('gdo.base.IPC.IPC.send_to_dog') as send:
            module_mira.on_new_diary_entry(instance, 7, 15, 24)
            send.assert_not_called()
            instance.cfg_agent_name = lambda: 'mira'
            module_mira.on_new_diary_entry(instance, 7, 15, 24)
            send.assert_called_once_with('mira.ipc_diary', ['7', '15', '24'])

    def test_only_dog_system_dispatch_delivers_to_mira(self):
        params = {'owner': '7', 'entry': '15', 'paragraph': '24'}
        caller = SimpleNamespace(_env_user=SimpleNamespace(is_system=lambda: False),
                                 empty=lambda: None, param_val=params.get)
        instance = SimpleNamespace(is_enabled=lambda: True, cfg_agent_name=lambda: 'mira',
                                   with_liveshow_state=lambda event: event + ' --live=off')
        enabled_diary = SimpleNamespace(is_enabled=lambda: True)
        loader = SimpleNamespace(get_module=lambda name: enabled_diary if name == 'diary' else None)
        with patch('gdo.mira.method.ipc_diary.Application.IS_DOG', True), \
                patch('gdo.mira.method.ipc_diary.ModuleLoader.instance', return_value=loader), \
                patch('gdo.mira.method.ipc_diary.module_mira.instance', return_value=instance), \
                patch('gdo.mira.method.ipc_diary.send_to_mira') as send, \
                patch('gdo.diary.DiaryMira.issue_token', return_value='signed-private-notice') as issue:
            ipc_diary.gdo_execute(caller)
            issue.assert_not_called()
            send.assert_not_called()
            caller._env_user.is_system = lambda: True
            ipc_diary.gdo_execute(caller)
            issue.assert_called_once_with('7', '15', '24')
            send.assert_called_once_with('$diary signed-private-notice --live=off', interrupt=False)
            send.reset_mock()
            issue.return_value = None
            ipc_diary.gdo_execute(caller)
            send.assert_not_called()
