from __future__ import annotations

import asyncio
import json
import re
import shlex
from collections import deque
from datetime import datetime, timezone
from subprocess import CalledProcessError
from pathlib import Path
from urllib.parse import quote

from gdo.base.Message import Message
from gdo.base.Application import Application
from gdo.base.GDO_Module import GDO_Module
from gdo.base.GDO import GDO
from gdo.base.GDT import GDT
from gdo.base.Logger import Logger
from gdo.base.Render import Mode
from gdo.base.Util import Files, Strings
from gdo.core.GDO_User import GDO_User
from gdo.core.GDT_User import GDT_User
from gdo.core.GDT_Bool import GDT_Bool
from gdo.core.GDT_Decimal import GDT_Decimal
from gdo.core.GDT_Path import GDT_Path
from gdo.core.GDT_String import GDT_String
from gdo.core.GDT_Text import GDT_Text
from gdo.core.connector.Bash import Bash
from gdo.date.GDT_Duration import GDT_Duration
from gdo.date.GDT_DateTime import GDT_DateTime
from gdo.date.Time import Time
from gdo.mira.util import current_agent_busy, send_to_mira, websocket_ai_allowed
from gdo.mira.GDT_ElevenDBGSaltMap import GDT_ElevenDBGSaltMap
from gdo.mira.GDT_MiraMood import GDT_MiraMood
from gdo.mira.GDT_MiraLiveMode import GDT_MiraLiveMode
from gdo.mira.MixxxEvents import MixxxEvents

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gdo.ui.GDT_Page import GDT_Page


# Default address retained for callers that need the conventional Mira name.
MIRA_ADDRESS = re.compile(r'(?<![a-z])mira(?![a-z])', re.IGNORECASE)
CHAT_CONTEXT_MAX_BYTES = 7_770
CHATJOIN_BATCH_DELAY = 0.5
CHATJOIN_BATCH_MAX = 48
SHADOWLAMB_POLL_DELAY = 0.25
HEALTH_DELAY = 30
HEARTBEAT_CHECK_DELAY = 1
CURRENT_SONG_CHECK_DELAY = 5
MUSIC_EVENT_CHECK_DELAY = 0.4
# A WebSocket/Web mirror of an IRC line can arrive a few milliseconds after
# the original line.  Keep it out of Mira's conversational context without
# suppressing a deliberate repeated line on the same connector.
INBOUND_MIRROR_WINDOW = 1.0


