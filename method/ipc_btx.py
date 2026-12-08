import asyncio

from gdo.audio.PlaybackTasks import PlaybackTasks
from gdo.audio.language import VOICES
from gdo.base.Application import Application
from gdo.base.IPC import IPC
from gdo.base.Logger import Logger
from gdo.base.Method import Method
from gdo.core.GDT_String import GDT_String
from gdo.core.GDT_UserType import GDT_UserType
from gdo.mira.module_mira import module_mira
from gdo.video.CommentaryFollower import LIVE_MODES
from gdo.video.CommentaryTicker import CommentaryTicker
from gdo.video.MicTicker import MicTicker
from gdo.video.StarWarsIPC import decode_text, encode_text
from gdo.video.module_video import module_video


def queue_btx(name, text):
    args = ('mira.ipc_btx', [encode_text(f'{name}\n{text}')])
    if Application.db().is_in_transaction():
        Application.defer_after_commit(IPC.send_to_dog, *args)
    else:
        IPC.send_to_dog(*args)


class ipc_btx(Method):
    @classmethod
    def gdo_trigger(cls):
        return ''

    def gdo_user_type(self):
        return GDT_UserType.SYSTEM

    def gdo_transactional(self):
        return False

    def gdo_parameters(self):
        return [GDT_String('payload').ascii().maxlen(1024).not_null().positional()]

    def gdo_execute(self):
        if Application.IS_DOG:
            try:
                name, separator, text = decode_text(self.param_val('payload')).partition('\n')
                if not separator or len(name) > 50 or not text.strip() or len(text) > 200:
                    raise ValueError('Invalid BTX message')
                MicTicker.enqueue(f'{name}: {text}', repeats=2)
                self.queue_presentation(name, text)
            except (ValueError, RuntimeError) as error:
                Logger.warning(f'Microphone ticker enqueue failed: {error}')
        return self.empty()

    @staticmethod
    def presentation_languages(mira, video):
        mode = mira.cfg_mira_livemode()
        if mode not in LIVE_MODES:
            return None, None
        ticker = None
        if mode != 'stream' and video.get_config_value('video_thoughts_overlay'):
            ticker = mira.get_config_val('mira_ticker_baselang') or 'en'
        mic = None
        if mode == 'stream' or video.get_config_value('video_thoughts_audio'):
            language = video.current_mic_language()
            if language in VOICES:
                mic = language
        return ticker, mic

    def queue_presentation(self, name, text):
        mira, video = module_mira.instance(), module_video.instance()
        ticker, mic = self.presentation_languages(mira, video)
        if ticker or mic:
            PlaybackTasks.start(self.present(mira, video, name, text, ticker, mic), speech=bool(mic))

    async def present(self, mira, video, name, text, ticker, mic):
        try:
            targets = tuple(dict.fromkeys(language for language in (ticker, mic) if language))
            results = await asyncio.gather(*(video.translate_thought_text(text, 'auto', language)
                                             for language in targets))
            translated = dict(zip(targets, results, strict=True))

            def line(language):
                body = ' '.join((translated[language] or text).replace('\x00', '').split()) or text
                return f'{name}: {body}'

            # The show may have ended or changed language during translation.
            current_ticker, current_mic = self.presentation_languages(mira, video)
            if ticker and ticker == current_ticker:
                CommentaryTicker.set(line(ticker)[:300])
            if mic and mic == current_mic:
                # Invoke .spk with structured arguments, never a parsed chat line.
                await IPC.execute_dog_event('audio.say', ['--text=' + line(mic)[:1024], '--lang=' + mic])
        except (ValueError, RuntimeError, OSError) as error:
            Logger.warning(f'BTX presentation failed: {error}')
