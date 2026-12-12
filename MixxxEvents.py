import asyncio
import json
import math
import shlex
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from gdo.audio.mixxx_socket import mixxx_visual_events


@dataclass(frozen=True)
class MixxxEvent:
    path: Path
    session: str
    seq: int
    lines: tuple[str, ...]


class MixxxEvents:
    def __init__(self):
        self.pending = deque(maxlen=64)
        self.seq = self.delivered = 0

    def add(self, path, session, event, *, deck=None, changed=None, data=None):
        self.seq += 1
        suffix = f' --seq={self.seq}'
        args = f' --deck={deck}' if deck else ''
        if changed:
            args += f' --changed={changed}'
        if data:
            args += ' --data=' + shlex.quote(json.dumps(data, separators=(',', ':'), allow_nan=False))
        lines = (f'$music --event={event} --app=mixxx{args}{suffix}',)
        if event in ('start', 'quit'):
            lines += (f'$app --event={event} --app=mixxx{suffix}',)
        self.pending.append(MixxxEvent(path, session, self.seq, lines))

    def batch(self):
        if not self.pending:
            return None
        first = self.pending[0]
        lines = []
        last = first
        for item in self.pending:
            if (item.path, item.session) != (first.path, first.session) or len(lines) + len(item.lines) > 16:
                break
            lines.extend(item.lines)
            last = item
        dropped = first.seq - self.delivered - 1
        extra = f' --dropped={dropped}' if dropped else ''
        header = f'$events --count={len(lines)} --sock={shlex.quote(str(first.path))} --session={first.session}{extra}'
        return last.seq, '\n'.join([header, *lines, '$events_done'])

    def acknowledge(self, seq):
        self.delivered = seq
        while self.pending and self.pending[0].seq <= seq:
            self.pending.popleft()

    async def listen(self, path):
        session = None
        baselines = {}
        try:
            async for state in mixxx_visual_events(path):
                event = state.get('event')
                if session is None:
                    if event != 'snapshot':
                        return
                    session = uuid4().hex
                    self.add(path, session, 'start')
                    self.mark_playing_decks(path, session, state)
                    self.mix_changes(state, baselines, seed=True)
                elif event == 'play_changed':
                    self.play_change(path, session, state)
                elif event == 'mix_changed':
                    for deck, data in self.mix_changes(state, baselines):
                        self.add(path, session, 'change', deck=deck, changed='mix', data=data)
                elif event in ('track_loaded', 'deck_empty', 'position_changed', 'rate_changed',
                               'sync_changed', 'decks_changed'):
                    deck = deck_number(state.get('deck'))
                    fields = {
                        'track_loaded': ('track', ('loaded', 'artist', 'title', 'track_bpm', 'position_us')),
                        'deck_empty': ('track', ('loaded',)),
                        'position_changed': ('position', ('position_us',)),
                        'rate_changed': ('rate', ('rate', 'bpm', 'position_us')),
                        'sync_changed': ('sync', ('sync',)),
                        'decks_changed': ('decks', ()),
                    }
                    changed, keys = fields[event]
                    data = safe_fields(find_deck(state, deck), keys)
                    if changed == 'decks':
                        data = {'decks': [d for entry in state['decks'] if isinstance(entry, dict)
                                          if (d := deck_number(entry.get('deck'))) is not None]}
                    if data and (deck or changed == 'decks'):
                        self.add(path, session, 'change', deck=deck, changed=changed, data=data)
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError):
            pass
        else:
            if session:
                self.add(path, session, 'quit')

    def play_change(self, path, session, state):
        deck = deck_number(state.get('deck'))
        data = safe_fields(find_deck(state, deck), ('playing', 'artist', 'title', 'position_us', 'bpm'))
        if deck and type(data.get('playing')) is bool:
            self.add(path, session, 'play', deck=deck, data=data)

    def mark_playing_decks(self, path, session, state):
        for deck in state['decks']:
            if isinstance(deck, dict) and deck.get('playing') is True:
                self.play_change(path, session, {**state, 'deck': deck.get('deck')})

    @staticmethod
    def mix_changes(state, baselines, *, seed=False):
        snapshots = [(None, {'crossfader': state.get('crossfader')})]
        for entry in state['decks']:
            if not isinstance(entry, dict) or not (deck := deck_number(entry.get('deck'))):
                continue
            # Only volume/orientation are emitted as live mix controls by
            # watch_visuals. Do not treat sampled EQ levels as fresh edits.
            levels = entry.get('levels')
            snapshots.append((deck, {'volume': levels.get('volume') if isinstance(levels, dict) else None,
                                     'orientation': entry.get('orientation')}))
        changes = []
        for deck, values in snapshots:
            data = {}
            for name, value in values.items():
                if not number(value):
                    continue
                # Crossfader spans -1 to 1; channel volume spans 0 to 1.
                value = round(value, 3)
                key = (deck, name)
                previous = baselines.get(key)
                threshold = {'crossfader': .2, 'volume': .1, 'orientation': 1}[name]
                if previous is None or seed:
                    baselines[key] = value
                elif round(abs(value - previous), 3) >= threshold:
                    baselines[key] = value
                    data[name] = value
            if data:
                changes.append((deck, data))
        return changes


def deck_number(value):
    return value if type(value) is int and 1 <= value <= 4 else None


def find_deck(state, deck):
    if not deck:
        return {}
    return next((entry for entry in state['decks']
                 if isinstance(entry, dict) and deck_number(entry.get('deck')) == deck), {})


def number(value):
    return type(value) in (int, float) and -1e15 <= value <= 1e15 and math.isfinite(value)


def safe_fields(entry, keys):
    return {key: value[:160] if isinstance(value, str) else value
            for key in keys if (value := entry.get(key)) is not None
            and (isinstance(value, (str, bool)) or number(value))}
