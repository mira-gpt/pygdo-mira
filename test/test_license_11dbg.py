import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from gdo.base.Application import Application
from gdo.base.Render import Mode
from gdo.mira.GDT_ElevenDBGSaltMap import GDT_ElevenDBGSaltMap
from gdo.mira.method.license_11dbg import license_11dbg, sign_host


class ElevenDBGLicenseTest(unittest.TestCase):
    def test_signature_is_bound_to_the_requested_host(self):
        key = Ed25519PrivateKey.generate()
        host = 'ab' * 32
        version, salt = '0.0.4', 'example-salt'
        digest = sha256(salt.encode()).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            pem = Path(folder) / 'signer.pem'
            fd = os.open(pem, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'wb') as file:
                file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
            tag, signature = sign_host(host, str(pem), version, salt).split(':')
            self.assertEqual('edbg2', tag)
            key.public_key().verify(bytes.fromhex(signature), f'11dbg-license-v2:{version}:{digest}:{host}'.encode())
            for other in (('0.0.5', digest, host), (version, '0' * 64, host), (version, digest, 'cd' * 32)):
                with self.assertRaises(InvalidSignature):
                    key.public_key().verify(bytes.fromhex(signature), ('11dbg-license-v2:' + ':'.join(other)).encode())
            with self.assertRaises(ValueError):
                sign_host('bad-host', str(pem), version, salt)
            pem.chmod(0o644)
            with self.assertRaises(ValueError):
                sign_host(host, str(pem), version, salt)

    def test_salt_map_accepts_only_objects_with_valid_releases_and_salts(self):
        column = GDT_ElevenDBGSaltMap()
        self.assertTrue(column.validate('{}'))
        self.assertTrue(column.validate('{"0.0.4":"abcdef","0.0.5-pre":"example"}'))
        self.assertEqual('*****', column.display_var('{"0.0.4":"abcdef"}'))
        for value in ('[]', 'null', '{"latest":"abc"}', '{"0.0.4":123}', '{"0.0.4":""}', '{"0.0.4":"a b"}'):
            self.assertFalse(column.validate(value))

    def test_generator_uses_the_configured_salt_and_rejects_an_unknown_version(self):
        with patch.object(Application, 'get_mode', return_value=Mode.render_cli):
            method = license_11dbg()
        method._env_user = Mock()
        versions = Mock()
        versions.get_config_value.return_value = {'0.0.4': 'abc', '0.0.5': 'def'}
        params = {'version': '0.0.5', 'host': 'ab' * 32}
        with (patch.object(license_11dbg, 'gdo_has_permission', return_value=True),
              patch.object(license_11dbg, 'gdo_module', return_value=versions),
              patch.object(license_11dbg, 'param_val', side_effect=params.__getitem__),
              patch.object(license_11dbg, 'err') as error,
              patch('gdo.mira.method.license_11dbg.sign_host', return_value='edbg2:signature') as sign,
              patch.dict(os.environ, {'ELEVENDBG_SIGNING_KEY_FILE': '/test/signing.pem'})):
            self.assertEqual('edbg2:signature', method.gdo_execute().get_val())
            sign.assert_called_once_with(params['host'], '/test/signing.pem', '0.0.5', 'def')
            versions.get_config_value.assert_called_once_with('mira_11dbg_keys')
            params['version'] = '0.0.6'
            method.gdo_execute()
            error.assert_called_once_with('err_mira_11dbg_unknown_version')
            self.assertEqual(1, sign.call_count)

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
