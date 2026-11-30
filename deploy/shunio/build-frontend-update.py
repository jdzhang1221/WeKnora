#!/usr/bin/env python3
"""Export one verified frontend image as a cumulative customer update.

Publisher tool, not a customer-side installer. Uses only committed source and
the verified public-file inventory from an existing full release. Never builds,
pulls, retags, stops containers, or reads customer/developer environment files.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import re
import shutil
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('shunio_release', HERE / 'release.py')
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)

PUBLIC_FILES = frozenset({
    'README.md', 'bin/shunio-linux-amd64', 'compose.yml', 'config/config.yaml',
    'customer.env.example', 'extra-skill-images.txt', 'images.lock.env',
    'images.tar', 'manifest.json', 'release.py', 'shunio',
})
REQUIRED_FILES = PUBLIC_FILES - {'bin/shunio-linux-amd64'}
INSTALL_FILES = ('compose.yml', 'manifest.json', 'images.lock.env', 'SHA256SUMS', 'images.tar')
SOURCE_MANUAL = 'deploy/shunio/FRONTEND-UPDATE.md'
SHA = re.compile(r'[a-f0-9]{64}')
IDENTITY = re.compile(r'sha256:[a-f0-9]{64}')
COMMIT = re.compile(r'[a-f0-9]{40}')
FRONTEND_REF = re.compile(r'shunio/frontend:([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})')


def fail(message):
    raise RuntimeError(message)


def public_file(directory, name):
    """Accept a fixed public inventory, never arbitrary paths from a manifest."""
    if name not in PUBLIC_FILES and name != 'SHA256SUMS':
        fail(f'Unexpected/non-public baseline checksum path: {name}')
    target = directory / name
    if (not target.resolve().is_relative_to(directory)
            or any(parent.is_symlink() for parent in (target, *target.parents)
                   if parent != directory and parent.is_relative_to(directory))
            or not target.is_file()):
        fail(f'Missing, symlinked or unsafe baseline file: {name}')
    return target


def baseline_inventory(directory):
    directory = Path(directory).resolve()
    inventory = {}
    checksum_file = public_file(directory, 'SHA256SUMS')
    for line in checksum_file.read_text().splitlines():
        wanted, separator, name = line.partition('  ')
        if not separator or not SHA.fullmatch(wanted) or name in inventory:
            fail('Malformed or duplicate baseline checksum entry')
        target = public_file(directory, name)
        if release.digest(target) != wanted:
            fail(f'Baseline checksum mismatch: {name}')
        inventory[name] = wanted
    if not REQUIRED_FILES.issubset(inventory):
        fail('Baseline does not contain the complete required public-file inventory')
    # Explicit allowlisting above is deliberately stricter than recursive scan.
    return inventory


def read_baseline(directory):
    inventory = baseline_inventory(directory)
    manifest = json.loads((directory / 'manifest.json').read_text())
    if (manifest.get('project') != release.PROJECT
            or manifest.get('version') != release.VERSION
            or manifest.get('platform') != 'linux/amd64'
            or manifest.get('base_image_count') != 10
            or manifest.get('skill_image_count') != 0):
        fail('Expected the hqcw1127 full baseline: 10 base images, no skill-image extras')
    records = manifest.get('images')
    if not isinstance(records, list) or len(records) != 10:
        fail('Baseline must record exactly 10 runtime images')
    expected = {'frontend', 'app', 'docreader', 'sandbox', *release.DEPENDENCIES}
    if {item.get('role') for item in records} != expected:
        fail('Baseline image roles differ from the supported customer stack')
    refs = [item.get('ref') for item in records]
    if (any(not isinstance(ref, str) for ref in refs) or len(set(refs)) != 10
            or any(not IDENTITY.fullmatch(item.get('id', '')) for item in records)):
        fail('Baseline image references/identities are invalid or duplicated')
    if not COMMIT.fullmatch(manifest.get('source_commit', '')):
        fail('Baseline has no exact source commit')
    frontend = next(item for item in records if item['role'] == 'frontend')
    if frontend['ref'] != f'shunio/frontend:{release.VERSION}':
        fail('Unsupported baseline frontend reference')
    return inventory, manifest, frontend


def replace_frontend_image(text, old_ref, new_ref, baseline_version):
    """Replace exactly the image line inside the single frontend service."""
    lines = text.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if line.rstrip('\r\n') == '  frontend:']
    if len(starts) != 1:
        fail('Expected exactly one canonical frontend service in baseline compose')
    start = starts[0] + 1
    end = next((index for index in range(start, len(lines))
                if re.match(r'^  [A-Za-z0-9_-]+:', lines[index])), len(lines))
    images = [index for index in range(start, end) if re.match(r'^    image:', lines[index])]
    if len(images) != 1:
        fail('Expected exactly one frontend image line')
    index = images[0]
    line = lines[index]
    value = line.rstrip('\r\n').removeprefix('    image: ')
    accepted = {old_ref, f'shunio/frontend:${{SHUNIO_VERSION:-{baseline_version}}}'}
    if value not in accepted:
        fail('Baseline frontend image does not match its manifest/shared version')
    ending = line[len(line.rstrip('\r\n')):]
    lines[index] = f'    image: {new_ref}{ending}'
    return ''.join(lines)


def git_text(root, *args):
    return release.output(['git', '-C', root, *args])


def git_bytes(root, specification):
    # Bytes are important for committed README and tool equality checks.
    return release.run(['git', '-C', root, 'show', specification], stdout=-1).stdout


def validate_changed_paths(paths):
    if any(not (name.startswith('frontend/') or name.startswith('deploy/shunio/')) for name in paths):
        fail('Frontend-only update rejected: committed changes outside frontend/ and deploy/shunio/')


def source_metadata(root, requested, baseline_commit):
    if not COMMIT.fullmatch(requested):
        fail('--source-revision requires the complete lowercase 40-character commit SHA')
    resolved = git_text(root, 'rev-parse', '--verify', requested + '^{commit}')
    if resolved != requested:
        fail('Source revision did not resolve to the exact requested commit')
    # Disable rename folding so moving a backend file into frontend/ cannot
    # conceal the corresponding backend deletion from the scope check.
    changes = [name for name in git_text(root, 'diff', '--name-only', '--no-renames', '-z',
                                        baseline_commit, resolved).split('\0') if name]
    validate_changed_paths(changes)
    frontend_tree = git_text(root, 'rev-parse', resolved + ':frontend')
    manual = git_bytes(root, f'{resolved}:{SOURCE_MANUAL}')
    if not manual:
        fail('Committed frontend update manual is missing/empty')
    packaging_commit = git_text(root, 'rev-parse', 'HEAD')
    # Do not claim committed packaging provenance when running edited tools.
    for name in ('build-frontend-update.py', 'release.py'):
        committed = git_bytes(root, f'{packaging_commit}:deploy/shunio/{name}')
        if committed != (HERE / name).read_bytes():
            fail(f'Commit the packaging tool before exporting: {name}')
    return {'source_commit': resolved, 'source_tree_hash': frontend_tree,
            'packaging_source_commit': packaging_commit, 'changed_paths': changes}, manual


def validate_frontend(image, ref, identity, source_commit, old_ref):
    match = FRONTEND_REF.fullmatch(ref)
    if not match or ref == old_ref or match.group(1).lower() in {'latest', 'main', 'master', 'dev'}:
        fail('Use a new explicit shunio/frontend tag; never overwrite the baseline tag')
    if not IDENTITY.fullmatch(identity):
        fail('--image-id requires the complete sha256 Image ID')
    if image.get('Os') != 'linux' or image.get('Architecture') != 'amd64':
        fail('New frontend image must be linux/amd64')
    if image.get('Id') != identity:
        fail('New frontend image does not match the explicitly trusted Image ID')
    labels = image.get('Config', {}).get('Labels') or {}
    if labels.get('org.opencontainers.image.revision') != source_commit:
        fail('Frontend OCI revision label differs from the committed source revision')
    if labels.get('org.opencontainers.image.version') != match.group(1):
        fail('Frontend OCI version label differs from its new image tag')
    try:
        runtime_args = json.loads(labels['io.shunio.frontend.runtime-build-args'])
    except (KeyError, ValueError, TypeError):
        fail('Frontend runtime-build-args provenance is missing/invalid')
    if runtime_args != {}:
        fail('This frontend update supports only the baseline default runtime build arguments')


def assert_single_image_archive(archive_path, ref):
    with tarfile.open(archive_path, 'r:') as archive:
        members = [member for member in archive.getmembers() if member.name == 'manifest.json']
        if len(members) != 1 or not members[0].isreg() or members[0].size > 16 * 1024 * 1024:
            fail('Invalid/ambiguous Docker archive manifest')
        with archive.extractfile(members[0]) as stream:
            entries = json.load(stream)
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        fail('Invalid Docker archive manifest entries')
    if len(entries) != 1:
        fail('Incremental archive must contain one runtime config only; export exactly linux/amd64')
    tags = []
    for entry in entries:
        values = entry.get('RepoTags') or []
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            fail('Invalid archive RepoTags')
        tags.extend(values)
    if tags != [ref]:
        fail('Incremental archive must contain exactly the new frontend tag and no other runtime tags')


def saved_runtime_identity(archive_path, portable_config_digest):
    """Bind Docker/containerd's loaded manifest ID to the verified config.

    A buildx image ID can identify an index containing attestations. A platform
    export removes that index, and containerd then reports the image manifest
    digest after load. Classic Docker reports the already verified config ID.
    """
    with tarfile.open(archive_path, 'r:') as archive:
        members = {}
        for member in archive.getmembers():
            members.setdefault(member.name, []).append(member)

        def read_json(name):
            candidates = members.get(name, [])
            if (len(candidates) != 1 or not candidates[0].isreg()
                    or candidates[0].size < 0 or candidates[0].size > 16 * 1024 * 1024):
                fail('Invalid/ambiguous saved OCI metadata: ' + name)
            with archive.extractfile(candidates[0]) as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) != candidates[0].size:
                fail('Saved OCI metadata size mismatch: ' + name)
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        fail('Duplicate JSON key in saved OCI metadata')
                    result[key] = value
                return result
            return json.loads(raw, object_pairs_hook=unique_object), raw

        if 'index.json' not in members:
            return portable_config_digest
        index, _ = read_json('index.json')
        if not isinstance(index, dict) or index.get('schemaVersion') != 2:
            fail('Invalid saved OCI index')
        descriptors = index.get('manifests')
        if not isinstance(descriptors, list) or len(descriptors) != 1 or not isinstance(descriptors[0], dict):
            fail('Saved OCI index must select one linux/amd64 runtime manifest')
        descriptor = descriptors[0]
        allowed_types = {'application/vnd.oci.image.manifest.v1+json',
                         'application/vnd.docker.distribution.manifest.v2+json'}
        identity = descriptor.get('digest', '')
        selected_platform = descriptor.get('platform')
        if (descriptor.get('mediaType') not in allowed_types or not IDENTITY.fullmatch(identity)
                or (selected_platform is not None and (
                    not isinstance(selected_platform, dict)
                    or selected_platform.get('os') != 'linux' or selected_platform.get('architecture') != 'amd64'))):
            fail('Saved OCI descriptor is not one linux/amd64 image manifest')
        manifest, raw = read_json('blobs/sha256/' + identity.removeprefix('sha256:'))
        if hashlib.sha256(raw).hexdigest() != identity.removeprefix('sha256:') or descriptor.get('size') != len(raw):
            fail('Saved OCI manifest content digest/size mismatch')
        if (not isinstance(manifest, dict) or manifest.get('schemaVersion') != 2
                or manifest.get('mediaType') not in allowed_types
                or not isinstance(manifest.get('config'), dict)
                or manifest['config'].get('digest') != portable_config_digest):
            fail('Saved OCI image manifest is not bound to the verified frontend config')
        config, config_raw = read_json('blobs/sha256/' + portable_config_digest.removeprefix('sha256:'))
        if (hashlib.sha256(config_raw).hexdigest() != portable_config_digest.removeprefix('sha256:')
                or manifest['config'].get('size') != len(config_raw)
                or not isinstance(config, dict) or config.get('os') != 'linux'
                or config.get('architecture') != 'amd64'):
            fail('Saved OCI config size/digest/platform differs from the verified frontend')
        legacy, _ = read_json('manifest.json')
        layers = manifest.get('layers')
        if (not isinstance(layers, list) or any(not isinstance(layer, dict)
                or not IDENTITY.fullmatch(layer.get('digest', '')) for layer in layers)
                or not isinstance(legacy, list) or len(legacy) != 1
                or legacy[0].get('Layers') != ['blobs/sha256/' + layer['digest'].removeprefix('sha256:') for layer in layers]):
            fail('Saved OCI and legacy runtime layer lists differ')
        return identity


def cumulative_manifest(baseline, frontend_record, update):
    result = copy.deepcopy(baseline)
    result['images'] = [copy.deepcopy(frontend_record) if item['role'] == 'frontend'
                        else copy.deepcopy(item) for item in baseline['images']]
    result['frontend_update'] = copy.deepcopy(update)
    result['packaging_source_commit'] = update['packaging_source_commit']
    result['baseline_export_note'] = baseline.get('export_note')
    result['export_note'] = (
        'Cumulative frontend-only update, not a full image archive. Top-level version, '
        'source_commit, packaging_tool_commit, deployment_config_commit and build_options '
        'describe the inherited base release and its unchanged tools/runtime. '
        'The frontend image has its own source_revision/source_tree_hash. '
        'Current frontend packaging and the single Compose image-line change are recorded '
        'in packaging_source_commit and frontend_update; the other nine image records '
        'are preserved from the baseline. Original export note: baseline_export_note.'
    )
    # Preserve baseline version/source_commit/build_options and all old runtime provenance.
    return result


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')


def write_checksums(path, inventory):
    path.write_text(''.join(f'{inventory[name]}  {name}\n' for name in sorted(inventory)))


def build_package(args):
    if sys.version_info < (3, 12):
        fail('Publishing requires Python 3.12+; customer runtime still requires only Python 3.9+')
    root = HERE.parents[1]
    baseline_dir = Path(args.baseline).expanduser().resolve()
    destination = Path(args.output).expanduser().resolve()
    if destination.exists() or destination.is_relative_to(root) or destination.is_relative_to(baseline_dir):
        fail('Output must be a new directory outside the source checkout and baseline')
    inventory, baseline, old_frontend = read_baseline(baseline_dir)
    source, manual = source_metadata(root, args.source_revision, baseline['source_commit'])
    mirror = release.validate_registry_host(args.dockerhub_mirror) if args.dockerhub_mirror else None
    registry = release.validate_https_url(args.npm_registry, '--npm-registry') if args.npm_registry else None
    image = release.inspect_image(args.image_ref)
    validate_frontend(image, args.image_ref, args.image_id, source['source_commit'], old_frontend['ref'])
    compose = replace_frontend_image((baseline_dir / 'compose.yml').read_text(),
                                    old_frontend['ref'], args.image_ref, baseline['version'])
    record = {'kind': 'custom', 'role': 'frontend', 'ref': args.image_ref, 'id': image['Id'],
              'source_revision': source['source_commit'], 'source_tree_hash': source['source_tree_hash'],
              'reused': False}
    update = {'kind': 'frontend-update', 'version': args.image_ref.split(':', 1)[1],
              'created_at': datetime.now(timezone.utc).isoformat(), **source,
              'baseline_manifest_sha256': inventory['manifest.json'],
              'previous_frontend_ref': old_frontend['ref'], 'frontend_ref': args.image_ref,
              'build_options': {'dockerhub_mirror': mirror, 'npm_registry': registry,
                                'node_max_old_space_size': getattr(args, 'node_max_old_space_size', None),
                                'runtime_build_args': {}}}
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Only this newly allocated temporary directory is removed on failure.
    temporary = Path(tempfile.mkdtemp(prefix=destination.name + '.partial-', dir=destination.parent))
    try:
        current = release.inspect_image(args.image_ref)
        validate_frontend(current, args.image_ref, args.image_id, source['source_commit'], old_frontend['ref'])
        release.run(['docker', 'image', 'save', '-o', temporary / 'images.tar',
                     '--platform', 'linux/amd64', args.image_ref])
        release.add_portable_config_digests(temporary / 'images.tar', [record])
        assert_single_image_archive(temporary / 'images.tar', args.image_ref)
        record['source_image_id'] = record['id']
        record['id'] = saved_runtime_identity(temporary / 'images.tar', record['portable_config_digest'])
        (temporary / 'compose.yml').write_text(compose)
        shutil.copy2(baseline_dir / 'images.lock.env', temporary / 'images.lock.env')
        write_json(temporary / 'manifest.json', cumulative_manifest(baseline, record, update))
        patch = {'kind': 'frontend-update', 'version': update['version'],
                 'project': baseline['project'], 'platform': baseline['platform'],
                 'baseline_version': baseline['version'],
                 'baseline_sha256sums_sha256': release.digest(baseline_dir / 'SHA256SUMS'),
                 'baseline_files': {name: inventory[name] for name in INSTALL_FILES if name != 'SHA256SUMS'},
                 'payload_image_count': 1, 'payload_image': record,
                 'previous_frontend': old_frontend,
                 'required_existing_images': [copy.deepcopy(item) for item in baseline['images']
                                              if item['role'] != 'frontend'],
                 'install_files': list(INSTALL_FILES), **update}
        write_json(temporary / 'patch-manifest.json', patch)
        (temporary / 'README.md').write_bytes(manual)
        active_inventory = dict(inventory)
        for name in INSTALL_FILES:
            if name != 'SHA256SUMS':
                active_inventory[name] = release.digest(temporary / name)
        write_checksums(temporary / 'SHA256SUMS', active_inventory)
        patch_inventory = {item.name: release.digest(item) for item in temporary.iterdir() if item.is_file()}
        write_checksums(temporary / 'PATCH_SHA256SUMS', patch_inventory)
        # Inspect is read-only; never retag or change baseline images during packaging.
        final_image = release.inspect_image(args.image_ref)
        validate_frontend(final_image, args.image_ref, args.image_id, source['source_commit'], old_frontend['ref'])
        if destination.exists():
            fail('Output appeared during packaging; refusing to overwrite it')
        temporary.rename(destination)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    print(f'Frontend update ready: {destination}; 1 image payload, 10-image cumulative manifest')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, help='Verified original full release directory')
    parser.add_argument('--output', required=True, help='New incremental package directory')
    parser.add_argument('--source-revision', required=True, help='Exact committed frontend source SHA')
    parser.add_argument('--image-ref', required=True, help='New versioned shunio/frontend image tag')
    parser.add_argument('--image-id', required=True, help='Exact trusted local image ID')
    parser.add_argument('--npm-registry', help='Actual npm registry used for this build (metadata)')
    parser.add_argument('--dockerhub-mirror', help='Actual Docker Hub mirror used for this build (metadata)')
    parser.add_argument('--node-max-old-space-size', type=int,
                        help='Actual Node heap limit in MiB used for this build (metadata)')
    try:
        build_package(parser.parse_args())
    except (RuntimeError, OSError, ValueError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
