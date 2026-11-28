"""Offline safety tests; no real Docker daemon operations."""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
import shutil
import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('shunio_release', HERE / 'release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def synthetic_image_archive(path, refs, config=None, config_path=None, member_type=tarfile.REGTYPE,
                            repeat_config=False, duplicate_tags=False):
    config = config if config is not None else {
        'os':'linux', 'architecture':'amd64', 'config':{'Cmd':['example']},
        'rootfs':{'type':'layers','diff_ids':['sha256:' + 'a' * 64]}, 'history':[{'created_by':'fixture'}]}
    content = json.dumps(config, sort_keys=True).encode()
    digest = hashlib.sha256(content).hexdigest()
    name = config_path or 'blobs/sha256/' + digest
    tags = list(refs) + list(refs) if duplicate_tags else list(refs)
    manifest = json.dumps([{'Config':name, 'RepoTags':tags, 'Layers':[]}]).encode()
    with tarfile.open(path, 'w') as archive:
        item = tarfile.TarInfo('manifest.json')
        item.size = len(manifest)
        archive.addfile(item, io.BytesIO(manifest))
        for _ in range(2 if repeat_config else 1):
            item = tarfile.TarInfo(name)
            item.type = member_type
            if member_type == tarfile.SYMTYPE:
                item.linkname = '/outside'
                archive.addfile(item)
            else:
                item.size = len(content)
                archive.addfile(item, io.BytesIO(content))
    return 'sha256:' + digest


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

    def test_from_mirror_preserves_digest_and_stage_or_nonhub_sources(self):
        original = ("FROM --platform=$BUILDPLATFORM node:24@sha256:abc AS builder\n"
                    "FROM docker.io/nginx:1.30@sha256:def AS runtime\n"
                    "FROM langfuse/langfuse:3 AS thirdparty\n"
                    "FROM ghcr.io/example/tool:1 AS external\n"
                    "FROM registry.example:5000/base:2 AS private\n"
                    "FROM runtime AS sandbox\n"
                    "FROM scratch AS empty\n")
        rewritten = release.rewrite_dockerhub_from(original, 'mirror.example:5000')
        self.assertIn('mirror.example:5000/library/node:24@sha256:abc AS builder', rewritten)
        self.assertIn('mirror.example:5000/library/nginx:1.30@sha256:def AS runtime', rewritten)
        self.assertIn('mirror.example:5000/langfuse/langfuse:3 AS thirdparty', rewritten)
        self.assertIn('FROM ghcr.io/example/tool:1 AS external', rewritten)
        self.assertIn('FROM registry.example:5000/base:2 AS private', rewritten)
        self.assertIn('FROM runtime AS sandbox', rewritten)
        self.assertIn('FROM scratch AS empty', rewritten)

    def test_mirror_rejects_credentials_scheme_path_and_invalid_port(self):
        for host in ['https://mirror.example', 'user:password@mirror.example',
                     'mirror.example/library', 'mirror.example:99999', 'mirror.example;id']:
            with self.subTest(host=host), self.assertRaises(RuntimeError):
                release.validate_registry_host(host)

    def test_local_dependency_never_pulls_and_records_existing_digest(self):
        image = {'Id':'sha256:existing', 'RepoDigests':['redis@sha256:' + 'a' * 64]}
        with patch.object(release, 'inspect_image', return_value=image), patch.object(release, 'run') as mutation:
            actual, resolved = release.dependency_image('redis:7.0-alpine', use_local=True)
            mutation.assert_not_called()
            self.assertEqual(actual['Id'], 'sha256:existing')
            self.assertEqual(resolved, image['RepoDigests'][0])

    def test_local_dependency_missing_digest_or_wrong_arch_fails_without_pull(self):
        with patch.object(release, 'inspect_image', return_value={'Id':'local', 'RepoDigests':[]}), patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'RepoDigest'):
                release.dependency_image('redis:7.0-alpine', use_local=True)
            mutation.assert_not_called()
        with patch.object(release, 'inspect_image', side_effect=RuntimeError('expected linux/amd64')), patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'linux/amd64'):
                release.dependency_image('redis:7.0-alpine', use_local=True)
            mutation.assert_not_called()

    def test_default_dependency_mode_still_pulls_exact_platform(self):
        image = {'Id':'sha256:existing', 'RepoDigests':['redis@sha256:' + 'a' * 64]}
        with patch.object(release, 'inspect_image', return_value=image), patch.object(release, 'run') as mutation:
            release.dependency_image('redis:7.0-alpine')
            mutation.assert_called_once_with(['docker', 'pull', '--platform', 'linux/amd64', 'redis:7.0-alpine'])

    @unittest.skipIf(sys.version_info < (3, 12), 'Build archive safety requires Python 3.12+')
    def test_build_apt_mirror_dispatch_and_manifest_are_recorded(self):
        for apt_mirror in [None, 'MIRRORS.USTC.EDU.CN:80']:
            with self.subTest(apt_mirror=apt_mirror):
                destination = self.directory / ('release-mirror' if apt_mirror else 'release-default')
                args = argparse.Namespace(output=str(destination), skill_images=None, with_cli=False,
                    dockerhub_mirror=None, apt_mirror=apt_mirror, use_local_dependencies=True,
                    npm_registry='https://registry.npmmirror.com' if apt_mirror else None)
                calls = []
                def fake_run(command, **kwargs):
                    calls.append(command)
                    if command[0] == 'git':
                        archive = Path(command[command.index('-o') + 1])
                        with tarfile.open(archive, 'w') as bundle:
                            for name in ['compose.yml','customer.env.example','release.py','shunio','README.md']:
                                bundle.add(HERE / name, arcname='deploy/shunio/' + name)
                            config = b'server: {}\n'
                            item = tarfile.TarInfo('config/config.yaml')
                            item.size = len(config)
                            bundle.addfile(item, io.BytesIO(config))
                    if command[:3] == ['docker','image','save']:
                        synthetic_image_archive(Path(command[command.index('-o') + 1]), command[command.index('-o') + 2:])
                image = {'Id':'sha256:fixture', 'Os':'linux', 'Architecture':'amd64'}
                with patch.object(release, 'output', side_effect=['', 'a' * 40, 'c' * 40, 'd' * 40]), \
                     patch.object(release, 'run', side_effect=fake_run), \
                     patch.object(release, 'inspect_image', return_value=image), \
                     patch.object(release, 'dependency_image', return_value=(image, 'example@sha256:' + 'b' * 64)):
                    release.build(args)
                builds = [command for command in calls if command[:3] == ['docker','buildx','build']]
                self.assertEqual(len(builds), 4)
                for command in builds:
                    role = command[command.index('-t') + 1].split('/')[1].split(':')[0]
                    sent = [command[n + 1] for n, value in enumerate(command) if value == '--build-arg']
                    if role == 'frontend' and apt_mirror:
                        self.assertIn('NPM_REGISTRY=https://registry.npmmirror.com', sent)
                    if not apt_mirror or role == 'frontend':
                        self.assertFalse(any('MIRROR' in value for value in sent))
                    elif role in ['app','sandbox']:
                        self.assertIn('APK_MIRROR_ARG=mirrors.ustc.edu.cn:80', sent)
                        self.assertFalse(any(value.startswith('APT_MIRROR=') for value in sent))
                    else:
                        self.assertIn('APT_MIRROR=http://mirrors.ustc.edu.cn:80', sent)
                manifest = json.loads((destination / 'manifest.json').read_text())
                self.assertEqual(manifest['build_options']['apt_mirror'], apt_mirror.lower() if apt_mirror else None)
                self.assertEqual(manifest['source_commit'], 'a' * 40)
                self.assertEqual(manifest['deployment_config_commit'], 'a' * 40)
                self.assertEqual(manifest['base_image_count'], 10)

    def test_https_build_sources_reject_credentials_and_proxy_injection(self):
        self.assertEqual(release.validate_https_url('https://registry.example/simple/', '--python-index-url'), 'https://registry.example/simple')
        for value in ['http://registry.example', 'https://user:secret@registry.example',
                      'https://registry.example?token=secret', 'https://proxy.example,direct',
                      'https://proxy.example|direct']:
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                release.validate_https_url(value, '--goproxy')
        with self.assertRaises(RuntimeError):
            release.validate_https_url('https://rust.example/subpath', '--rust-mirror', True)

    def _trusted_frontend(self):
        return {'Id':'sha256:' + 'e' * 64, 'Os':'linux', 'Architecture':'amd64',
            'Config':{'Labels':{'org.opencontainers.image.revision':'b' * 40,
                              'org.opencontainers.image.version':release.VERSION}}}

    def test_frontend_reuse_rejects_wrong_id_revision_tree_and_runtime_args(self):
        cases = [('wrong-id', 'sha256:' + 'f' * 64, 'b' * 40, 'd' * 40, {}),
                 ('wrong-revision', 'sha256:' + 'e' * 64, 'c' * 40, 'd' * 40, {}),
                 ('wrong-tree', 'sha256:' + 'e' * 64, 'b' * 40, 'c' * 40, {}),
                 ('runtime-args', 'sha256:' + 'e' * 64, 'b' * 40, 'd' * 40, {'VITE_BASE_PATH':'/changed'})]
        for name, image_id, label_revision, old_tree, runtime_args in cases:
            with self.subTest(case=name):
                image = self._trusted_frontend()
                image['Config']['Labels']['org.opencontainers.image.revision'] = label_revision
                with patch.object(release, 'inspect_image', return_value=image), \
                     patch.object(release, 'output', side_effect=['b' * 40, old_tree]):
                    with self.assertRaises(RuntimeError):
                        release.verified_frontend_reuse(HERE, 'b' * 12, image_id, 'd' * 40, runtime_args)

    @unittest.skipIf(sys.version_info < (3, 12), 'Build archive safety requires Python 3.12+')
    def test_frontend_reuse_requires_both_explicit_flags(self):
        args = argparse.Namespace(dockerhub_mirror=None, apt_mirror=None,
            reuse_frontend_from_revision='b' * 12, reuse_frontend_image_id=None)
        with patch.object(release, 'run') as mutation, patch.object(release, 'output') as query:
            with self.assertRaisesRegex(RuntimeError, 'provided together'):
                release.build(args)
            mutation.assert_not_called()
            query.assert_not_called()

    def test_frontend_reuse_rejects_arm_image_before_any_build(self):
        image = self._trusted_frontend()
        image['Architecture'] = 'arm64'
        with patch.object(release, 'output', side_effect=['b' * 40, json.dumps([image])]), \
             patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'linux/amd64'):
                release.verified_frontend_reuse(HERE, 'b' * 12, image['Id'], 'd' * 40, {})
            mutation.assert_not_called()

    @unittest.skipIf(sys.version_info < (3, 12), 'Build archive safety requires Python 3.12+')
    def test_reuse_skips_frontend_build_and_keeps_true_per_image_revision(self):
        dest = self.directory / 'release-reused'
        args = argparse.Namespace(output=str(dest), skill_images=None, with_cli=False,
            dockerhub_mirror=None, apt_mirror=None, use_local_dependencies=True,
            npm_registry='https://registry.npmmirror.com', python_index_url='https://pypi.example/simple',
            goproxy='https://goproxy.example', rust_mirror='https://rust.example',
            reuse_frontend_from_revision='b' * 12, reuse_frontend_image_id='sha256:' + 'e' * 64)
        calls = []
        def fake_run(command, **kwargs):
            calls.append(command)
            if command[0] == 'git':
                archive = Path(command[command.index('-o') + 1])
                with tarfile.open(archive, 'w') as bundle:
                    for name in ['compose.yml','customer.env.example','release.py','shunio','README.md']:
                        bundle.add(HERE / name, arcname='deploy/shunio/' + name)
                    config = b'server: {}\n'
                    item = tarfile.TarInfo('config/config.yaml')
                    item.size = len(config)
                    bundle.addfile(item, io.BytesIO(config))
            if command[:3] == ['docker','image','save']:
                synthetic_image_archive(Path(command[command.index('-o') + 1]), command[command.index('-o') + 2:])
        image = self._trusted_frontend()
        with patch.object(release, 'output', side_effect=['','a'*40,'c'*40,'d'*40,'b'*40,'d'*40]), \
             patch.object(release, 'run', side_effect=fake_run), \
             patch.object(release, 'inspect_image', return_value=image), \
             patch.object(release, 'dependency_image', return_value=(image, 'example@sha256:' + 'f' * 64)):
            release.build(args)
        builds = [command for command in calls if command[:3] == ['docker','buildx','build']]
        self.assertEqual(len(builds), 3)
        for command in builds:
            role = command[command.index('-t') + 1].split('/')[1].split(':')[0]
            self.assertNotEqual(role, 'frontend')
            sent = [command[n+1] for n, value in enumerate(command) if value == '--build-arg']
            self.assertIn('PYTHON_INDEX_URL=https://pypi.example/simple', sent)
            if role in ['app','sandbox']:
                self.assertIn('NPM_REGISTRY=https://registry.npmmirror.com', sent)
            if role in ['app','sandbox']:
                self.assertIn('GOPROXY_ARG=https://goproxy.example', sent)
            if role == 'app':
                self.assertIn('RUST_MIRROR=https://rust.example', sent)
        self.assertFalse(any(command[:2] == ['docker','tag'] and any('shunio/frontend:' in str(value) for value in command) for command in calls))
        manifest = json.loads((dest / 'manifest.json').read_text())
        self.assertEqual(manifest['source_commit'], 'a' * 40)
        front = next(image for image in manifest['images'] if image.get('role') == 'frontend')
        self.assertTrue(front['reused'])
        self.assertEqual(front['source_revision'], 'b' * 40)
        self.assertEqual(front['source_tree_hash'], 'd' * 40)
        for item in manifest['images']:
            if item['kind'] == 'custom' and item['role'] != 'frontend':
                self.assertEqual(item['source_revision'], 'a' * 40)
                self.assertEqual(item['source_tree_hash'], 'c' * 40)
                self.assertFalse(item['reused'])
        self.assertEqual(manifest['build_options']['npm_registry'], args.npm_registry)
        self.assertEqual(manifest['build_options']['python_index_url'], args.python_index_url)
        self.assertEqual(manifest['build_options']['goproxy'], args.goproxy)
        self.assertEqual(manifest['build_options']['rust_mirror'], args.rust_mirror)

    def _export_ids(self):
        return {role: 'sha256:' + str(index) * 64 for index, role in enumerate(release.CUSTOM_ROLES, 1)}

    def test_export_ids_require_all_roles_exact_and_unique(self):
        identities = self._export_ids()
        values = [role + '=' + identity for role, identity in identities.items()]
        self.assertEqual(release.explicit_custom_image_ids(values), identities)
        for invalid in [values[:-1], values + [values[0]], ['app=mutable:tag'], ['other=sha256:' + 'e' * 64]]:
            with self.subTest(values=invalid), self.assertRaises(RuntimeError):
                release.explicit_custom_image_ids(invalid)

    def test_export_rejects_fixed_tag_id_revision_and_version_mismatches(self):
        identities = self._export_ids()
        for issue in ['id', 'revision', 'version']:
            def image(ref):
                role = ref.split('/')[1].split(':')[0]
                item = {'Id': identities[role], 'Os':'linux','Architecture':'amd64',
                    'Config':{'Labels':{'org.opencontainers.image.revision':'a' * 40,
                                       'org.opencontainers.image.version':release.VERSION}}}
                if role == 'app':
                    if issue == 'id': item['Id'] = 'sha256:' + 'f' * 64
                    if issue == 'revision': item['Config']['Labels']['org.opencontainers.image.revision'] = 'f' * 40
                    if issue == 'version': item['Config']['Labels']['org.opencontainers.image.version'] = 'wrong-version'
                return item
            front = {'kind':'custom','role':'frontend','ref':'frontend','id':identities['frontend']}
            with self.subTest(issue=issue), patch.object(release, 'inspect_image', side_effect=image), \
                 patch.object(release, 'verified_frontend_reuse', return_value=front), patch.object(release, 'run') as mutation:
                with self.assertRaises(RuntimeError):
                    release.existing_custom_records(HERE, 'a' * 40, 'c' * 40, 'd' * 40, identities)
                mutation.assert_not_called()

    def test_export_rejects_wrong_platform_and_unapproved_frontend_source(self):
        identities = self._export_ids()
        with patch.object(release, 'output', return_value=json.dumps([{'Os':'linux','Architecture':'arm64'}])), \
             patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'linux/amd64'):
                release.existing_custom_records(HERE, 'a' * 40, 'c' * 40, 'd' * 40, identities)
            mutation.assert_not_called()
        image = self._trusted_frontend()
        image['Id'] = identities['frontend']
        with patch.object(release, 'inspect_image', return_value=image):
            with self.assertRaisesRegex(RuntimeError, 'explicit validated frontend reuse'):
                release.existing_custom_records(HERE, 'a' * 40, 'c' * 40, 'd' * 40, identities)
            with patch.object(release, 'output', side_effect=['b' * 40, 'e' * 40]):
                with self.assertRaisesRegex(RuntimeError, 'source tree changed'):
                    release.existing_custom_records(HERE, 'a' * 40, 'c' * 40, 'd' * 40, identities,
                        'b' * 12, identities['frontend'])

    @unittest.skipIf(sys.version_info < (3, 12), 'Export archive safety requires Python 3.12+')
    def test_export_requires_full_source_commit_and_explicit_local_dependencies(self):
        values = [role + '=' + identity for role, identity in self._export_ids().items()]
        for revision, local in [('a' * 12, True), ('a' * 40, False)]:
            args = argparse.Namespace(custom_image_id=values, source_revision=revision, use_local_dependencies=local)
            with self.subTest(revision=revision, local=local), patch.object(release, 'run') as mutation, patch.object(release, 'output') as query:
                with self.assertRaises(RuntimeError):
                    release.export_existing(args)
                mutation.assert_not_called()
                query.assert_not_called()

    @unittest.skipIf(sys.version_info < (3, 12), 'Export archive safety requires Python 3.12+')
    def test_export_refuses_dirty_tool_head_without_any_docker_operation(self):
        args = argparse.Namespace(custom_image_id=[role + '=' + identity for role, identity in self._export_ids().items()],
            source_revision='a' * 40, use_local_dependencies=True)
        with patch.object(release, 'output', return_value=' M deploy/shunio/release.py'), patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'clean packaging tool HEAD'):
                release.export_existing(args)
            mutation.assert_not_called()

    @unittest.skipIf(sys.version_info < (3, 12), 'Export archive safety requires Python 3.12+')
    def test_export_separates_runtime_source_from_new_tool_commit_without_build_pull(self):
        identities = self._export_ids()
        destination = self.directory / 'exported-release'
        args = argparse.Namespace(custom_image_id=[role + '=' + identity for role, identity in identities.items()],
            source_revision='a' * 40, use_local_dependencies=True, output=str(destination),
            reuse_frontend_from_revision='b' * 12, reuse_frontend_image_id=identities['frontend'],
            skill_images=None, with_cli=True)
        calls = []
        def image(ref):
            role = ref.split('/')[1].split(':')[0]
            if role.startswith('dependency-'):
                return {'Id':'sha256:dependency', 'Os':'linux', 'Architecture':'amd64'}
            return {'Id': identities[role], 'Os':'linux', 'Architecture':'amd64',
                'Config':{'Labels':{'org.opencontainers.image.revision':('b' if role == 'frontend' else 'a') * 40,
                                   'org.opencontainers.image.version':release.VERSION}}}
        def fake_run(command, **kwargs):
            calls.append(command)
            if command[0] == 'git':
                self.assertEqual(command[-1], 'a' * 40)
                archive = Path(command[command.index('-o') + 1])
                with tarfile.open(archive, 'w') as bundle:
                    for name in ['compose.yml','customer.env.example','release.py','shunio','README.md']:
                        bundle.add(HERE / name, arcname='deploy/shunio/' + name)
                    config = b'source: archived-runtime-commit\n'
                    item = tarfile.TarInfo('config/config.yaml')
                    item.size = len(config)
                    bundle.addfile(item, io.BytesIO(config))
            if command[:3] == ['docker','image','save']:
                synthetic_image_archive(Path(command[command.index('-o') + 1]), command[command.index('-o') + 2:])
            if command[:2] == ['docker','cp']:
                header = bytearray(20)
                header[:6] = b'\x7fELF\x02\x01'
                header[18:20] = (62).to_bytes(2, 'little')
                Path(command[-1]).write_bytes(header)
        dependency = {'Id':'sha256:dependency'}
        with patch.object(release, 'output', side_effect=['','f'*40,'a'*40,'c'*40,'d'*40,'b'*40,'d'*40,'temporary-cli-container']), \
             patch.object(release, 'run', side_effect=fake_run), \
             patch.object(release, 'inspect_image', side_effect=image), \
             patch.object(release, 'dependency_image', return_value=(dependency, 'example@sha256:' + 'f' * 64)) as deps:
            release.export_existing(args)
        self.assertEqual(deps.call_count, 6)
        self.assertTrue(all(call.args[1] is True for call in deps.call_args_list))
        self.assertFalse(any(command[:3] == ['docker','buildx','build'] or command[:2] == ['docker','pull'] for command in calls))
        self.assertIn(['docker','rm','temporary-cli-container'], calls)
        manifest = json.loads((destination / 'manifest.json').read_text())
        self.assertEqual(manifest['source_commit'], 'a' * 40)
        self.assertEqual(manifest['packaging_tool_commit'], 'f' * 40)
        self.assertEqual(manifest['deployment_config_commit'], 'f' * 40)
        self.assertIsNone(manifest['build_options'])
        self.assertIn('no build/download parameters', manifest['export_note'])
        for item in manifest['images']:
            if item['kind'] == 'custom':
                self.assertTrue(item['reused'])
                self.assertEqual(item['source_revision'], ('b' if item['role'] == 'frontend' else 'a') * 40)
        self.assertEqual(manifest['base_image_count'], 10)
        self.assertTrue(all('portable_config_digest' in record for record in manifest['images']))
        self.assertEqual(manifest['skill_image_count'], 0)
        self.assertEqual(manifest['cli_artifact']['platform'], 'linux/amd64')
        self.assertFalse((destination / '.env').exists())
        self.assertEqual((destination / 'config/config.yaml').read_text(), 'source: archived-runtime-commit\n')
        self.assertIn('def export_existing', (destination / 'release.py').read_text())

    def test_package_deployment_files_follow_packaging_head_not_old_runtime_archive(self):
        context = self.directory / 'runtime-archive'
        (context / 'deploy/shunio').mkdir(parents=True)
        (context / 'config').mkdir()
        (context / 'config/config.yaml').write_text('runtime: original-source-config\n')
        tools = self.directory / 'packaging-tools'
        tools.mkdir()
        names = ['compose.yml', 'customer.env.example', 'release.py', 'shunio', 'README.md']
        for name in names:
            (context / 'deploy/shunio' / name).write_text('old-runtime-archive:' + name)
            (tools / name).write_text('new-packaging-head:' + name)
        destination = self.directory / 'deployment-source-test'
        def fake_save(command, **kwargs):
            self.assertEqual(command[:3], ['docker', 'image', 'save'])
            synthetic_image_archive(Path(command[command.index('-o') + 1]), command[command.index('-o') + 2:])
        with patch.object(release, 'run', side_effect=fake_save):
            release.write_release_package(context, destination, [], {}, [], 'a' * 40,
                'test-timestamp', build_options=None, packaging_tool_commit='f' * 40,
                tool_directory=tools)
        for name in names:
            self.assertEqual((destination / name).read_text(), 'new-packaging-head:' + name)
        self.assertEqual((destination / 'config/config.yaml').read_text(), 'runtime: original-source-config\n')
        manifest = json.loads((destination / 'manifest.json').read_text())
        self.assertEqual(manifest['source_commit'], 'a' * 40)
        self.assertEqual(manifest['packaging_tool_commit'], 'f' * 40)
        self.assertEqual(manifest['deployment_config_commit'], 'f' * 40)
        self.assertIsNone(manifest['build_options'])

    def test_portable_config_binds_both_oci_blob_and_legacy_config_paths(self):
        ref = 'shunio/app:version'
        for legacy in [False, True]:
            with self.subTest(legacy=legacy):
                archive = self.directory / ('legacy.tar' if legacy else 'oci.tar')
                expected = synthetic_image_archive(archive, [ref])
                if legacy:
                    synthetic_image_archive(archive, [ref], config_path=expected.removeprefix('sha256:') + '.json')
                records = [{'ref':ref, 'id':'sha256:' + '1' * 64}]
                release.add_portable_config_digests(archive, records)
                self.assertEqual(records[0]['portable_config_digest'], expected)

    def test_portable_archive_rejects_tamper_platform_paths_links_and_ambiguity(self):
        ref = 'shunio/app:version'
        variants = [
            {'config_path':'blobs/sha256/' + '0' * 64},
            {'config':{'os':'linux','architecture':'arm64'}},
            {'config_path':'../' + '0' * 64 + '.json'},
            {'member_type':tarfile.SYMTYPE},
            {'repeat_config':True},
            {'duplicate_tags':True},
        ]
        for index, options in enumerate(variants):
            with self.subTest(options=options):
                archive = self.directory / f'bad-{index}.tar'
                synthetic_image_archive(archive, [ref], **options)
                records = [{'ref':ref, 'id':'source-id'}]
                with self.assertRaises(RuntimeError):
                    release.add_portable_config_digests(archive, records)
                self.assertNotIn('portable_config_digest', records[0])
        archive = self.directory / 'bounded.tar'
        synthetic_image_archive(archive, [ref])
        with patch.object(release, 'MAX_IMAGE_CONFIG_BYTES', 16):
            with self.assertRaisesRegex(RuntimeError, 'bounded regular'):
                release.add_portable_config_digests(archive, [{'ref':ref}])

    def test_manifest_allows_original_index_or_verified_classic_config_id_only(self):
        ref = 'shunio/app:version'
        portable = synthetic_image_archive(self.directory / 'portable.tar', [ref])
        record = {'ref':ref,'id':'sha256:' + '1' * 64, 'portable_config_digest':portable}
        manifest = {'project':release.PROJECT,'platform':'linux/amd64','images':[record]}
        (self.directory / 'manifest.json').write_text(json.dumps(manifest))
        for identity in [record['id'], portable]:
            with self.subTest(identity=identity), patch.object(release, 'inspect_image', return_value={'Id':identity}):
                release.manifest_images(self.directory)
        with patch.object(release, 'inspect_image', return_value={'Id':'sha256:' + '3' * 64}):
            with self.assertRaisesRegex(RuntimeError, 'does not match'):
                release.manifest_images(self.directory)
        del record['portable_config_digest']
        (self.directory / 'manifest.json').write_text(json.dumps(manifest))
        with patch.object(release, 'inspect_image', return_value={'Id':record['id']}):
            release.manifest_images(self.directory)
        with patch.object(release, 'inspect_image', return_value={'Id':portable}):
            with self.assertRaisesRegex(RuntimeError, 'does not match'):
                release.manifest_images(self.directory)

    def test_runtime_content_changes_cannot_pass_portable_classic_identity(self):
        base = {'os':'linux','architecture':'amd64', 'config':{'Cmd':['run'], 'Env':['A=1','B=2'],
                    'Labels':{'revision':'trusted'}},
                'rootfs':{'type':'layers','diff_ids':['sha256:' + 'a' * 64]}}
        original = 'sha256:' + hashlib.sha256(json.dumps(base, sort_keys=True).encode()).hexdigest()
        manifest = {'project':release.PROJECT,'platform':'linux/amd64',
            'images':[{'ref':'shunio/app:version','id':'sha256:' + '1' * 64,'portable_config_digest':original}]}
        (self.directory / 'manifest.json').write_text(json.dumps(manifest))
        for change in ['rootfs','cmd','env-order','labels']:
            altered = copy.deepcopy(base)
            if change == 'rootfs': altered['rootfs']['diff_ids'].append('sha256:' + 'b' * 64)
            if change == 'cmd': altered['config']['Cmd'] = ['different']
            if change == 'env-order': altered['config']['Env'].reverse()
            if change == 'labels': altered['config']['Labels']['revision'] = 'different'
            identity = 'sha256:' + hashlib.sha256(json.dumps(altered, sort_keys=True).encode()).hexdigest()
            with self.subTest(change=change), patch.object(release, 'inspect_image', return_value={'Id':identity}):
                with self.assertRaisesRegex(RuntimeError, 'does not match'):
                    release.manifest_images(self.directory)

    def test_save_requires_explicit_amd64_platform_and_never_falls_back(self):
        dest = self.directory / 'unsupported-save'
        error = release.subprocess.CalledProcessError(1, ['docker','image','save'])
        with patch.object(release, 'run', side_effect=error) as command:
            with self.assertRaisesRegex(RuntimeError, 'API 1.48'):
                release.write_release_package(self.directory, dest, [], {}, [], 'a' * 40,
                    'timestamp', build_options=None, tool_directory=HERE)
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0][:5], ['docker','image','save','--platform','linux/amd64'])
            self.assertFalse((dest / 'manifest.json').exists())

    def test_packaging_rechecks_exact_source_store_id_before_any_save(self):
        dest = self.directory / 'must-not-exist'
        with patch.object(release, 'inspect_image', return_value={'Id':'changed'}), patch.object(release, 'run') as mutation:
            with self.assertRaisesRegex(RuntimeError, 'changed before packaging'):
                release.write_release_package(self.directory, dest, [{'ref':'shunio/app:version','id':'original'}],
                    {}, [], 'a' * 40, 'timestamp', build_options=None)
            mutation.assert_not_called()
            self.assertFalse(dest.exists())

    def test_apt_mirror_uses_same_no_credentials_host_validation(self):
        for invalid in ['http://mirrors.example', 'user:secret@mirrors.example', 'mirrors.example/debian']:
            with self.subTest(host=invalid), self.assertRaisesRegex(RuntimeError, '--apt-mirror'):
                release.validate_registry_host(invalid, '--apt-mirror')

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
