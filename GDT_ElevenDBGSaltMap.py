import re

from gdo.core.GDT_JSON import GDT_JSON


VERSION_PATTERN = r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?'
SALT_PATTERN = r'[\x21-\x7e]{1,256}'


class GDT_ElevenDBGSaltMap(GDT_JSON):
    def __init__(self):
        super().__init__('mira_11dbg_keys')
        self.not_null().initial('{}').maxlen(8192).tooltip('tt_mira_11dbg_keys')
        self._input_type = 'password'

    def is_secret(self) -> bool:
        return True

    @classmethod
    def display_var(cls, val: str) -> str:
        return '*****' if val and val != '{}' else '{}'

    def validate(self, val: str | None) -> bool:
        if not super().validate(val):
            return False
        data = self.to_value(val)
        if isinstance(data, dict) and all(
            len(version) <= 64 and re.fullmatch(VERSION_PATTERN, version)
            and isinstance(salt, str) and re.fullmatch(SALT_PATTERN, salt)
            for version, salt in data.items()
        ):
            return True
        return self.error('err_mira_11dbg_keys')
