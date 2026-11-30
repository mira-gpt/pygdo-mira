import asyncio
import shlex
from pathlib import Path
from subprocess import CalledProcessError

from gdo.base.Application import Application
from gdo.base.GDT import GDT
from gdo.base.Method import Method
from gdo.core.GDT_RestOfText import GDT_RestOfText
from gdo.date.Time import Time
from gdo.mira.module_mira import module_mira
from gdo.mira.util import send_to_mira, websocket_ai_allowed


class song(Method):
    @classmethod
    def gdo_cli_literal_tail(cls) -> bool:
        return True

    def gdo_user_permission(self) -> str:
        return 'staff'

    def gdo_parameters(self) -> list[GDT]:
        return [GDT_RestOfText('query').not_null().max(512)]

    async def gdo_execute(self) -> GDT:
        message = getattr(self, '_message', None)
        if not websocket_ai_allowed(self._env_server, message):
            return self.err('err_ws_mira_ai_disabled')
        if message is None or self._env_reply_to is None:
            return self.err('mira_song_chat_only')

        mira = module_mira.instance()
        channel = self._env_channel
        author = self._env_reply_to
        original = message.get_trigger() + message._message
        folder = Path(mira.get_config_val('mira_music_folder') or Path.home())
        if not folder.is_absolute():
            folder = Path(Application.file_path(str(folder)))
        if (original.splitlines() != [original] or '\0' in original
                or str(folder).splitlines() != [str(folder)] or '\0' in str(folder)):
            return self.err('mira_song_single_line')

        record = (f'{Time.get_date()} {mira.ibdes_channel(channel)} '
                  f'{author.get_name()}{{{author.get_server().get_name()}}} '
                  f'$chatcmd mira.song {original}')
        header, body = mira.with_liveshow_state(mira.chat_event(channel, record, author)).split('\n', 1)
        if ' --reply-' not in header:
            return self.err('mira_song_chat_only')
        event = f'{header} --music-folder={shlex.quote(str(folder))}\n{body}'
        try:
            await asyncio.to_thread(send_to_mira, event)
        except (OSError, CalledProcessError, RuntimeError):
            return self.err('mira_song_unavailable')
        return self.reply('mira_song_queued')
