import json
import os
import re
import tempfile
import time
from pathlib import Path

from gdo.base.Application import Application
from gdo.base.Method import Method
from gdo.core.GDT_String import GDT_String


SESSION_ID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'


def queue_click(root: Path, session: str, label: str) -> bool:
    """Use Firefox Assist's structured exact-label click in the top frame."""
    if (not isinstance(session, str) or not re.fullmatch(SESSION_ID, session)
            or not isinstance(label, str) or not label.strip() or len(label) > 160
            or label.splitlines() != [label] or '\0' in label):
        return False
    state = json.loads((root / f'{session}.json').read_text(encoding='utf-8'))
    frame = root / f'{session}.frame-0.json'
    if (not isinstance(state, dict) or state.get('sessionId') != session or state.get('type') == 'session_stopped'
            or state.get('humanControl') or not 0 <= time.time() - frame.stat().st_mtime <= 60):
        return False
    actions = root / 'actions'
    actions.mkdir(mode=0o770, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=actions, prefix=f'{session}-', delete=False) as draft:
        path = Path(draft.name)
        try:
            json.dump({'sessionId': session, 'frameId': 0,
                       'action': {'kind': 'click_text', 'text': label}}, draft)
            draft.flush()
            os.chmod(path, 0o660)
            os.replace(path, path.with_suffix('.json'))
        finally:
            path.unlink(missing_ok=True)
    return True


class click(Method):
    def gdo_connectors(self) -> str:
        return 'bash'

    def gdo_user_permission(self) -> str:
        return 'owner'

    def gdo_needs_authentication(self) -> bool:
        return True

    def gdo_in_channels(self) -> bool:
        return False

    def gdo_is_auto_testable(self) -> bool:
        return False

    def gdo_transactional(self) -> bool:
        return False

    def gdo_parameters(self):
        return [GDT_String('session').ascii().pattern(f'^{SESSION_ID}$').not_null().positional(),
                GDT_String('label').minlen(1).maxlen(160).not_null().positional()]

    def gdo_execute(self):
        root = Path(Application.file_path('temp/mira_firefox_assist'))
        try:
            if queue_click(root, self.param_val('session'), self.param_val('label')):
                return self.reply('mira_click_queued')
        except (OSError, ValueError):
            pass
        return self.err('mira_click_unavailable')
