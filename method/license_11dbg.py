import os
import re
import stat

from gdo.base.Application import Application
from gdo.base.Method import Method
from gdo.base.Render import Mode
from gdo.core.GDT_String import GDT_String


def sign_host(host: str, key_path: str) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    if not re.fullmatch(r'[0-9a-f]{64}', host):
        raise ValueError('Invalid ElevenDBG host code')
    fd = os.open(key_path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as pem:
        info = os.fstat(pem.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or not 1 <= info.st_size <= 4096):
            raise ValueError('Signing key must be a private, owned 0600 PEM file')
        data = pem.read(4097)
        if len(data) > 4096:
            raise ValueError('Signing key is too large')
        signer = load_pem_private_key(data, password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        raise ValueError('Signing key must use Ed25519')
    signature = signer.sign(f'11dbg-license-v1:{host}'.encode('ascii'))
    return f'edbg1:{signature.hex()}'


class license_11dbg(Method):
    @classmethod
    def gdo_trigger(cls) -> str:
        return 'mira.11dbg_license'

    def gdo_user_permission(self) -> str:
        return 'owner'

    def gdo_method_hidden(self) -> bool:
        return True

    def gdo_transactional(self) -> bool:
        return False

    def gdo_in_channels(self) -> bool:
        return False

    def gdo_has_permission(self, user) -> bool:
        return (Application.get_mode() == Mode.render_cli
                and not Application.IS_HTTP
                and getattr(Application, 'IS_REPL', False)
                and user is not None and not user.is_system()
                and user.is_authenticated() and user.has_permission('owner'))

    def gdo_parameters(self):
        return [GDT_String('host').ascii().pattern(r'^[0-9a-f]{64}$').not_null().minlen(64).maxlen(64)]

    def gdo_execute(self):
        from cryptography.exceptions import UnsupportedAlgorithm

        if not self.gdo_has_permission(self._env_user):
            return self.err('err_mira_11dbg_signing_key')
        path = os.environ.get('ELEVENDBG_SIGNING_KEY_FILE', '')
        if not os.path.isabs(path):
            return self.err('err_mira_11dbg_signing_key')
        try:
            license_text = sign_host(self.param_val('host'), path)
        except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
            return self.err('err_mira_11dbg_signing_key')
        return GDT_String('license').val(license_text)
