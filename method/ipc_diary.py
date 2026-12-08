from gdo.base.Application import Application
from gdo.base.Logger import Logger
from gdo.base.Method import Method
from gdo.base.ModuleLoader import ModuleLoader
from gdo.core.GDT_UInt import GDT_UInt
from gdo.mira.module_mira import module_mira
from gdo.mira.util import send_to_mira


class ipc_diary(Method):
    @classmethod
    def gdo_trigger(cls):
        return ''

    def gdo_parameters(self):
        return [GDT_UInt('owner').min(1).not_null().positional(),
                GDT_UInt('entry').min(1).not_null().positional(),
                GDT_UInt('paragraph').not_null().positional()]

    def gdo_execute(self):
        if not Application.IS_DOG or not self._env_user or not self._env_user.is_system():
            return self.empty()
        try:
            mira = module_mira.instance()
            diary = ModuleLoader.instance().get_module('diary')
            if (not diary or not diary.is_enabled() or not mira or not mira.is_enabled()
                    or mira.cfg_agent_name() != 'mira'):
                return self.empty()
            from gdo.diary.DiaryMira import issue_token
            if token := issue_token(*(self.param_val(key) for key in ('owner', 'entry', 'paragraph'))):
                send_to_mira(mira.with_liveshow_state(f'$diary {token}'), interrupt=False)
        except Exception:
            Logger.warning('Could not deliver a private diary notice')
        return self.empty()
