"""Read local Mixxx and TB303 events without touching the Codex REPL."""
import asyncio
import json
import os
from pathlib import Path

from gdo.audio.tb_pattern import read_music_events
from gdo.mira.MixxxEvents import MixxxEvents


async def watch_303():
    current = None
    revision = 0
    while True:
        try:
            path, session, latest, events = await asyncio.to_thread(read_music_events, 1)
        except (FileNotFoundError, ConnectionRefusedError):
            if current is not None:
                emit_303(current, revision + 1, 'lifecycle', 'quit')
                current = None
        except (OSError, ValueError):
            pass
        else:
            key = path, session
            if key != current:
                if current is not None:
                    emit_303(current, revision + 1, 'lifecycle', 'quit')
                current, revision = key, latest
                print(f'TB303 attached: {path} (session {session}, seq {revision})', flush=True)
            first = latest - len(events) + 1
            if first > revision + 1:
                print(f'TB303: {first - revision - 1} events dropped', flush=True)
            for seq, (field, value) in enumerate(events, first):
                if seq > revision:
                    emit_303(key, seq, field, value)
            revision = latest
        await asyncio.sleep(.4)


def emit_303(source, seq, field, value):
    path, session = source
    print(json.dumps({'app': 'tb303', 'socket': str(path), 'session': session,
                      'seq': seq, 'field': field, 'value': value}), flush=True)


async def watch_mixxx(path, events):
    while True:
        await events.listen(path)
        await asyncio.sleep(.5)


async def print_mixxx(events):
    while True:
        while (batch := events.batch()) is not None:
            seq, message = batch
            print(message, flush=True)
            events.acknowledge(seq)
        await asyncio.sleep(.2)


async def main():
    path = Path(os.environ['MIXXX_LOCAL_SOCKET'])
    events = MixxxEvents()
    print(f'Music watcher ready: Mixxx {path}; TB303 1 in {os.environ["JC303_PATTERN_DIR"]}', flush=True)
    await asyncio.gather(watch_303(), watch_mixxx(path, events), print_mixxx(events))


if __name__ == '__main__':
    asyncio.run(main())
