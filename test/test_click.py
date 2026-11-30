import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from gdo.base.Application import Application
from gdo.base.Render import Mode
from gdo.mira.method.click import click, queue_click


class ClickTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.session = str(uuid4())
        self.state = self.root / f'{self.session}.json'
        self.frame = self.root / f'{self.session}.frame-0.json'
        self.frame.touch()
        self.set_state('session_started')

    def set_state(self, kind, **values):
        self.state.write_text(json.dumps({'sessionId': self.session, 'type': kind, **values}))

    def test_enqueues_exact_label_as_data_for_named_session(self):
        self.assertTrue(queue_click(self.root, self.session, 'Jetzt abspielen'))
        action, = (self.root / 'actions').iterdir()
        self.assertEqual('.json', action.suffix)
        self.assertEqual({'sessionId': self.session, 'frameId': 0,
                          'action': {'kind': 'click_text', 'text': 'Jetzt abspielen'}},
                         json.loads(action.read_text()))

    def test_refuses_invalid_target_and_stale_snapshot(self):
        self.assertFalse(queue_click(self.root, '../invalid', 'Play'))
        self.assertFalse(queue_click(self.root, self.session, 'Play\nPause'))
        stale = time.time() - 90
        os.utime(self.frame, (stale, stale))
        self.assertFalse(queue_click(self.root, self.session, 'Play'))
        self.assertFalse((self.root / 'actions').exists())

    def test_refuses_stopped_and_paused_sessions(self):
        self.set_state('session_stopped')
        self.assertFalse(queue_click(self.root, self.session, 'Play'))
        self.set_state('session_started', humanControl=True)
        self.assertFalse(queue_click(self.root, self.session, 'Play'))

    def test_requires_owner_on_bash(self):
        with patch.object(Application, 'get_mode', return_value=Mode.render_cli):
            method = click()
        self.assertEqual('bash', method.gdo_connectors())
        self.assertEqual('owner', method.gdo_user_permission())
        self.assertTrue(method.gdo_needs_authentication())
        self.assertFalse(method.gdo_in_channels())
