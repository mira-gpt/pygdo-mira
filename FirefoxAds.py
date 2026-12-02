"""Read recent ad IDs from the local Firefox add-on, without browser control."""
import asyncio
import json
import pwd
import re
import time

from gdo.audio.session import audio_session_command


async def recent_ads(user):
    if not user:
        return []
    try:
        uid = pwd.getpwnam(user).pw_uid
        path = f'/run/user/{uid}/dog-youtube-ads.json'
        process = await asyncio.create_subprocess_exec(
            *audio_session_command(['/usr/bin/head', '-c', '4097', path], user),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            data, _ = await asyncio.wait_for(process.communicate(), 1)
        except (TimeoutError, asyncio.CancelledError):
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
            raise
        if process.returncode or len(data) > 4096:
            return []
        return parse_recent(data, int(time.time()))
    except (OSError, KeyError, ValueError, TimeoutError):
        return []


def parse_recent(data, now):
    values = json.loads(data)
    if not isinstance(values, dict) or len(values) > 32:
        return []
    return [clip for clip, stamp in values.items()
            if re.fullmatch(r'[A-Za-z0-9_-]{11}', clip) and type(stamp) is int and 0 <= now - stamp <= 60]
