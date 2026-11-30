from gdo.base.GDT import GDT
from gdo.base.Method import Method
from gdo.core.GDT_RestOfText import GDT_RestOfText
from gdo.date.Time import Time
from gdo.mira.util import send_to_mira, websocket_ai_allowed


class prompt(Method):
    """Deliver an explicitly addressed prompt to Mira's tmux event input."""

    @classmethod
    def gdo_trigger(cls) -> str:
        return 'mira.prompt'

    def has_permission(self, user, display_error: bool = True) -> bool:
        if self._env_channel and not user.is_staff():
            return False if not display_error else self.err_generic_permission()
        return super().has_permission(user, display_error)

    def _disabled_in_channel(self, channel) -> bool:
        from gdo.mira.method.enabled import enabled
        setting = enabled().env_channel(channel)._get_config_channel('disabled', channel)
        return setting.get_value()

    def gdo_parameters(self) -> list[GDT]:
        return [
            GDT_RestOfText('prompt').not_null(),
        ]

    @staticmethod
    def prompt_author(user) -> str:
        """Use the immutable connector account name, never a display name."""
        return user.get_name_sid()

    def gdo_execute(self) -> GDT:
        if not websocket_ai_allowed(self._env_server, getattr(self, '_message', None)):
            return self.err('err_ws_mira_ai_disabled')
        channel = self._env_channel
        location = channel.get_name() if channel else '#-'
        text = self.param_value('prompt')
        author = getattr(self, '_env_reply_to', None) or self._env_user
        event = f"$chat\n{Time.get_date()} {location} {self.prompt_author(author)} {text}\n$chat_done"
        from gdo.mira.module_mira import module_mira
        event = module_mira.instance().with_liveshow_state(event)
        send_to_mira(event)
        return self.empty()
