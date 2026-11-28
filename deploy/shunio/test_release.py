"""Offline safety tests; no real Docker daemon operations."""
import argparse
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('shunio_release', HERE / 'release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


class ReleaseSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        shutil.copy2(HERE / 'customer.env.example', self.directory / 'customer.env.example')
        (self.directory / 'config').mkdir()
        (self.directory / 'config/config.yaml').write_text('server: {}\n')
        self.args = argparse.Namespace(directory=str(self.directory), public_url='http://192.168.1.50',
            admin_email='admin@example.com', langfuse_url=None, media_url=None)

    def tearDown(self):
        self.temp.cleanup()

    def test_init_preserves_keys_and_customer_runtime_config(self):
        release.init_env(self.args)
        before = (self.directory / '.env').read_bytes()
        (self.directory / 'config/runtime.yaml').write_text('customer: preserved\n')
        release.init_env(self.args)
        self.assertEqual(before, (self.directory / '.env').read_bytes())
        values = release.read_env(self.directory / '.env')
        self.assertEqual(len(values['SYSTEM_AES_KEY'].encode()), 32)
        self.assertEqual(values['LANGFUSE_PUBLIC_KEY'], values['LANGFUSE_INIT_PROJECT_PUBLIC_KEY'])
        self.assertEqual(values['LANGFUSE_NEXTAUTH_URL'], 'http://192.168.1.50:3000')
        self.assertEqual(values['LANGFUSE_HOST'], 'http://langfuse-web:3000')
        self.assertEqual((self.directory / '.env').stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.directory / 'config/runtime.yaml').read_text(), 'customer: preserved\n')

    def test_invalid_origin_never_writes_credentials(self):
        self.args.public_url = 'http://user:password@example.com'
        with self.assertRaises(RuntimeError):
            release.init_env(self.args)
        self.assertFalse((self.directory / '.env').exists())

    def test_checksum_detects_changed_file(self):
        release.checksums(self.directory)
        (self.directory / 'customer.env.example').write_text('tampered\n')
        with self.assertRaisesRegex(RuntimeError, 'Checksum mismatch'):
            release.verify(self.directory)

    def test_checksum_rejects_escape_path(self):
        (self.directory / 'SHA256SUMS').write_text('0' * 64 + '  ../outside\n')
        with self.assertRaisesRegex(RuntimeError, 'Invalid/missing'):
            release.verify(self.directory)

    def test_arm_image_is_rejected(self):
        with patch.object(release, 'output', return_value=json.dumps([{'Os':'linux','Architecture':'arm64'}])):
            with self.assertRaisesRegex(RuntimeError, 'linux/amd64'):
                release.inspect_image('example:version')

    def test_backup_requires_explicit_quiescence_before_any_docker(self):
        args = argparse.Namespace(directory=str(self.directory), output=str(self.directory.parent / 'unused-backup'), confirm_quiesced=False)
        with patch.object(release, 'run') as command:
            with self.assertRaisesRegex(RuntimeError, 'confirm-quiesced'):
                release.backup(args)
            command.assert_not_called()

    def test_sandbox_inventory_keeps_ownership_but_not_credentials(self):
        inventory = self.directory / 'sandbox.json'
        args = argparse.Namespace(directory=str(self.directory), output=str(inventory),
            tenant_id='123', config_id='global-default', session_id=None)
        container = {'Id':'a' * 64, 'Image':'sha256:original', 'State':{'Status':'exited'},
            'Config':{'Image':'shunio/sandbox:version', 'Env':['TOKEN=never-export'],
                'Labels':{'com.weknora.sandbox.managed':'true', 'weknora_tenant_id':'123',
                    'weknora_session_id':'session-1','weknora_sandbox_config_id':'global-default'}},
            'Mounts':[]}
        with patch.object(release, 'preflight'), patch.object(release, 'run') as mutation:
            with patch.object(release, 'output', side_effect=['a' * 64, json.dumps([container])]) as query:
                release.sandbox_inventory(args)
                self.assertIn('label=weknora_tenant_id=123', query.call_args_list[0].args[0])
                mutation.assert_not_called()
        content = inventory.read_text()
        self.assertNotIn('never-export', content)
        self.assertEqual(json.loads(content)['containers'][0]['ownership']['weknora_session_id'], 'session-1')
        self.assertEqual(inventory.stat().st_mode & 0o777, 0o600)

    def test_restore_never_mutates(self):
        with patch.object(release, 'run') as command:
            with self.assertRaisesRegex(RuntimeError, 'No data was changed'):
                release.restore(self.args)
            command.assert_not_called()

    def test_compose_does_not_inherit_developer_credentials_or_profiles(self):
        release.init_env(self.args)
        (self.directory / 'images.lock.env').write_text('POSTGRES_IMAGE=example:version\n')
        with patch.dict(os.environ, {'AWS_SECRET_ACCESS_KEY':'must-not-leak','COMPOSE_PROFILES':'full','DB_PASSWORD':'developer'}):
            with patch.object(release, 'run') as command:
                release.compose(self.directory, 'config', '--quiet')
                inherited = command.call_args.kwargs['env']
                self.assertNotIn('AWS_SECRET_ACCESS_KEY', inherited)
                self.assertNotIn('COMPOSE_PROFILES', inherited)
                self.assertNotIn('DB_PASSWORD', inherited)

if __name__ == '__main__':
    unittest.main()
