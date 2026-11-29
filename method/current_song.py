"""Show the last music entry drawn by the ticker."""

from gdo.base.Method import Method


class current_song(Method):
    @classmethod
    def gdo_trig(cls):
        return 'np'

    async def gdo_execute(self):
        try:
            from gdo.video.MicTicker import MicTicker
            song = MicTicker.last_song()
        except ImportError:
            song = None
        if not song:
            return self.reply('mira_current_song_ticker_empty')
        return self.reply('mira_current_song_ticker_url' if song[2] else 'mira_current_song_ticker',
                          song if song[2] else song[:2])
