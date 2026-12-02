"""Read now-playing metadata from the desktop session and optional Chromeus."""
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


def is_chromium(player):
    return any(player == name or player.startswith(name + '.') for name in
               (PREFIX + 'chromium', PREFIX + 'chrome', PREFIX + 'google-chrome'))


async def read_chromeus_playing(breaks):
    from gdo.base.Application import Application
    loader = getattr(Application, 'LOADER', None)
    module = loader.get_module('mira_chromeus') if loader else None
    if module is None or str(module.get_config_val('chromeus_port') or '9222') != '9222':
        return []
    from gdo.mira.ChromeusSong import read_tracks
    songs = []
    async def on_ad(video_id):
        await Application.EVENTS.publish('youtube_ad_observed', video_id)

    for artist, title, url in await read_tracks(breaks, on_ad):
        title = clean(title)
        if title:
            songs.append(('chromeus:' + url.rsplit('=', 1)[1], clean(artist) or UNKNOWN_ARTIST, title, url))
    return songs


def merge_chromeus_links(songs, browser_songs):
    """Keep native metadata and attach only an unambiguous matching watch URL."""
    def key(artist, title):
        return (artist.casefold().removesuffix(' - topic'), title.casefold())

    links = {}
    for _, artist, title, url in browser_songs:
        if url:
            links.setdefault(key(artist, title), set()).add(url)
    merged = []
    for name, artist, title, url in songs:
        if not url and is_chromium(name):
            candidates = links.get(key(artist, title), ())
            if len(candidates) == 1:
                url = next(iter(candidates))
        merged.append((name, artist, title, url))
    return merged


class CurrentSongMonitor:
    def __init__(self):
        from gdo.mira.ChromeusSong import AdBreaks
        self.ad_breaks = AdBreaks()
        self.firefox_ads = set()
        self.current = None
        self.player_tracks = {}
        self.busy = False

    async def poll(self):
        if self.busy:
            return
        self.busy = True
        try:
            preferred = self.current[0] if self.current else None
            session_user = desktop_user()
            songs = await read_playing_all(session_user, preferred)
            chromium = [song for song in songs if is_chromium(song[0])]
            from gdo.mira.ChromeusSong import clip_url_id
            self.ad_breaks.blocked_ids.clear()
            if not chromium or any(not song[3] or clip_url_id(song[3]) for song in chromium):
                browser = await read_chromeus_playing(self.ad_breaks)
                if not chromium:
                    songs = songs + browser
                else:
                    songs = merge_chromeus_links(songs, browser)
                    blocked = self.ad_breaks.blocked_ids
                    songs = [s for s in songs if not (is_chromium(s[0]) and blocked
                             and (not s[3] or clip_url_id(s[3]) in blocked))]
            self.current = songs[0] if songs else None
            active = {song[0] for song in songs}
            self.player_tracks = {name: track for name, track in self.player_tracks.items() if name in active}
            for name, artist, title, url in songs:
                track = (artist, title, url)
                if self.player_tracks.get(name) != track:
                    from gdo.video.MicTicker import MicTicker
                    label = f'Now playing: {artist} - {title}'
                    if is_chromium(name) or name.startswith('chromeus:'):
                        label = f'★ {label[:296]} ☆'
                    MicTicker.enqueue(label[:300], song=track)
                    self.player_tracks[name] = track
                    from gdo.base.Application import Application
                    events = getattr(Application, 'EVENTS', None)
                    if events:
                        await events.publish('mira_current_song_changed', artist, title)
            if session_user:
                from gdo.base.Application import Application
                from gdo.mira.FirefoxAds import recent_ads
                observed = await recent_ads(session_user)
                self.firefox_ads.intersection_update(observed)
                for clip in observed:
                    if clip not in self.firefox_ads:
                        await Application.EVENTS.publish('youtube_ad_observed', clip)
                        self.firefox_ads.add(clip)
        finally:
            self.busy = False
