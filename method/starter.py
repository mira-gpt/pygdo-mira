from gdo.base.Method import Method
from gdo.message.GDT_HTML import GDT_HTML


class starter(Method):
    def gdo_connectors(self):
        return 'tcp'

    def gdo_needs_authentication(self):
        return True

    def gdo_in_channels(self):
        return False

    def gdo_execute(self):
        if not self.allows_connector():
            return self.err('err_method_connector_not_supported')
        if self._env_channel is not None or not self._env_user.is_authenticated():
            return self.err('err_mira_starter_private')
        try:
            from gdo.mira_challs.StarterToken import starter_token
            token = starter_token(self._env_user)
        except (ImportError, OSError, ValueError):
            return self.err('err_mira_starter_unavailable')
        return GDT_HTML().text(token)
