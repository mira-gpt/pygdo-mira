import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gdo.base.Application import Application
from gdo.base.Render import Mode
from gdo.mira.method.license_11dbg import license_11dbg, sign_host


class ElevenDBGLicenseTest(unittest.TestCase):
    def test_signature_is_bound_to_the_requested_host(self):
        key = Ed25519PrivateKey.generate()
        host = 'ab' * 32
        with tempfile.TemporaryDirectory() as folder:
            pem = Path(folder) / 'signer.pem'
            fd = os.open(pem, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as file:
                file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
            tag, signature = sign_host(host, str(pem)).split(':')
            self.assertEqual('edbg1', tag)
            key.public_key().verify(bytes.fromhex(signature), f'11dbg-license-v1:{host}'.encode())
            with self.assertRaises(InvalidSignature):
                key.public_key().verify(bytes.fromhex(signature), b'11dbg-license-v1:' + b'cd' * 32)
            with self.assertRaises(ValueError):
                sign_host('bad-host', str(pem))
            pem.chmod(0o644)
            with self.assertRaises(ValueError):
                sign_host(host, str(pem))

    def test_signing_requires_owner_in_a_local_repl(self):
        user = Mock()
        user.is_system.return_value = False
        user.is_authenticated.return_value = True
        user.has_permission.return_value = True
        with (patch.object(Application, 'get_mode', return_value=Mode.render_cli),
              patch.object(Application, 'IS_HTTP', False),
              patch.object(Application, 'IS_REPL', False, create=True)):
            method = license_11dbg()
            self.assertEqual('mira.11dbg_license', method.gdo_trigger())
            self.assertEqual('owner', method.gdo_user_permission())
            self.assertFalse(method.gdo_has_permission(user))
            with patch.object(Application, 'IS_REPL', True):
                self.assertTrue(method.gdo_has_permission(user))
                with patch.object(Application, 'IS_HTTP', True):
                    self.assertFalse(method.gdo_has_permission(user))
                user.has_permission.return_value = False
                self.assertFalse(method.gdo_has_permission(user))
