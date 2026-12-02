"""Read now-playing metadata from public YouTube watch tabs on local Chromeus."""
import asyncio
import re
from urllib.parse import parse_qs, urlsplit

import aiohttp


ORIGIN = 'http://127.0.0.1:9222'
TARGET_ID = re.compile(r'[a-fA-F0-9]{32}')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')
HOSTS = ('www.youtube.com', 'youtube.com', 'm.youtube.com')
READ_TRACK = r'''(() => {
    if (location.protocol !== 'https:' || !['www.youtube.com','youtube.com','m.youtube.com'].includes(location.host)
        || location.pathname !== '/watch') return null;
    const player = document.querySelector('#movie_player');
    const video = player?.querySelector('video');
    if (!video || video.paused || video.ended || video.seeking || video.muted || !video.volume
        || video.readyState < 3 || video.currentTime <= 0) return null;
    const media = navigator.mediaSession?.metadata;
    return {
        id: new URLSearchParams(location.search).get('v'),
        clipUrl: player.getVideoUrl?.() || null,
        clipId: player.getVideoData?.()?.video_id || null,
        adMarker: player.classList.contains('ad-showing') || player.classList.contains('ad-interrupting'),
        artist: media?.artist || document.querySelector('ytd-watch-metadata #owner ytd-channel-name a')?.textContent,
        title: media?.title || document.querySelector('meta[property="og:title"]')?.content
    };
})()'''


def watch_id(link):
    try:
        url = urlsplit(link)
        if url.scheme != 'https' or url.netloc not in HOSTS or url.path != '/watch':
            return None
        ids = parse_qs(url.query, max_num_fields=64).get('v', [])
        return ids[0] if len(ids) == 1 and VIDEO_ID.fullmatch(ids[0]) else None
    except (AttributeError, TypeError, ValueError):
        return None


async def _read_tab(client, target, video_id):
    try:
        async with client.ws_connect(f'{ORIGIN}/devtools/page/{target}', max_msg_size=65536) as ws:
            await ws.send_json({'id': 1, 'method': 'Runtime.evaluate',
                                'params': {'expression': READ_TRACK, 'returnByValue': True}})
            reply = await ws.receive_json()
            data = reply.get('result', {}).get('result', {}).get('value')
            if reply.get('id') == 1 and isinstance(data, dict) and data.get('id') == video_id:
                return data
    except (aiohttp.ClientError, ValueError, AttributeError, TypeError):
        pass
    return None


def clip_url_id(url):
    if not isinstance(url, str):
        return None
    short = re.fullmatch(r'https://youtu\.be/([\w-]{11})(?:[?#].*)?', url, re.ASCII)
    return short[1] if short else watch_id(url)


class AdBreaks:
    def __init__(self):
        self.active = {}
        self.blocked_ids = set()

    def observe(self, target, page, data):
        """Return (ignore for now-playing, first verified ad ID to catalogue)."""
        clip = clip_url_id(data.get('clipUrl'))
        reported = data.get('clipId')
        mismatch = clip is not None and clip != page
        if mismatch or data.get('adMarker') or (reported and reported != page):
            first = self.active.get(target) != page
            self.active[target] = page
            self.blocked_ids.update(x for x in (page, clip, reported) if isinstance(x, str))
            return True, clip if first and mismatch and (not reported or reported == clip) else None
        if self.active.get(target) == page and clip != page and reported != page:
            self.blocked_ids.add(page)
            return True, None
        self.active.pop(target, None)
        return False, None


async def read_tracks(breaks, on_ad):
    """Do not launch a browser, follow redirects, or inspect other tabs."""
    async def reject_redirect(*_):
        raise ValueError('Chromeus endpoint must stay on loopback')

    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    try:
        async with asyncio.timeout(2), aiohttp.ClientSession(trace_configs=[trace]) as client:
            async with client.get(f'{ORIGIN}/json/list', allow_redirects=False) as response:
                if response.status != 200:
                    return []
                tabs = await response.json()
            if not isinstance(tabs, list):
                return []
            candidates = []
            for tab in tabs:
                if not isinstance(tab, dict) or tab.get('type') != 'page':
                    continue
                target = tab.get('id')
                video_id = watch_id(tab.get('url', ''))
                if isinstance(target, str) and TARGET_ID.fullmatch(target) and video_id:
                    candidates.append((target, video_id))
                    if len(candidates) == 8:
                        break
            samples = await asyncio.gather(*(_read_tab(client, *tab) for tab in candidates))
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return []
    open_targets = {target for target, _ in candidates}
    breaks.active = {t: v for t, v in breaks.active.items() if t in open_targets}
    tracks = []
    for (target, page), data in zip(candidates, samples):
        if not data:
            if breaks.active.get(target) == page:
                breaks.blocked_ids.add(page)
            continue
        ignore, ad = breaks.observe(target, page, data)
        if ad:
            await on_ad(ad)
        if not ignore:
            track = data.get('artist'), data.get('title'), f'https://www.youtube.com/watch?v={page}'
            if all(isinstance(field, str) or field is None for field in track):
                tracks.append(track)
    return list(dict.fromkeys(tracks))
