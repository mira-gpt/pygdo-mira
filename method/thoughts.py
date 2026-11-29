from gdo.audio.language import VOICES, whisper_languages
from gdo.audio.module_audio import module_audio
from gdo.base.Application import Application
from gdo.base.IPC import IPC
from gdo.base.Method import Method
from gdo.core.GDT_Bool import GDT_Bool
from gdo.core.GDT_String import GDT_String
from gdo.mira.module_mira import module_mira
from gdo.video.module_video import module_video


class thoughts(Method):
    """Configure spoken audience commentary and optional microphone transcription."""

    def gdo_user_permission(self):
        return 'owner'

    def gdo_parameters(self):
        return [
            GDT_Bool('enabled').not_null().positional(),
            GDT_String('mic_lang').ascii().pattern(r'^[a-z]{2,3}$').positional(),
            GDT_String('base_lang').ascii().pattern(r'^(?:[a-z]{2,3}|null)$').positional(),
            GDT_Bool('transcribe').not_null().initial('0').positional(),
        ]

    async def gdo_execute(self):
        enabled = self.param_value('enabled')
        mic_lang = self.param_val('mic_lang')
        base_lang = self.param_val('base_lang')
        transcribe = self.param_value('transcribe')
        audio = module_audio.instance()
        language = mic_lang or audio.get_config_val('audio_microphone_language')

        if (enabled or mic_lang) and language not in VOICES:
            return self.err('mira_thoughts_voice_unsupported', (language or '–',))
        if transcribe:
            try:
                if language not in whisper_languages():
                    return self.err('audio_mic_language_unsupported', (language or '–',))
            except ImportError:
                return self.err('audio_mic_whisper_missing')

        translate = bool(enabled and base_lang and base_lang != 'null')
        if mic_lang:
            await audio.save_config_val('audio_microphone_language', mic_lang)
        if base_lang and base_lang != 'null':
            await module_mira.instance().save_config_val('mira_ticker_baselang', base_lang)
        await module_video.instance().save_config_val('video_thoughts_translate', '1' if translate else '0')
        await audio.save_config_val('audio_microphone', '1' if transcribe else '0')

        switch = '1' if enabled else '0'
        args = ('video.ipc_thoughts', [switch, switch])
        if Application.db().is_in_transaction():
            Application.defer_after_commit(IPC.send_to_dog, *args)
        else:
            IPC.send_to_dog(*args)
        return self.reply('mira_thoughts_queued_on' if enabled else 'mira_thoughts_queued_off')