class module_mira(GDO_Module):

    HEALTH_STATES: dict[str, bool] = {}
    HEARTBEAT_ACTIVITY: dict[str, tuple] = {}
    HEARTBEAT_SENT: set[str] = set()
    INBOUND_CONTEXT: dict[tuple[str, str, str], tuple[str, float]] = {}

    def __init__(self):
        super().__init__()
        self._chatjoin_batches = {}
        self._music_event_cursor: tuple[Path, str, int] | None = None
        self._music_event_job: asyncio.Task | None = None
        self._music_event_last = None
        self._music_ended_sessions = deque(maxlen=16)
        self._mixxx_events = MixxxEvents()
        self._mixxx_event_reader: asyncio.Task | None = None

    ##########
    # Module #
    ##########

    def gdo_classes(self) -> list[type[GDO]]:
        from gdo.mira.GDO_MiraFAQ import GDO_MiraFAQ
        from gdo.mira.GDO_MiraTeam import GDO_MiraTeam
        return [GDO_MiraFAQ, GDO_MiraTeam]

    def gdo_dependencies(self) -> list:
        return [
            'chat',
            'audio',
            'video',
            'translate',
        ]

    def gdo_main_method_name(self) -> str:
        return 'hey_there'

    async def gdo_install(self):
        from gdo.mira.Teams import seed_teams
        seed_teams()

    def gdo_module_config(self) -> list[GDT]:
        return [
            GDT_String('agent_name').ascii().minlen(1).maxlen(32).not_null().initial('mira'),
            GDT_ElevenDBGSaltMap(),
            GDT_String('agent_session_id').ascii().maxlen(128),
            GDT_Text('agent_skill_tags').tooltip('tt_agent_skill_tags'),
            GDT_Bool('agent_ctrlc').not_null().initial('1'),
            GDT_String('mira_triggered_by').maxlen(192).not_null().initial('mira,allagents').tooltip('tt_mira_triggered_by'),
            GDT_MiraMood('mira_mood').not_null().initial('idle').tooltip('tt_mira_mood'),
            GDT_MiraLiveMode().tooltip('tt_mira_livemode'),
            GDT_User('mira_show_host').tooltip('tt_mira_show_host'),
            GDT_String('mira_show_title').maxlen(160),
            GDT_String('mira_ticker_baselang').ascii().minlen(2).maxlen(3).pattern(r'^[a-z]{2,3}$').not_null().initial('en').tooltip('tt_mira_ticker_baselang'),
            GDT_Decimal('mira_btx_creds_per_letter').digits(8, 2).precision(2).min(0).max(99999999).not_null().initial('1.00').tooltip('tt_mira_btx_creds_per_letter'),
            GDT_Bool('mira_current_song_enabled').not_null().initial('1').tooltip('tt_mira_current_song_enabled'),
            GDT_Bool('mira_music_events_enabled').not_null().initial('0').tooltip('tt_mira_music_events_enabled'),
            GDT_Path('mira_music_folder').existing_dir().initial(str(Path.home())).tooltip('tt_mira_music_folder'),
            GDT_Duration('live_away_msg_cycle_time').not_null().min(.2).max(300).initial('1s 420ms').tooltip('tt_mira_live_away_msg_cycle_time'),
            # Read existing installations until an explicit new mode is saved.
            GDT_Bool('mira_quacking').initial('0').hidden(),
            GDT_Duration('heartbeat_delay').not_null().units(4, True).initial_value(1337.420320),
            GDT_Bool('goalbeat_enabled').not_null().initial('0'),
            GDT_Duration('goalbeat_delay').not_null().min(Time.ONE_MINUTE).initial('30m'),
            GDT_String('goalbeat_message').minlen(1).maxlen(192).pattern(r'\A[^\r\n\x00]+\Z').not_null().initial('Carry on if you have goals, or ask gizmore{telegram}'),
            GDT_Duration('context_max_age').not_null().min(Time.ONE_MINUTE).max(Time.ONE_DAY).initial('15m'),
        ]

    def cfg_agent_name(self) -> str:
        return self.get_config_value('agent_name')

    def cfg_mira_livemode(self) -> str:
        mode = self.get_config_val('mira_livemode')
        if mode == 'cohost':
            # Preserve existing live-show intent without retaining a separate mode.
            return 'show'
        if mode in GDT_MiraLiveMode.MODES:
            return mode
        return 'show' if self.get_config_value('mira_quacking') else 'off'

    def cfg_mira_mood(self) -> str:
        mood = self.get_config_val('mira_mood')
        return mood if mood in ('idle', 'quacking', 'sad', 'high', 'music', 'tipsy', 'drunk', 'embarrassed', 'angry', 'inlove', 'trip', 'tired', 'zzz', 'coffee', 'shower') else 'idle'

    @staticmethod
    def address_pattern(agent_name: str) -> re.Pattern:
        """Match an agent name as a standalone word in natural chat text."""
        return re.compile(rf'(?<![a-z]){re.escape(agent_name)}(?![a-z])', re.IGNORECASE)

    def is_addressed(self, payload: str) -> bool:
        names = self.get_config_val('mira_triggered_by') or ''
        return any(self.address_pattern(name).search(payload)
                   for name in (part.strip() for part in names.split(',')) if name)

    def cfg_heartbeat_delay(self) -> float:
        return self.get_config_value('heartbeat_delay')

    def cfg_context_max_age(self) -> float:
        return self.get_config_value('context_max_age')

    def gdo_user_config(self) -> list[GDT]:
        # Permission for private conversations forwarded to Mira. Public
        # channel interaction stays open for normal community use.
        return [
            GDT_Bool('mira_enabled').not_null().initial('1').hidden(),
            GDT_DateTime('is_ignored_until').secret().hidden(),
            GDT_Text('is_ignored_reason').maxlen(192).secret().hidden(),
        ]

    def gdo_user_settings(self) -> list[GDT]:
        return []

    def gdo_init(self):
        from gdo.mira.CurrentSong import CurrentSongMonitor
        self.current_song_monitor = CurrentSongMonitor()
        type(self).HEALTH_STATES = {}
        type(self).HEARTBEAT_ACTIVITY = {}
        type(self).HEARTBEAT_SENT = set()
        type(self).INBOUND_CONTEXT = {}

    def gdo_load_scripts(self, page: 'GDT_Page'):
        self.add_js('js/pygdo-mira.js')
        self.add_css('css/pygdo-mira.css')

    ##########
    # Events #
    ##########

    async def get_mira(self) -> GDO_User|None:
        """
        Here you are honey. welcome to the crew ;)
        """
        return await Bash.get_server().get_or_create_user('mira')

    def gdo_subscribe_events(self):
        # Application.EVENTS.add_timer_async(self.cfg_heartbeat_delay(), self.mira_is_alive, 69_696_969)
        Application.EVENTS.add_timer_async(HEALTH_DELAY, self.health_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.add_timer_async(self.get_config_value('goalbeat_delay'), self.goalbeat_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.add_timer_async(HEARTBEAT_CHECK_DELAY, self.heartbeat_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.add_timer_async(SHADOWLAMB_POLL_DELAY, self.shadowlamb_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.add_timer_async(CURRENT_SONG_CHECK_DELAY, self.current_song_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.add_timer_async(MUSIC_EVENT_CHECK_DELAY, self.music_events_timer, Application.EVENTS.FOREVER)
        Application.EVENTS.subscribe_times('new_message', self.on_new_message, 2_238_239_328)
        Application.EVENTS.subscribe_times('msg_sent', self.on_sent_message, 2_238_239_328)
        Application.EVENTS.subscribe_times('user_joined_channel', self.on_user_joined_channel, 2_238_239_328)
        Application.EVENTS.subscribe('gdo_stream_new_viewer_address', self.on_livestream_join)
        Application.EVENTS.subscribe_times('audio_chatstream', self.on_audio_chatstream, 2_238_239_328)
        self.subscribe('clear_cache', self.on_cc)
        self.subscribe('mira_new_diary_entry', self.on_new_diary_entry)

    def on_new_diary_entry(self, owner: int, entry: int, paragraph: int):
        if not self.is_enabled() or self.cfg_agent_name() != 'mira':
            return
        from gdo.base.IPC import IPC
        IPC.send_to_dog('mira.ipc_diary', [str(owner), str(entry), str(paragraph)])

    async def music_events_timer(self):
        if not Application.IS_DOG:
            return
        if not self.get_config_value('mira_music_events_enabled'):
            if self._mixxx_event_reader and not self._mixxx_event_reader.done():
                self._mixxx_event_reader.cancel()
            return
        if self._mixxx_event_reader is None or self._mixxx_event_reader.done():
            from gdo.audio.mixxx_socket import socket_path
            from gdo.audio.module_audio import module_audio
            configured = module_audio.instance().get_config_val('audio_mixxx_socket')
            self._mixxx_event_reader = asyncio.create_task(self._mixxx_events.listen(socket_path(configured)))
        if self._music_event_job is None or self._music_event_job.done():
            self._music_event_job = asyncio.create_task(self.deliver_music_updates())

    async def deliver_music_updates(self):
        await self.deliver_music_events()
        if (batch := self._mixxx_events.batch()) is None:
            return
        seq, message = batch
        try:
            if await asyncio.to_thread(current_agent_busy) is not False:
                return
            await asyncio.to_thread(send_to_mira, message, require_idle=True)
        except (OSError, ValueError, CalledProcessError):
            return
        self._mixxx_events.acknowledge(seq)

    async def deliver_music_events(self):
        from gdo.audio.tb_pattern import read_music_events

        try:
            live = await asyncio.to_thread(read_music_events, 1)
        except (FileNotFoundError, ConnectionRefusedError):
            live = None
        except (OSError, ValueError):
            # Timeouts or invalid reads do not prove that the app has quit.
            live = self._music_event_last
        last = self._music_event_last
        if last and (live is None or last[:2] != live[:2]):
            path, session, revision, events = last
            self._music_ended_sessions.append((path, session, revision + 1, [*events, ('lifecycle', 'quit')]))
        self._music_event_last = live

        pending = self._music_ended_sessions[0] if self._music_ended_sessions else live
        if pending is None or await asyncio.to_thread(current_agent_busy) is not False:
            return
        path, session, revision, events = pending
        try:
            cursor = self._music_event_cursor
            seen = cursor[2] if cursor and cursor[:2] == (path, session) else 0
            first = revision - len(events) + 1
            new = [(seq, field, value) for seq, (field, value) in enumerate(events, first) if seq > seen]
            if not new:
                if self._music_ended_sessions:
                    self._music_ended_sessions.popleft()
                return
            dropped = max(0, first - seen - 1)
            extra = f' --dropped={dropped}' if dropped else ''
            lines = []
            for seq, field, value in new:
                if field == 'lifecycle':
                    lines.extend(f'${kind} --event={value} --app=tb303 --seq={seq}' for kind in ('music', 'app'))
                else:
                    lines.append(f'$music --event=303 --changed={field} --value={json.dumps(value)} --seq={seq}')
            header = f'$events --count={len(lines)} --sock={shlex.quote(str(path))} --session={session}{extra}'
            await asyncio.to_thread(send_to_mira, '\n'.join([header, *lines, '$events_done']), require_idle=True)
        except (OSError, ValueError, CalledProcessError):
            # A stopped/old app or busy Codex must not advance the cursor.
            return
        self._music_event_cursor = (path, session, revision)
        if self._music_ended_sessions:
            self._music_ended_sessions.popleft()

    async def current_song_timer(self):
        if not Application.IS_DOG:
            return
        if self.cfg_mira_livemode() not in ('show', 'recording'):
            self.current_song_monitor.player_tracks.clear()
            self.current_song_monitor.current = None
            return
        enabled = self.get_config_val('mira_current_song_enabled')
        if enabled in ('0', 0, False):
            return
        try:
            await self.current_song_monitor.poll()
        except (ImportError, OSError, KeyError, ValueError, RuntimeError, asyncio.TimeoutError):
            # The desktop session or a player may be temporarily unavailable.
            self.current_song_monitor.current = None

    async def on_audio_chatstream(self, event: str):
        await asyncio.to_thread(send_to_mira, self.with_liveshow_state(event), interrupt=False)

    @staticmethod
    def recording_active() -> bool:
        """Check the local recorder, independently of the configured live mode."""
        try:
            from gdo.video.module_video import module_video
            video = module_video.instance()
            recorder = getattr(video, 'recorder', None) if video and video.is_enabled() else None
            return recorder is not None and recorder.active()
        except (AttributeError, OSError, RuntimeError):
            return False

    def with_liveshow_state(self, event: str) -> str:
        """Add show context and, when active, the local recording hint."""
        try:
            state = self.cfg_mira_livemode()
        except Exception:
            state = 'unknown'
        try:
            user = self.get_config_value('mira_show_host')
            host = user.get_name() if user else 'unknown'
            if not isinstance(host, str) or not re.fullmatch(r'[\w .{}@-]{1,64}', host):
                host = 'unknown'
        except Exception:
            host = 'unknown'
        lines = event.splitlines(keepends=True)
        for i, line in enumerate(lines):
            if match := re.match(r'^\$(chat[a-z]*|heartbeat)(?=\s|$)', line):
                newline = '\n' if line.endswith('\n') else ''
                text = line.rstrip('\n')
                event_type = match[1]
                context = f' --live={state} --show-host={shlex.quote(host)}'
                if self.recording_active():
                    context += ' --recording=1'
                if text.startswith('$chatgoal '):
                    lines[i] = f'$chatgoal{context} {text[len("$chatgoal "):]}{newline}'
                else:
                    if event_type in ('chat', 'heartbeat') and not re.search(r'(?:^|\s)--mic-lang=', text):
                        text += f' --mic-lang={self.microphone_language()}'
                    if event_type in ('chat', 'chatstream', 'heartbeat') and not re.search(r'(?:^|\s)--ticker-baselang=', text):
                        try:
                            base = self.get_config_val('mira_ticker_baselang')
                        except Exception:
                            base = None
                        if not isinstance(base, str) or not re.fullmatch(r'[a-z]{2,3}', base):
                            base = 'en'
                        text += f' --ticker-baselang={base}'
                    lines[i] = f'{text}{context}{newline}'
                break
        return ''.join(lines)

    async def on_cc(self):
        pass  # Conversations shall survive a cache clear and Dog restart.

    # async def mira_is_alive(self):
    #     mira = await self.get_mira()
    #     await mira.send('huhu_mira')

    async def shadowlamb_timer(self):
        from gdo.mira.method.shadowlamb import shadowlamb
        await shadowlamb.poll_servers()

    async def goalbeat_timer(self):
        if self.get_config_value('goalbeat_enabled'):
            message = self.get_config_val('goalbeat_message')
            if not isinstance(message, str) or not message or any(c in message for c in '\r\n\0'):
                raise ValueError('Goalbeat message must be a non-empty single line')
            event = f'Verfolge das vorige Ziel weiter, wenn passend, passe das Goal selbstständig an oder frage Gizmore nach einem neuen Goal; Vorschläge sind willkommen. Bitte eventuell Mitwirkende um Klärung offener Fragen. Falls du zu tun hast, ignoriere diese Nachricht.\n\n$chatgoal {message}'
            send_to_mira(self.with_liveshow_state(event), interrupt=False)

    def health_changes(self, states: dict[str, bool]) -> list[tuple[str, bool]]:
        """Remember connector states and return only real transitions."""
        previous = type(self).HEALTH_STATES
        changes = [(name, connected) for name, connected in states.items()
                   if name in previous and previous[name] != connected]
        type(self).HEALTH_STATES = states
        return changes

    async def health_timer(self):
        """Report enabled connector transitions locally, never into public chat."""
        from gdo.core.method.launch import launch
        states = {
            server.get_name(): server.get_connector().is_connected()
            for server in launch.SERVERS
        }
        for name, connected in self.health_changes(states):
            state = 'up' if connected else 'down'
            Logger.warning(f'Mira health: {name} is {state}.')
            send_to_mira(f'$health {name} {state}')

    async def on_new_message(self, message: Message):
        self.reset_heartbeat(message._env_channel)
        await self.on_message(message, False)

    async def on_sent_message(self, message: Message):
        # Outgoing chat commands are normally attributed to Dog by the
        # connector. Only an explicit marker can reliably identify a Mira
        # reply without also hiding unrelated Dog or admin output.
        if getattr(message, '_mira_reply', False):
            return
        await self.on_message(message, True)

    async def on_user_joined_channel(self, user: GDO_User, channel):
        """Tell Mira about joins in channels that opted into idle attention.

        A join can be useful context for a conversational agent, but it is not
        public-chat input by itself.  Reuse the heartbeat opt-in so inactive
        channels neither wake Mira nor disclose their member changes.
        """
        try:
            if not self.heartbeat_enabled(channel):
                return
            channel_id = channel.get_id()
            header, _, line = self.chatjoin_event(channel, user).partition('\n')
            if channel_id not in self._chatjoin_batches:
                timer = asyncio.get_running_loop().call_later(
                    CHATJOIN_BATCH_DELAY, self.flush_chatjoins, channel_id,
                )
                self._chatjoin_batches[channel_id] = (channel, header, [], timer)
            _, _, entries, timer = self._chatjoin_batches[channel_id]
            entries.append(line)
            if len(entries) >= CHATJOIN_BATCH_MAX:
                timer.cancel()
                self.flush_chatjoins(channel_id)
        except Exception as error:
            Logger.exception(error)

    async def on_livestream_join(self, user_id: int | None):
        if not Application.IS_DOG or self.cfg_mira_livemode() not in ('show', 'stream'):
            return
        try:
            event = '$chatjoin --event=livestream'
            user = GDO_User.table().get_by_aid(str(user_id)) if user_id and user_id > 0 else None
            if user and user.is_user() and not user.is_system():
                hint = self.chat_display_hint('user-name', user.get_displayname() or user.get_name())
                if hint:
                    event += f'{hint} --reply-to={user.get_id()}'
            event += f' --mic-lang={self.microphone_language()}'
            await asyncio.to_thread(send_to_mira, self.with_liveshow_state(event), interrupt=False)
        except (OSError, ValueError, CalledProcessError):
            Logger.warning('Mira could not deliver a livestream join event.')

    def flush_chatjoins(self, channel_id):
        pending = self._chatjoin_batches.pop(channel_id, None)
        if pending is None:
            return
        channel, header, entries, timer = pending
        timer.cancel()
        try:
            if self.heartbeat_enabled(channel):
                payload = '\n'.join((header, *entries))
                send_to_mira(self.with_liveshow_state(payload), interrupt=False)
        except CalledProcessError as error:
            detail = (error.stderr or '').strip()[:240]
            Logger.debug(f'Mira join notification: tmux exited {error.returncode}'
                         + (f' ({detail!r})' if detail else ''))
        except Exception as error:
            Logger.exception(error)

    def is_channel_enabled(self, channel) -> bool:
        from gdo.mira.method.enabled import enabled
        setting = enabled().env_channel(channel)._get_config_channel('disabled', channel)
        return not setting.get_value()

    def is_live_channel(self, channel) -> bool:
        if channel is None:
            return False
        from gdo.mira.method.enabled import enabled
        return bool(enabled().env_channel(channel).get_config_channel_value('live_channel'))

    @staticmethod
    def heartbeat_method(channel):
        from gdo.mira.method.heartbeat import heartbeat
        return heartbeat().env_channel(channel)

    def heartbeat_enabled(self, channel) -> bool:
        if channel is None:
            return False
        return (self.is_channel_enabled(channel) and
                not self.heartbeat_method(channel).get_config_channel_value('disabled'))

    def reset_heartbeat(self, channel, now: float | None = None):
        """Record channel activity and allow one later idle notification."""
        if not self.heartbeat_enabled(channel):
            return
        now = Application.TIME if now is None else now
        channel_id = channel.get_id()
        type(self).HEARTBEAT_ACTIVITY[channel_id] = (channel, now)
        type(self).HEARTBEAT_SENT.discard(channel_id)

    def heartbeat_due(self, channel, last_activity: float, now: float | None = None) -> bool:
        """A channel receives at most one heartbeat until new activity arrives."""
        now = Application.TIME if now is None else now
        delay = self.heartbeat_method(channel).get_config_channel_value('delay')
        return now - last_activity >= delay

    @staticmethod
    def channel_context_path(channel) -> str:
        path = Application.temp_path(f'dog_mira/{channel.get_server().get_name()}/channel/')
        return path + f'{quote(channel.get_name(), safe="")}.ibdes'

    def heartbeat_payload(self, channel) -> str:
        """Include the same recent IBDES history used for ordinary chat turns."""
        path = self.channel_context_path(channel)
        if not Files.exists(path):
            return ''
        return self.read_context(path)

    @classmethod
    def heartbeat_event(cls, channel, payload: str) -> str:
        """Wrap an idle notification with the channel's reply-language hint."""
        return f'$heartbeat #{channel.get_id()} --lang={cls.chat_language(channel)}\n{payload}'

    async def heartbeat_timer(self):
        for channel_id, (channel, last_activity) in list(type(self).HEARTBEAT_ACTIVITY.items()):
            if not self.heartbeat_enabled(channel):
                type(self).HEARTBEAT_ACTIVITY.pop(channel_id, None)
                type(self).HEARTBEAT_SENT.discard(channel_id)
                continue
            if channel_id not in type(self).HEARTBEAT_SENT and self.heartbeat_due(channel, last_activity):
                # This is a private local prompt for Mira, not an unsolicited
                # channel message. Mira decides whether the silence merits a reply.
                try:
                    path = self.channel_context_path(channel)
                    payload = self.heartbeat_payload(channel)
                    if not payload:
                        continue
                    send_to_mira(self.with_liveshow_state(self.heartbeat_event(channel, payload)))
                    # A heartbeat is a real context hand-off, just like an
                    # addressed $chat prompt. Consume its snapshot so the
                    # next idle wake-up only contains new conversation.
                    Files.remove(path)
                except Exception as error:
                    Logger.exception(error)
                else:
                    type(self).HEARTBEAT_SENT.add(channel_id)

    @staticmethod
    def is_user_enabled(user: GDO_User) -> bool:
        """Whether this user permits their messages to reach Mira's context."""
        return bool(user.get_setting_value('mira_enabled'))

    @staticmethod
    def is_user_ignored(user: GDO_User) -> bool:
        """Check the routed account and its linked account for an active ignore."""
        effective = user.get_effective_user()
        now = datetime.now(timezone.utc)
        for account in (user,) if effective is user else (user, effective):
            value = account.get_setting_val('is_ignored_until')
            if not isinstance(value, str) or not value:
                continue
            try:
                until = datetime.fromisoformat(value)
            except ValueError:
                continue
            if until.tzinfo is None:
                until = until.replace(tzinfo=timezone.utc)
            if until > now:
                return True
        return False

    def recent_context(self, payload: str) -> str:
        cut = Application.TIME - self.cfg_context_max_age()
        lines = []
        for line in payload.splitlines(keepends=True):
            try:
                timestamp = Time.parse_time_db(line[:26])
            except (TypeError, ValueError):
                continue
            if timestamp >= cut:
                lines.append(line)
        return ''.join(lines)

    def read_context(self, path: str) -> str:
        """Read a complete small chat file or the newest complete lines of a large one."""
        if Files.size(path) <= CHAT_CONTEXT_MAX_BYTES:
            return self.recent_context(Files.get_contents(path))

        with open(path, 'rb') as file:
            file.seek(-CHAT_CONTEXT_MAX_BYTES, 2)
            payload = file.read().decode('utf-8', errors='replace')
        # The first bytes may be a partial IBDES line; never show a broken line.
        return self.recent_context(payload.partition('\n')[2])

    @staticmethod
    def compact_chat_newlines(payload: str) -> str:
        """Keep one chat payload in exactly one IBDES record.

        IBDES is line-oriented.  Attachments with a Telegram caption used a
        single newline between the caption and their local file notice, which
        made the notice look like a separate, malformed record downstream.
        """
        return re.sub(r'\s*(?:\r\n|\r|\n)\s*', ' ', payload).strip()

    @staticmethod
    def is_toggle_command(payload: str, trigger: str) -> bool:
        """The channel toggle changes forwarding, but is never conversation."""
        return bool(re.match(rf'^{re.escape(trigger)}mira(?:\s|$)', payload, re.IGNORECASE))

    @staticmethod
    def ibdes_payload(message: Message, out_instead_of_in: bool) -> str:
        """Return the visible text for one IBDES record.

        Outbound connector messages already carry their rendered text in
        ``_result``.  A command such as ``say.in`` has an empty method result
        and therefore an empty page top bar; reading only the latter produced
        useless blank Dog records in IBDES.
        """
        if not out_instead_of_in:
            return message._message
        return message._result or Application.get_page()._top_bar.render(Mode.render_cli)

    @staticmethod
    def ibdes_channel(channel) -> str:
        """Render the canonical reply target for an IBDES record.

        A persisted channel ID is stable and can be passed directly to
        ``say.in``. Display names and connector-specific channel names are
        deliberately omitted here: they require a lookup and may be
        ambiguous across connectors.
        """
        return f'#{channel.get_id()}' if channel else '#-'

    @staticmethod
    def ibdes_author(message: Message, out_instead_of_in: bool):
        """Return the identity which IBDES must expose for this record.

        Incoming messages execute as a linked account's effective user, but a
        Mira reply must return through the connector that actually sent the
        message.  ``_env_reply_to`` preserves that connector identity.
        """
        if not out_instead_of_in:
            return getattr(message, '_env_reply_to', None) or message._env_user
        return message._env_user or getattr(message, '_env_target_user', None)

    @staticmethod
    def chat_language(channel) -> str:
        """Return a safe ISO-639-1 hint for a routed ``$chat`` event."""
        language = channel.get_lang_iso() if channel else 'en'
        language = str(language).lower()
        return language if re.fullmatch(r'[a-z]{2}', language) else 'en'

    @staticmethod
    def chat_trigger(channel) -> str:
        """Return the channel command trigger carried by routed chat events."""
        trigger = channel.get_trigger() if channel else '$'
        trigger = str(trigger)
        return trigger if len(trigger) == 1 else '$'

    @staticmethod
    def microphone_language() -> str:
        """Read the audio setting without treating it as proof of active capture."""
        try:
            from gdo.audio.module_audio import module_audio
            language = module_audio.instance().get_config_val('audio_microphone_language')
            if isinstance(language, str) and re.fullmatch(r'[a-z]{2,3}', language):
                return language
        except Exception:
            pass
        return 'unknown'

    @staticmethod
    def is_quick_chat(server, author: GDO_User) -> bool:
        if server is None:
            return False
        quick_connector = getattr(server.get_connector(), 'gdo_is_quick_connector', None)
        if quick_connector is None or not quick_connector():
            return False
        owner = author.get_effective_user()
        return not author.is_system() and not owner.is_system() and owner.has_permission('owner')

    @staticmethod
    def chat_display_hint(flag: str, name: str | None) -> str:
        if not isinstance(name, str):
            return ''
        name = ' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', name).split())
        return f' --{flag}={shlex.quote(name)}' if name else ''

    @classmethod
    def chat_event(cls, channel, payload: str, author=None, *, game_host: bool = False,
                   game: str | None = None, quick: bool = False, private_display_name: str | None = None,
                   private_trigger: str | None = None, reply_request: str | None = None) -> str:
        """Wrap routed context with an explicit, complete chat envelope."""
        language = cls.chat_language(channel)
        mic_language = cls.microphone_language()
        try:
            mira = cls.instance()
            if (channel is not None and mira.cfg_mira_livemode() in ('show', 'recording')
                    and mira.is_live_channel(channel) and mic_language != 'unknown'):
                language = mic_language
        except Exception:
            pass  # Keep the channel language if the setting is unavailable.
        route = ''
        target = channel if channel is not None else author
        if target is not None:
            try:
                target_id = str(target.get_id())
                if re.fullmatch(r'[1-9][0-9]*', target_id):
                    route = f' --reply-{("in" if channel is not None else "to")}={target_id}'
            except (AttributeError, TypeError, ValueError):
                pass
        display_hint = ''
        if route:
            if channel is not None:
                display_hint = cls.chat_display_hint('chan-name', channel.render_name())
            else:
                display_hint = cls.chat_display_hint('user-name', private_display_name or author.get_displayname())
                if reply_request and re.fullmatch(r'[0-9a-f]{32}', reply_request):
                    route += f' --reply-request={reply_request}'
        game_host_hint = ' --gamehost=1' if game_host else ''
        if game_host and isinstance(game, str):
            game = ' '.join(game.split())
            if game and len(game) <= 120 and not re.search(r'[\x00-\x1f\x7f-\x9f]', game):
                game_host_hint += f' --the-game={shlex.quote(game)}'
        trigger = cls.chat_trigger(channel)
        if channel is None and private_trigger and len(private_trigger) == 1 and private_trigger.isprintable():
            trigger = private_trigger
        if trigger.isspace() or trigger in "'\"\\":
            trigger = shlex.quote(trigger)
        quick_hint = ' --quick=1' if quick else ''
        return (f'$chat{route}{display_hint}{quick_hint} --lang={language} --trigger={trigger} '
                f'--mic-lang={mic_language}{game_host_hint}\n' +
                payload.rstrip('\r\n') + '\n$chat_done')

    @classmethod
    def chatjoin_event(cls, channel, user: GDO_User) -> str:
        """Describe one channel join without replaying the chat transcript."""
        display_hint = cls.chat_display_hint('chan-name', channel.render_name())
        return (f'$chatjoin #{channel.get_id()}{display_hint} --lang={cls.chat_language(channel)} --trigger={cls.chat_trigger(channel)}\n'
                f'{Time.get_date()} #{channel.get_id()} '
                f'{user.get_name()}{{{user.get_server().get_name()}}} joined')

    @staticmethod
    def is_shadowlamb_reply(channel, author, server) -> bool:
        """Private Lamb3 replies belong exclusively to the Shadowlamb bridge."""
        if channel is not None:
            return False
        from gdo.mira.method.shadowlamb import shadowlamb
        method = shadowlamb().env_server(server)
        return (not method.get_config_server_value('disabled') and
                author.get_name().casefold() == method.cfg_nickname().casefold())

    @staticmethod
    def is_private_agent_notice(message: Message, channel, author,
                                out_instead_of_in: bool) -> bool:
        """NOTICE is an explicit, immediate private wake-up for an agent.

        IRC does not echo our own NOTICEs, but rejecting a Dog identity here
        also protects against connector bridges which do.  Channel NOTICEs
        retain their normal address/heartbeat behaviour.
        """
        return bool(
            not out_instead_of_in and
            channel is None and
            getattr(message, '_mira_notice', False) and
            getattr(getattr(message, '_env_server', None), 'connection_completed', False) and
            author is not None and
            not author.is_dog()
        )

    @classmethod
    def is_mirrored_inbound(cls, channel, account, source, payload: str,
                            now: float | None = None) -> bool:
        """Reject one near-simultaneous cross-connector mirror.

        Browser/live-chat delivery must not turn an IRC line from a linked
        account into a second ``{Web}`` line in Mira's context.  Repeats on
        the *same* connector are intentionally retained.
        """
        now = Application.TIME if now is None else now
        context = cls.INBOUND_CONTEXT
        context = {
            key: value for key, value in context.items()
            if now - value[1] <= INBOUND_MIRROR_WINDOW
        }
        cls.INBOUND_CONTEXT = context
        key = (str(channel.get_id()) if channel else '-', str(account.get_id()), payload.strip())
        source_id = str(source.get_id())
        previous = context.get(key)
        context[key] = (source_id, now)
        return bool(previous and previous[0] != source_id and now - previous[1] <= INBOUND_MIRROR_WINDOW)

    @staticmethod
    def websocket_commentary_requested(message: Message) -> bool:
        """Opt in to commentary without changing or executing the incoming command."""
        server = getattr(message, '_env_server', None)
        if not server or server.gdo_val('serv_connector') != 'websocket':
            return False
        text = getattr(message, '_message', '') or ''
        trigger = message.get_trigger()
        if not trigger or not text.startswith(trigger) or not text[len(trigger):].strip():
            return False
        try:
            from gdo.websocket.module_websocket import module_websocket
            return module_websocket.instance().cfg_mira_comment_commands()
        except (ImportError, AttributeError, RuntimeError):
            return False

    async def on_message(self, message: Message, out_instead_of_in: bool=False):
        # LinkUUp HTTP input reaches the Dog through its explicit IPC queue. Its
        # room channels are Mira conversations by design, so do not require users
        # to type a second "mira" address or enable every virtual room manually.
        is_lup = bool(message._env_server and message._env_server.gdo_val('serv_connector') == 'lup')
        if not out_instead_of_in:
            if not websocket_ai_allowed(message._env_server, message):
                return
            # Events normally arrive before command parsing, while delayed
            # listeners can see the already parsed method.  Cover both so
            # `$mira 1` cannot enable its own forwarding into Mira's context.
            if self.is_toggle_command(message._message, message.get_trigger()):
                return
            if re.match(rf'^{re.escape(message.get_trigger())}\s*mira\.(?:ask_mira|song)(?:\s|$)',
                        message._message, re.IGNORECASE):
                return
            if getattr(message, '_method', None) and message._method.get_sqn() == 'mira.song':
                return
            if getattr(message, '_method', None) and message._method.gdo_trigger() == 'mira':
                return
        channel = message._env_channel if message._env_channel else None
        if channel and not is_lup and not self.is_channel_enabled(channel):
            return
        context_user = getattr(message, '_env_target_user', message._env_user) if out_instead_of_in else self.ibdes_author(message, False)
        author = self.ibdes_author(message, out_instead_of_in) or context_user
        if author is None:
            Logger.error('Ignoring Mira message without source or target user.')
            return
        if not out_instead_of_in and self.is_user_ignored(author):
            return
        immediate_notice = self.is_private_agent_notice(
            message, channel, author, out_instead_of_in)
        # Public channels remain open; private chats require the user's
        # explicit per-user permission (enabled by default for now).
        if channel is None and not out_instead_of_in and not self.is_user_enabled(author):
            return
        ibdes = Time.get_date()

        ibdes += ' ' + self.ibdes_channel(channel)

        ibdes += f" {author.get_name()}{{{author.get_server().get_name()}}}"
        payload = self.ibdes_payload(message, out_instead_of_in)
        payload = self.compact_chat_newlines(payload)
        if not payload.strip():
            return
        if not out_instead_of_in and self.is_mirrored_inbound(
                channel, author.get_effective_user(), message._env_server, payload):
            Logger.debug(f'Ignoring mirrored Mira input from {message._env_server.get_name()}.')
            return
        ibdes += f" {payload}\n"

        path = Application.temp_path(f'dog_mira/{message._env_server.get_name()}/')
        path += f"channel/{quote(channel.get_name(), safe='')}.ibdes" if channel else f"private/{quote(context_user.get_name(), safe='')}.ibdes"

        Files.create_dir(Strings.rsubstr_to(path, '/'), 0o0770)
        Files.append_content(path, ibdes)

        # Lamb3 private replies are consumed by shadowlamb.poll_servers().
        # Their game text regularly contains "mira", which must not make the
        # ordinary address/heartbeat path forward the same private log too.
        if self.is_shadowlamb_reply(channel, author, message._env_server):
            return

        comment_command = not out_instead_of_in and self.websocket_commentary_requested(message)
        loader = getattr(Application, 'LOADER', None)
        botgaming = loader.get_module('botgaming') if loader else None
        game = (botgaming.game_host_name(author)
                if not out_instead_of_in and botgaming and botgaming.is_enabled() else '')
        game_host = bool(game)
        ws_force = getattr(message, '_ws_all_to_mira', False)
        if not out_instead_of_in and (is_lup or immediate_notice or game_host or ws_force
                                      or self.is_addressed(payload) or comment_command):
            payload = self.read_context(path)
            if not payload:
                Files.remove(path)
                return
            try:
                event = self.chat_event(channel, payload, author, game_host=game_host,
                                        game=game, quick=self.is_quick_chat(message._env_server, author))
                if comment_command:
                    event = event.replace('$chat ', '$chat --comment-command=1 ', 1)
                send_to_mira(self.with_liveshow_state(event))
            except Exception as error:
                Logger.exception(error)
            else:
                Files.remove(path)
