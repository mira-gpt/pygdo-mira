"""Read MPRIS metadata from the configured local desktop session, never control it."""
import asyncio
import json
import pwd
import re
from ipaddress import ip_address
from urllib.parse import urlsplit

PREFIX = 'org.mpris.MediaPlayer2.'
PATH = '/org/mpris/MediaPlayer2'
PLAYER = 'org.mpris.MediaPlayer2.Player'
UNKNOWN_ARTIST = 'The real Various Artists'


def clean(value, limit=180):
    if not isinstance(value, str):
        return ''
    # Some ICY streams expose UTF-8 bytes decoded as Latin-1 over MPRIS.
    if any(marker in value for marker in ('Ã', 'Â', 'â€')):
        try:
            value = value.encode('latin-1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in value).split())[:limit]


def song_from_metadata(metadata):
    def value(key):
        item = metadata.get(key, {})
        return item.get('data') if isinstance(item, dict) else None

    title = clean(value('xesam:title'))
    artists = value('xesam:artist')
    artist = clean(', '.join(a for a in artists if isinstance(a, str))) if isinstance(artists, list) else clean(artists)
    icy = clean(value('icy-title'))
    if not title and icy:
        parts = icy.split(' - ', 1)
        if len(parts) == 2:
            artist, title = clean(parts[0]), clean(parts[1])
        else:
            title = icy
    if not title:
        return None
    if not artist or artist.casefold() in ('unknown', 'unknown artist'):
        artist = UNKNOWN_ARTIST
    return artist, title


def song_url(metadata):
    """Extract a chat-safe web link without fetching it."""
    field = metadata.get('xesam:url')
    url = field.get('data') if isinstance(field, dict) else None
    if not isinstance(url, str) or len(url) > 240 or not url.isascii() or re.search(r'[\x00-\x20\x7f\\]', url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if parts.scheme not in ('http', 'https') or not host or parts.username is not None or parts.fragment:
            return None
        host = host.rstrip('.')
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            if not re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*', host) or host.endswith(('.local', '.localhost', '.internal', '.lan', '.test')):
                return None
        if parts.query:
            # Do not publish arbitrary query strings (which may contain credentials).
            video = re.fullmatch(r'v=([\w-]{11})(?:&.*)?', parts.query, re.ASCII)
            if host in ('youtube.com', 'www.youtube.com', 'm.youtube.com') and parts.path == '/watch' and video:
                return f'https://www.youtube.com/watch?v={video[1]}'
            if host == 'youtu.be' and re.fullmatch(r'/[\w-]{11}', parts.path, re.ASCII):
                return f'https://youtu.be{parts.path}'
            return None
        return url
    except ValueError:
        return None


async def busctl(session_user, *args):
    from gdo.audio.session import audio_session_command
    command = ['busctl', '--user', '--json=short', *args]
    if session_user:
        account = pwd.getpwnam(session_user)
        command = ['env', f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{account.pw_uid}/bus', *command]
    command = audio_session_command(command, session_user)
    process = await asyncio.create_subprocess_exec(*command, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 3)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise
    if process.returncode or len(output) > 1048576:
        raise RuntimeError('Cannot query the desktop media session')
    return output.decode('utf-8')


async def read_playing_all(session_user=None, preferred=None):
    entries = json.loads(await busctl(session_user, 'list'))
    names = sorted({entry['name'] for entry in entries if isinstance(entry, dict)
                    and isinstance(entry.get('name'), str) and entry['name'].startswith(PREFIX)
                    and re.fullmatch(r'[A-Za-z0-9_.-]+', entry['name'])})[:16]
    if preferred in names:
        names.remove(preferred)
        names.insert(0, preferred)
    songs = []
    for name in names:
        try:
            output = await busctl(session_user, 'get-property', name, PATH, PLAYER, 'PlaybackStatus', 'Metadata')
            rows = [json.loads(line) for line in output.splitlines() if line.strip()]
            if len(rows) != 2 or rows[0].get('data') != 'Playing':
                continue
            metadata = rows[1].get('data', {})
            song = song_from_metadata(metadata)
            if song:
                songs.append((name, *song, song_url(metadata)))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, asyncio.TimeoutError):
            continue
    return songs


async def read_playing(session_user=None, preferred=None):
    songs = await read_playing_all(session_user, preferred)
    return songs[0] if songs else None


def desktop_user():
    try:
        from gdo.audio.module_audio import module_audio
        module = module_audio.instance()
        return module.get_config_val('audio_output_session_user') or None if module else None
    except (ImportError, AttributeError):
        return None


class CurrentSongMonitor:
    def __init__(self):
        self.current = None
        self.player_tracks = {}
        self.busy = False

    async def poll(self):
        if self.busy:
            return
        self.busy = True
        try:
            preferred = self.current[0] if self.current else None
            songs = await read_playing_all(desktop_user(), preferred)
            self.current = songs[0] if songs else None
            active = {song[0] for song in songs}
            self.player_tracks = {name: track for name, track in self.player_tracks.items() if name in active}
            for name, artist, title, url in songs:
                track = (artist, title, url)
                if self.player_tracks.get(name) != track:
                    from gdo.video.MicTicker import MicTicker
                    MicTicker.enqueue(f'Now playing: {artist} - {title}'[:300], song=track)
                    self.player_tracks[name] = track
                    from gdo.base.Application import Application
                    events = getattr(Application, 'EVENTS', None)
                    if events:
                        await events.publish('mira_current_song_changed', artist, title)
        finally:
            self.busy = False
