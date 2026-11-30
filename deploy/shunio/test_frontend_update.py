"""Offline frontend-update safety tests; no Docker daemon operations."""
import argparse
import copy
import hashlib
import importlib.util
import io
import json
import shutil
import tempfile
import tarfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('frontend_update', HERE / 'build-frontend-update.py')
update = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(update)

OLD_REF = 'shunio/frontend:hqcw1127-v1.0.0'
NEW_REF = 'shunio/frontend:hqcw1130-v1.0.0'
SOURCE = 'b' * 40
IMAGE_ID = 'sha256:' + 'e' * 64
SECRET = 'DO_NOT_EXPORT_REAL_CUSTOMER_SECRET'


def make_archive(destination, refs):
    config = json.dumps({'os': 'linux', 'architecture': 'amd64', 'config': {},
                         'rootfs': {'type': 'layers', 'diff_ids': []}}).encode()
    config_digest = hashlib.sha256(config).hexdigest()
    name = 'blobs/sha256/' + config_digest
    manifest = json.dumps([{'Config': name, 'RepoTags': list(refs), 'Layers': []}]).encode()
    with tarfile.open(destination, 'w') as archive:
        for filename, content in [('manifest.json', manifest), (name, config)]:
            member = tarfile.TarInfo(filename)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return 'sha256:' + config_digest


def add_oci_index(destination, config_digest, *, wrong_config=False, wrong_hash=False,
                  wrong_size=False, architecture='amd64', include_platform=True):
    media_type = 'application/vnd.oci.image.manifest.v1+json'
    with tarfile.open(destination) as archive:
        config_size = archive.getmember('blobs/sha256/' + config_digest.removeprefix('sha256:')).size
    manifest = json.dumps({'schemaVersion': 2, 'mediaType': media_type,
                           'config': {'digest': 'sha256:' + '0' * 64 if wrong_config else config_digest,
                                      'size': config_size},
                           'layers': []}).encode()
    manifest_digest = '0' * 64 if wrong_hash else hashlib.sha256(manifest).hexdigest()
    index = json.dumps({'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.index.v1+json',
                        'manifests': [{'mediaType': media_type, 'digest': 'sha256:' + manifest_digest,
                                       'size': len(manifest) + int(wrong_size),
                                       'platform': {'os': 'linux', 'architecture': architecture}}]}).encode()
    if not include_platform:
        parsed = json.loads(index)
        parsed['manifests'][0].pop('platform')
        index = json.dumps(parsed).encode()
    with tarfile.open(destination, 'a') as archive:
        for filename, content in [('index.json', index), ('blobs/sha256/' + manifest_digest, manifest)]:
            member = tarfile.TarInfo(filename)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return 'sha256:' + manifest_digest


def checksums(path):
    return dict((name, digest) for digest, name in
                (line.split('  ', 1) for line in path.read_text().splitlines()))


class FrontendUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.baseline = self.directory / 'baseline'
        self.baseline.mkdir()
        for name in update.PUBLIC_FILES:
            target = self.baseline / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('public baseline fixture: ' + name + '\n')
        self.compose = (
            'name: shunio-hqcw1127\nservices:\n  frontend:\n'
            '    image: shunio/frontend:${SHUNIO_VERSION:-hqcw1127-v1.0.0}\n'
            '    ports:\n      - "${FRONTEND_PORT:-80}:80"\n'
            '  app:\n    image: shunio/app:${SHUNIO_VERSION:-hqcw1127-v1.0.0}\n'
            'volumes:\n  postgres-data:\n')
        (self.baseline / 'compose.yml').write_text(self.compose)
        roles = ['frontend', 'app', 'docreader', 'sandbox', *update.release.DEPENDENCIES]
        records = []
        for role in roles:
            ref = f'shunio/{role}:hqcw1127-v1.0.0'
            records.append({'kind': 'custom' if role in roles[:4] else 'dependency',
                            'role': role, 'ref': ref,
                            'id': 'sha256:' + hashlib.sha256(role.encode()).hexdigest(),
                            'source_revision': 'a' * 40,
                            'portable_config_digest': 'sha256:' + 'f' * 64})
        self.manifest = {'version': update.release.VERSION, 'project': update.release.PROJECT,
                         'platform': 'linux/amd64', 'source_commit': 'a' * 40,
                         'base_image_count': 10, 'skill_image_count': 0,
                         'build_options': {'baseline_only': True},
                         'packaging_tool_commit': 'a' * 40,
                         'images': records}
        update.write_json(self.baseline / 'manifest.json', self.manifest)
        self.rehash()
        self.image = {'Id': IMAGE_ID, 'Os': 'linux', 'Architecture': 'amd64', 'Config': {'Labels': {
            'org.opencontainers.image.revision': SOURCE,
            'org.opencontainers.image.version': 'hqcw1130-v1.0.0',
            'io.shunio.frontend.runtime-build-args': '{}',
        }}}
        self.metadata = {'source_commit': SOURCE, 'source_tree_hash': 'c' * 40,
                         'packaging_source_commit': 'd' * 40,
                         'changed_paths': ['frontend/index.html', 'deploy/shunio/FRONTEND-UPDATE.md']}
        self.args = argparse.Namespace(baseline=str(self.baseline), output=str(self.directory / 'patch'),
                                       source_revision=SOURCE, image_ref=NEW_REF, image_id=IMAGE_ID,
                                       npm_registry='https://registry.npmmirror.com', dockerhub_mirror=None)

    def tearDown(self):
        self.temp.cleanup()

    def rehash(self):
        update.write_checksums(self.baseline / 'SHA256SUMS',
                               {name: update.release.digest(self.baseline / name)
                                for name in update.PUBLIC_FILES})

    def export(self, archive_refs=None, docker_failure=None, oci=False):
        commands = []

        def fake_save(command, **kwargs):
            commands.append(command)
            self.assertEqual(command[:4], ['docker', 'image', 'save', '-o'])
            self.assertEqual(command[-1], NEW_REF)
            self.assertEqual(command[5:7], ['--platform', 'linux/amd64'])
            if docker_failure:
                raise docker_failure
            config_digest = make_archive(command[4], archive_refs or [NEW_REF])
            if oci:
                add_oci_index(command[4], config_digest)

        with patch.object(update, 'source_metadata', return_value=(self.metadata, b'committed update manual\n')), \
                patch.object(update.release, 'inspect_image', return_value=self.image), \
                patch.object(update.release, 'run', side_effect=fake_save):
            update.build_package(self.args)
        return commands

    def test_exports_one_image_with_cumulative_manifest_and_distinct_checksums(self):
        original = copy.deepcopy(self.manifest)
        commands = self.export()
        destination = Path(self.args.output)
        self.assertEqual(len(commands), 1)
        self.assertEqual({item.name for item in destination.iterdir()}, {
            'images.tar', 'compose.yml', 'manifest.json', 'images.lock.env',
            'SHA256SUMS', 'PATCH_SHA256SUMS', 'patch-manifest.json', 'README.md'})
        result = json.loads((destination / 'manifest.json').read_text())
        self.assertEqual(result['images'][1:], original['images'][1:])
        for key in ('source_commit', 'version', 'packaging_tool_commit', 'build_options'):
            self.assertEqual(result[key], original[key])
        self.assertEqual(result['images'][0]['ref'], NEW_REF)
        self.assertEqual(result['images'][0]['source_revision'], SOURCE)
        self.assertEqual(result['images'][0]['source_image_id'], IMAGE_ID)
        self.assertRegex(result['images'][0]['portable_config_digest'], r'^sha256:[a-f0-9]{64}$')
        self.assertEqual(result['packaging_source_commit'], 'd' * 40)
        self.assertIn('inherited base release', result['export_note'])
        self.assertEqual(json.loads((self.baseline / 'manifest.json').read_text()), original)
        expected_compose = self.compose.replace(
            'shunio/frontend:${SHUNIO_VERSION:-hqcw1127-v1.0.0}', NEW_REF)
        self.assertEqual((destination / 'compose.yml').read_text(), expected_compose)
        self.assertEqual((destination / 'images.lock.env').read_bytes(),
                         (self.baseline / 'images.lock.env').read_bytes())
        active = checksums(destination / 'SHA256SUMS')
        patch_hashes = checksums(destination / 'PATCH_SHA256SUMS')
        self.assertIn('release.py', active)
        self.assertNotIn('release.py', patch_hashes)
        self.assertNotIn('patch-manifest.json', active)
        self.assertIn('patch-manifest.json', patch_hashes)
        self.assertIn('SHA256SUMS', patch_hashes)
        self.assertNotEqual(active['README.md'], patch_hashes['README.md'])
        for name, wanted in patch_hashes.items():
            self.assertEqual(update.release.digest(destination / name), wanted)
        patch_manifest = json.loads((destination / 'patch-manifest.json').read_text())
        self.assertEqual(patch_manifest['payload_image_count'], 1)
        self.assertEqual(len(patch_manifest['required_existing_images']), 9)
        self.assertEqual(patch_manifest['baseline_files']['manifest.json'],
                         update.release.digest(self.baseline / 'manifest.json'))

    def test_does_not_read_or_export_unlisted_environment_or_runtime_files(self):
        (self.baseline / '.env').write_text(SECRET)
        (self.baseline / '.env.example').write_text(SECRET)
        (self.baseline / 'config/runtime.yaml').write_text(SECRET)
        original_read = Path.read_bytes

        def guarded_read(path):
            if path.name in {'.env', '.env.example', 'runtime.yaml'}:
                self.fail('Attempted to read a private/unlisted file')
            return original_read(path)

        with patch.object(Path, 'read_bytes', guarded_read):
            self.export()
        destination = Path(self.args.output)
        for target in destination.iterdir():
            self.assertNotIn(SECRET.encode(), target.read_bytes())

    def test_five_file_apply_and_rollback_keep_customer_settings_and_verify(self):
        self.export()
        active = self.directory / 'active'
        backup = self.directory / 'backup'
        shutil.copytree(self.baseline, active)
        backup.mkdir()
        (active / '.env').write_text('SHUNIO_VERSION=hqcw1127-v1.0.0\nKEY=' + SECRET)
        (active / 'config/runtime.yaml').write_text('customer: ' + SECRET)
        settings = {name: (active / name).read_bytes()
                    for name in ('.env', 'config/runtime.yaml')}
        for name in update.INSTALL_FILES:
            shutil.copy2(active / name, backup / name)
            shutil.copy2(Path(self.args.output) / name, active / name)
        update.release.verify(active)
        updated = json.loads((active / 'manifest.json').read_text())
        self.assertEqual(updated['images'][0]['ref'], NEW_REF)
        for name in update.INSTALL_FILES:
            shutil.copy2(backup / name, active / name)
        update.release.verify(active)
        self.assertEqual(json.loads((active / 'manifest.json').read_text()), self.manifest)
        for name, expected in settings.items():
            self.assertEqual((active / name).read_bytes(), expected)

    def test_rejects_baseline_checksum_drift_before_docker(self):
        (self.baseline / 'compose.yml').write_text('changed现场配置\n')
        with patch.object(update.release, 'inspect_image') as inspect, \
                self.assertRaisesRegex(RuntimeError, 'Baseline checksum mismatch'):
            update.build_package(self.args)
        inspect.assert_not_called()
        self.assertFalse(Path(self.args.output).exists())

    def test_rejects_private_escape_duplicate_and_symlink_checksum_paths(self):
        for name in ['.env', 'config/runtime.yaml', '../private', '/etc/passwd']:
            with self.subTest(name=name):
                (self.baseline / 'SHA256SUMS').write_text('a' * 64 + '  ' + name + '\n')
                with self.assertRaisesRegex(RuntimeError, 'Unexpected/non-public'):
                    update.baseline_inventory(self.baseline)
        self.rehash()
        text = (self.baseline / 'SHA256SUMS').read_text()
        (self.baseline / 'SHA256SUMS').write_text(text + text.splitlines(keepends=True)[0])
        with self.assertRaisesRegex(RuntimeError, 'duplicate'):
            update.baseline_inventory(self.baseline)
        self.rehash()
        target = self.baseline / 'compose.yml'
        target.unlink()
        target.symlink_to(self.baseline / 'README.md')
        with self.assertRaisesRegex(RuntimeError, 'symlinked'):
            update.baseline_inventory(self.baseline)

    def test_requires_complete_baseline_inventory_and_exact_ten_image_roles(self):
        inventory = checksums(self.baseline / 'SHA256SUMS')
        inventory.pop('release.py')
        update.write_checksums(self.baseline / 'SHA256SUMS', inventory)
        with self.assertRaisesRegex(RuntimeError, 'complete required'):
            update.read_baseline(self.baseline)
        self.manifest['images'][1]['role'] = 'unreviewed-backend'
        update.write_json(self.baseline / 'manifest.json', self.manifest)
        self.rehash()
        with self.assertRaisesRegex(RuntimeError, 'roles'):
            update.read_baseline(self.baseline)

    def test_rejects_existing_or_source_or_baseline_output_directory(self):
        for destination in [self.baseline, self.baseline / 'new', HERE / 'new']:
            self.args.output = str(destination)
            with self.subTest(destination=destination), self.assertRaisesRegex(RuntimeError, 'Output must be'):
                update.build_package(self.args)

    def test_image_identity_arch_revision_version_and_runtime_arguments_are_required(self):
        cases = [
            ('identity', lambda image: image.update(Id='sha256:' + '0' * 64)),
            ('architecture', lambda image: image.update(Architecture='arm64')),
            ('os', lambda image: image.update(Os='windows')),
            ('revision', lambda image: image['Config']['Labels'].update({'org.opencontainers.image.revision': '0' * 40})),
            ('version', lambda image: image['Config']['Labels'].update({'org.opencontainers.image.version': 'wrong'})),
            ('runtime', lambda image: image['Config']['Labels'].update({'io.shunio.frontend.runtime-build-args': '{"VITE_BASE_PATH":"/other"}'})),
            ('missing runtime', lambda image: image['Config']['Labels'].pop('io.shunio.frontend.runtime-build-args')),
        ]
        for name, mutate in cases:
            image = copy.deepcopy(self.image)
            mutate(image)
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                update.validate_frontend(image, NEW_REF, IMAGE_ID, SOURCE, OLD_REF)
        update.validate_frontend(self.image, NEW_REF, IMAGE_ID, SOURCE, OLD_REF)

    def test_old_or_unversioned_or_wrong_repository_tag_is_rejected(self):
        for ref in [OLD_REF, 'shunio/frontend', 'shunio/frontend:latest', 'shunio/frontend:main',
                    'shunio/app:hqcw1130-v1.0.0', NEW_REF + '@sha256:abc']:
            with self.subTest(ref=ref), self.assertRaises(RuntimeError):
                update.validate_frontend(self.image, ref, IMAGE_ID, SOURCE, OLD_REF)

    def test_compose_change_is_limited_to_one_frontend_image_line(self):
        result = update.replace_frontend_image(self.compose, OLD_REF, NEW_REF, update.release.VERSION)
        before = self.compose.splitlines()
        after = result.splitlines()
        self.assertEqual(sum(left != right for left, right in zip(before, after)), 1)
        for text in [self.compose + '  frontend:\n    image: unwanted\n',
                     self.compose.replace('    ports:', '    image: extra\n    ports:'),
                     self.compose.replace('shunio/frontend:${SHUNIO_VERSION:-hqcw1127-v1.0.0}', 'unreviewed/frontend:latest')]:
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                update.replace_frontend_image(text, OLD_REF, NEW_REF, update.release.VERSION)

    def test_backend_or_global_env_committed_changes_are_rejected(self):
        update.validate_changed_paths(['frontend/index.html', 'deploy/shunio/release.py'])
        for name in ['internal/server.go', '.env.example', 'config/config.yaml', 'docker/Dockerfile.app']:
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'Frontend-only'):
                update.validate_changed_paths(['frontend/index.html', name])

    def test_source_metadata_reads_committed_manual_and_requires_committed_tools(self):
        commands = []
        specifications = []

        def fake_git_text(root, *args):
            commands.append(args)
            if args[0] == 'diff':
                return 'frontend/index.html\0deploy/shunio/FRONTEND-UPDATE.md\0'
            if args[-1] == 'HEAD':
                return 'd' * 40
            if args[-1] == SOURCE + ':frontend':
                return 'c' * 40
            return SOURCE

        def fake_git_bytes(root, specification):
            specifications.append(specification)
            if specification.endswith(update.SOURCE_MANUAL):
                return b'committed manual'
            return (HERE / specification.rsplit('/', 1)[1]).read_bytes()

        with patch.object(update, 'git_text', side_effect=fake_git_text), \
                patch.object(update, 'git_bytes', side_effect=fake_git_bytes):
            metadata, manual = update.source_metadata(HERE.parents[1], SOURCE, 'a' * 40)
        self.assertEqual(manual, b'committed manual')
        self.assertEqual(metadata['source_commit'], SOURCE)
        self.assertIn(('--no-renames'), next(args for args in commands if args[0] == 'diff'))
        self.assertIn(f'{SOURCE}:{update.SOURCE_MANUAL}', specifications)
        with patch.object(update, 'git_text', side_effect=fake_git_text), \
                patch.object(update, 'git_bytes', return_value=b'uncommitted tools differ'), \
                self.assertRaisesRegex(RuntimeError, 'Commit the packaging tool'):
            update.source_metadata(HERE.parents[1], SOURCE, 'a' * 40)

    def test_rejects_extra_archive_tags_and_cleans_only_its_partial_directory(self):
        sentinel = self.directory / 'unrelated.keep'
        sentinel.write_text('keep me')
        with self.assertRaisesRegex(RuntimeError, 'exactly the new frontend tag'):
            self.export(archive_refs=[NEW_REF, OLD_REF])
        self.assertEqual(sentinel.read_text(), 'keep me')
        self.assertFalse(Path(self.args.output).exists())
        self.assertEqual(list(self.directory.glob('patch.partial-*')), [])

    def test_failed_save_does_not_leave_a_release_or_touch_baseline(self):
        old = (self.baseline / 'SHA256SUMS').read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'simulated save error'):
            self.export(docker_failure=RuntimeError('simulated save error'))
        self.assertEqual((self.baseline / 'SHA256SUMS').read_bytes(), old)
        self.assertFalse(Path(self.args.output).exists())
        self.assertEqual(list(self.directory.glob('patch.partial-*')), [])

    def test_rejects_additional_untagged_runtime_configs(self):
        archive_path = self.directory / 'extra-platform.tar'
        content = json.dumps([
            {'Config': 'amd64.json', 'RepoTags': [NEW_REF], 'Layers': []},
            {'Config': 'arm64.json', 'RepoTags': None, 'Layers': []},
        ]).encode()
        with tarfile.open(archive_path, 'w') as archive:
            entry = tarfile.TarInfo('manifest.json')
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
        with self.assertRaisesRegex(RuntimeError, 'one runtime config only'):
            update.assert_single_image_archive(archive_path, NEW_REF)

    def test_records_loaded_oci_manifest_id_and_preserves_build_index_identity(self):
        self.export(oci=True)
        destination = Path(self.args.output)
        manifest = json.loads((destination / 'manifest.json').read_text())
        frontend = manifest['images'][0]
        self.assertEqual(frontend['source_image_id'], IMAGE_ID)
        self.assertNotEqual(frontend['id'], IMAGE_ID)
        self.assertNotEqual(frontend['id'], frontend['portable_config_digest'])
        self.assertEqual(frontend['id'], update.saved_runtime_identity(
            destination / 'images.tar', frontend['portable_config_digest']))

    def test_saved_oci_identity_checks_hash_size_platform_and_config_binding(self):
        cases = [({}, True), ({'include_platform': False}, True),
                 ({'wrong_config': True}, False), ({'wrong_hash': True}, False),
                 ({'wrong_size': True}, False), ({'architecture': 'arm64'}, False)]
        for index, (options, valid) in enumerate(cases):
            archive = self.directory / f'oci-{index}.tar'
            portable = make_archive(archive, [NEW_REF])
            identity = add_oci_index(archive, portable, **options)
            if valid:
                self.assertEqual(update.saved_runtime_identity(archive, portable), identity)
            else:
                with self.subTest(options=options), self.assertRaises(RuntimeError):
                    update.saved_runtime_identity(archive, portable)


if __name__ == '__main__':
    unittest.main()
