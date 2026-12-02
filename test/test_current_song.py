import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from gdo.mira.CurrentSong import CurrentSongMonitor, UNKNOWN_ARTIST, read_playing, song_from_metadata, song_url


def field(data):
    return {'data': data}


class SongMetadataTest(unittest.TestCase):
    def test_only_first_clip_url_per_ad_break(self):
        from gdo.mira.ChromeusSong import AdBreaks
        breaks = AdBreaks()
        page = 'abcdefghijk'
        def observe(clip):
            return breaks.observe('tab', page, {'clipUrl': 'https://youtu.be/' + clip})
        self.assertEqual((True, '12345678901'), observe('12345678901'))
        self.assertEqual((True, None), observe('12345678901'))
        self.assertEqual((True, None), observe('12345678902'))
        self.assertEqual((False, None), observe(page))
        self.assertEqual((True, '12345678903'), observe('12345678903'))

    def test_no_catalogue_entry_for_url_less_or_ambiguous_ad(self):
        from gdo.mira.ChromeusSong import AdBreaks
        for sample in ({'clipId': '12345678901'}, {'adMarker': True},
                       {'clipUrl': 'https://youtu.be/12345678901', 'clipId': '12345678902'}):
            breaks = AdBreaks()
            self.assertEqual((True, None), breaks.observe('tab', 'abcdefghijk', sample))
            self.assertEqual((True, None), breaks.observe('tab', 'abcdefghijk', {}))
            self.assertEqual((True, None), breaks.observe('tab', 'abcdefghijk',
                             {'clipUrl': 'https://youtu.be/12345678903'}))

    def test_chromeus_only_accepts_public_youtube_watch_urls(self):
        from gdo.mira.ChromeusSong import watch_id
        self.assertEqual('CfGvGVUAE8U', watch_id('https://www.youtube.com/watch?v=CfGvGVUAE8U&t=2'))
        for url in ('https://not-youtube.test/watch?v=CfGvGVUAE8U',
                    'https://user@www.youtube.com/watch?v=CfGvGVUAE8U',
                    'https://www.youtube.com/account?v=CfGvGVUAE8U',
                    'https://www.youtube.com/watch?v=CfGvGVUAE8U&v=abcdefghijk'):
            with self.subTest(url=url):
                self.assertIsNone(watch_id(url))

    def test_now_playing_trigger(self):
        from gdo.mira.method.current_song import current_song
        self.assertEqual('np', current_song.gdo_trig())

    def test_standard_and_stream_metadata(self):
        self.assertEqual(('Artist', 'Title'), song_from_metadata({'xesam:artist': field(['Artist']), 'xesam:title': field('Title')}))
        self.assertEqual(('Remixer', 'Radio track'), song_from_metadata({'icy-title': field('Remixer - Radio track')}))
        self.assertEqual(('Bachliñski', 'Song'), song_from_metadata({'icy-title': field('BachliÃ±ski - Song')}))
        self.assertEqual((UNKNOWN_ARTIST, 'Solo'), song_from_metadata({'xesam:title': field('Solo')}))
        self.assertEqual(('Various Artists', 'Compilation'), song_from_metadata({'xesam:artist': field(['Various Artists']), 'xesam:title': field('Compilation')}))
        self.assertIsNone(song_from_metadata({}))

    def test_metadata_is_single_line(self):
        self.assertEqual(('A B', 'C D'), song_from_metadata({'xesam:artist': field(['A\nB']), 'xesam:title': field('C\x00D')}))

    def test_only_shareable_web_urls(self):
        for url in ('file:///home/example/music.mp3', 'http://localhost/live',
                    'http://127.0.0.1/live', 'https://user:pass@example.org/live',
                    'https://example.org/live?token=secret', 'https://example.org/\ntrack'):
            with self.subTest(url=url):
                self.assertIsNone(song_url({'xesam:url': field(url)}))
        self.assertEqual('https://radio.example.org/live', song_url({'xesam:url': field('https://radio.example.org/live')}))
        self.assertEqual('https://www.youtube.com/watch?v=abcdefghijk',
                         song_url({'xesam:url': field('https://www.youtube.com/watch?v=abcdefghijk&t=2')}))


class SongMonitorTest(unittest.IsolatedAsyncioTestCase):
    async def test_chromeus_fallback_gets_stars_without_changing_song_metadata(self):
        monitor = CurrentSongMonitor()
        track = ('Artist', 'Song', 'https://www.youtube.com/watch?v=abcdefghijk')
        song = ('chromeus:abcdefghijk', *track)
        with patch('gdo.mira.CurrentSong.desktop_user', return_value=None), \
                patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock, side_effect=lambda *_: []), \
                patch('gdo.mira.CurrentSong.read_chromeus_playing', new_callable=AsyncMock, return_value=[song]), \
                patch('gdo.video.MicTicker.MicTicker.enqueue') as enqueue:
            await monitor.poll()
            await monitor.poll()
        enqueue.assert_called_once_with('★ Now playing: Artist - Song ☆', song=track)

    async def test_native_chromium_metadata_skips_browser_poll(self):
        monitor = CurrentSongMonitor()
        song = ('org.mpris.MediaPlayer2.chromium.instance_1', 'Artist', 'Song', 'https://example.org/track')
        with patch('gdo.mira.CurrentSong.desktop_user', return_value=None), \
                patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock, return_value=[song]), \
                patch('gdo.mira.CurrentSong.read_chromeus_playing', new_callable=AsyncMock) as fallback, \
                patch('gdo.video.MicTicker.MicTicker.enqueue') as enqueue:
            await monitor.poll()
        fallback.assert_not_awaited()
        enqueue.assert_called_once_with('★ Now playing: Artist - Song ☆', song=song[1:])

    async def test_np_keeps_youtube_link_when_native_chromium_omits_it(self):
        from gdo.mira.method.current_song import current_song
        from gdo.video.MicTicker import MicTicker
        from collections import deque

        monitor = CurrentSongMonitor()
        url = 'https://www.youtube.com/watch?v=CTFXetst_tw'
        native = ('org.mpris.MediaPlayer2.chromium.instance_1', 'Christian Schneider', 'Solo - X Out', None)
        browser = [('chromeus:CTFXetst_tw', 'Christian Schneider - Topic', 'Solo - X Out', url)]
        with (patch('gdo.mira.CurrentSong.desktop_user', return_value=None),
              patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock, return_value=[native]),
              patch('gdo.mira.CurrentSong.read_chromeus_playing', new_callable=AsyncMock, return_value=browser),
              patch.multiple(MicTicker, _queue=deque(), _current=None, _started=0, _last_song=None)):
            await monitor.poll()
            text, started = MicTicker.snapshot(1)
            self.assertEqual('★ Now playing: Christian Schneider - Solo - X Out ☆', text)
            MicTicker.shown(started)
            command = MagicMock()
            await current_song.gdo_execute(command)
            command.reply.assert_called_once_with('mira_current_song_ticker_url', (*native[1:3], url))

    def test_ambiguous_or_mismatched_browser_links_are_not_attached(self):
        from gdo.mira.CurrentSong import merge_chromeus_links

        song = ('org.mpris.MediaPlayer2.chromium', 'Artist', 'Song', None)
        candidates = [('chromeus:1', 'Artist', 'Song', 'https://youtu.be/abcdefghijk'),
                      ('chromeus:2', 'Artist', 'Song', 'https://youtu.be/lmnopqrstuv')]
        self.assertEqual([song], merge_chromeus_links([song], candidates))
        self.assertEqual([song], merge_chromeus_links([song], [('chromeus:3', 'Other Artist', 'Song', candidates[0][3])]))

    async def test_song_change_emits_only_once(self):
        from gdo.base.Application import Application
        events = MagicMock()
        events.publish = AsyncMock()
        monitor = CurrentSongMonitor()
        with patch.object(Application, 'EVENTS', events, create=True), \
                patch('gdo.mira.CurrentSong.desktop_user', return_value=None), \
                patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock,
                      return_value=[('player', 'Artist', 'Song', None)]), \
                patch('gdo.video.MicTicker.MicTicker.enqueue'):
            await monitor.poll()
            await monitor.poll()
        events.publish.assert_awaited_once_with('mira_current_song_changed', 'Artist', 'Song')

    async def test_recording_monitors_song_changes(self):
        from gdo.base.Application import Application
        from gdo.mira.module_mira import module_mira
        module = module_mira()
        module.current_song_monitor = MagicMock()
        module.current_song_monitor.poll = AsyncMock()
        module.cfg_mira_livemode = MagicMock(return_value='recording')
        module.get_config_val = MagicMock(return_value='1')
        with patch.object(Application, 'IS_DOG', True):
            await module.current_song_timer()
            module.get_config_val.return_value = '0'
            await module.current_song_timer()
        module.current_song_monitor.poll.assert_awaited_once()

    async def test_leaving_show_forgets_tracks_so_return_announces_current_song(self):
        from gdo.base.Application import Application
        from gdo.mira.module_mira import module_mira
        module = module_mira()
        module.current_song_monitor = CurrentSongMonitor()
        module.current_song_monitor.player_tracks = {'player': ('artist', 'song', None)}
        module.cfg_mira_livemode = MagicMock(return_value='discuss')
        with patch.object(Application, 'IS_DOG', True):
            await module.current_song_timer()
        self.assertEqual({}, module.current_song_monitor.player_tracks)

    async def test_timer_only_runs_in_show_mode_and_when_enabled(self):
        from gdo.base.Application import Application
        from gdo.mira.module_mira import module_mira
        module = module_mira()
        module.current_song_monitor = MagicMock()
        module.current_song_monitor.poll = AsyncMock()
        module.cfg_mira_livemode = MagicMock(return_value='off')
        module.get_config_val = MagicMock(return_value='1')
        with patch.object(Application, 'IS_DOG', True):
            await module.current_song_timer()
            module.cfg_mira_livemode.return_value = 'show'
            module.get_config_val.return_value = '0'
            await module.current_song_timer()
            module.get_config_val.return_value = '1'
            await module.current_song_timer()
        module.current_song_monitor.poll.assert_awaited_once()

    async def test_only_playing_player_and_preferred_player(self):
        players = json.dumps([{'name': 'org.mpris.MediaPlayer2.firefox'}, {'name': 'org.mpris.MediaPlayer2.celluloid'}])
        playing = '\n'.join([json.dumps(field('Playing')), json.dumps(field({
            'xesam:title': field('Song'), 'xesam:url': field('https://example.org/track'),
        }))])
        paused = '\n'.join([json.dumps(field('Paused')), json.dumps(field({}))])
        with patch('gdo.mira.CurrentSong.busctl', new_callable=AsyncMock, side_effect=[players, playing, paused]) as bus:
            self.assertEqual(('org.mpris.MediaPlayer2.firefox', UNKNOWN_ARTIST, 'Song', 'https://example.org/track'),
                             await read_playing('user', 'org.mpris.MediaPlayer2.firefox'))
        self.assertIn('org.mpris.MediaPlayer2.firefox', bus.await_args_list[1].args)

    async def test_paused_player_is_ignored(self):
        players = json.dumps([{'name': 'org.mpris.MediaPlayer2.firefox'}])
        paused = '\n'.join([json.dumps(field('Paused')), json.dumps(field({'xesam:title': field('Song')}))])
        with patch('gdo.mira.CurrentSong.busctl', new_callable=AsyncMock, side_effect=[players, paused]):
            self.assertIsNone(await read_playing())

    async def test_changes_only_and_retry_on_full_queue(self):
        monitor = CurrentSongMonitor()
        song = ('player', 'Artist', 'Song', None)
        with patch('gdo.mira.CurrentSong.desktop_user', return_value=None), \
                patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock, return_value=[song]), \
                patch('gdo.video.MicTicker.MicTicker.enqueue', side_effect=[ValueError('full'), None]) as enqueue:
            with self.assertRaises(ValueError):
                await monitor.poll()
            await monitor.poll()
            await monitor.poll()
        self.assertEqual(2, enqueue.call_count)
        enqueue.assert_called_with('Now playing: Artist - Song', song=song[1:])

    async def test_firefox_track_is_queued_while_radio_keeps_playing(self):
        monitor = CurrentSongMonitor()
        radio = ('org.mpris.MediaPlayer2.celluloid', 'Station', 'Radio', None)
        firefox = ('org.mpris.MediaPlayer2.firefox.instance1', 'Artist', 'YouTube song', 'https://youtu.be/abcdefghijk')
        with patch('gdo.mira.CurrentSong.desktop_user', return_value=None), \
                patch('gdo.mira.CurrentSong.read_playing_all', new_callable=AsyncMock,
                      side_effect=[[radio], [radio, firefox], [radio, firefox]]), \
                patch('gdo.video.MicTicker.MicTicker.enqueue') as enqueue:
            await monitor.poll()
            await monitor.poll()
            await monitor.poll()
        self.assertEqual(2, enqueue.call_count)
        enqueue.assert_called_with('Now playing: Artist - YouTube song', song=firefox[1:])

    async def test_np_uses_last_rendered_song(self):
        from gdo.mira.method.current_song import current_song
        from gdo.video.MicTicker import MicTicker
        command = MagicMock()
        for song, key, args in (
            (None, 'mira_current_song_ticker_empty', ()),
            (('Artist', 'Song', None), 'mira_current_song_ticker', (('Artist', 'Song'),)),
            (('Artist', 'Song', 'https://example.org/track'), 'mira_current_song_ticker_url',
             (('Artist', 'Song', 'https://example.org/track'),)),
        ):
            with patch.object(MicTicker, 'last_song', return_value=song):
                await current_song.gdo_execute(command)
                command.reply.assert_called_with(key, *args)
