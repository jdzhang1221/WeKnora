#!/usr/bin/env python3
"""Explicit, offline-friendly customer release/deployment tools (stdlib only)."""
import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
if sys.version_info < (3, 9):
    print('ERROR: Shunio customer tools require Python 3.9+; install a supported Python3 before running preflight', file=sys.stderr)
    sys.exit(1)
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

VERSION = 'hqcw1127-v1.0.0'
PROJECT = 'shunio-hqcw1127'
HERE = Path(__file__).resolve().parent
DEPENDENCIES = {
    'POSTGRES_IMAGE': 'paradedb/paradedb:v0.25.11-pg17',
    'REDIS_IMAGE': 'redis:7.0-alpine',
    'CLICKHOUSE_IMAGE': 'clickhouse/clickhouse-server:24.8',
    'LANGFUSE_MINIO_IMAGE': 'pgsty/minio:RELEASE.2026-08-04T00-00-00Z',
    'LANGFUSE_WORKER_IMAGE': 'langfuse/langfuse-worker:3',
    'LANGFUSE_WEB_IMAGE': 'langfuse/langfuse:3',
}
VOLUMES = ['postgres-data', 'redis-data', 'data-files', 'docreader-tmp',
           'langfuse_clickhouse_data', 'langfuse_clickhouse_logs', 'langfuse_minio_data']
STOP_WRITERS = ['frontend', 'app', 'docreader', 'langfuse-web', 'langfuse-worker']

def fail(message):
    raise RuntimeError(message)

def run(args, *, capture=False, **kwargs):
    if "stdout" not in kwargs:
        kwargs["stdout"] = subprocess.PIPE if capture else None
    return subprocess.run([str(x) for x in args], check=True, text=capture, **kwargs)

def output(args):
    return run(args, capture=True).stdout.strip()

def read_env(path):
    data = {}
    if not path.is_file():
        fail(f'Missing {path}; run init-env first')
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key):
            fail(f'Invalid environment line in {path}; use KEY=value')
        if value.startswith(("'", '"')):
            if len(value) < 2 or value[-1] != value[0]:
                fail(f'Unclosed quote for {key}')
            value = value[1:-1]
        # Generated files use plain hex secrets, never shell evaluation.
        data[key] = value
    return data

def compose(directory, *args, capture=False, **kwargs):
    directory = Path(directory).resolve()
    # Use only process essentials; arbitrary inherited model/storage credentials
    # must not become Compose interpolation values or customer container env.
    env = {key: value for key, value in os.environ.items() if key in
           ('PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL', 'XDG_RUNTIME_DIR', 'DOCKER_CONFIG')}
    read_env(directory / 'images.lock.env')
    read_env(directory / '.env')
    return run(['docker', 'compose', '--project-name', PROJECT,
                '--project-directory', directory,
                '--env-file', directory / 'images.lock.env', '--env-file', directory / '.env',
                '-f', directory / 'compose.yml', *args], capture=capture, env=env, **kwargs)

def inspect_image(ref):
    image = json.loads(output(['docker', 'image', 'inspect', ref]))[0]
    if image['Os'] != 'linux' or image['Architecture'] != 'amd64':
        fail(f'{ref}: expected linux/amd64, got {image["Os"]}/{image["Architecture"]}')
    return image


def digest(path):
    hasher = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(chunk)
    return hasher.hexdigest()

def checksums(directory):
    lines = []
    for path in sorted(directory.rglob('*')):
        if path.is_file() and path.name != 'SHA256SUMS':
            lines.append(f'{digest(path)}  {path.relative_to(directory).as_posix()}\n')
    (directory / 'SHA256SUMS').write_text(''.join(lines))

def verify(directory):
    directory = Path(directory).resolve()
    for line in (directory / 'SHA256SUMS').read_text().splitlines():
        wanted, name = line.split('  ', 1)
        path = (directory / name).resolve()
        if not path.is_relative_to(directory) or not path.is_file():
            fail(f'Invalid/missing checksum path: {name}')
        if digest(path) != wanted:
            fail(f'Checksum mismatch: {name}')
    print('Release checksums verified')


def validate_registry_host(host, option="--dockerhub-mirror"):
    if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?', host):
        fail(f'{option} requires a registry HOST[:PORT] without scheme, path or credentials')
    if ':' in host and not 1 <= int(host.rsplit(':', 1)[1]) <= 65535:
        fail('Registry port must be between 1 and 65535')
    return host.lower()

def rewrite_dockerhub_from(text, mirror):
    """Only rewrite public Hub FROM sources, preserving stages and tag/digest."""
    mirror = validate_registry_host(mirror)
    stages = set()
    result = []
    for line in text.splitlines(keepends=True):
        match = re.match(r'^(\s*FROM\s+(?:--\S+\s+)*)(\S+)(.*)$', line.rstrip('\r\n'), re.I)
        if not match:
            result.append(line)
            continue
        prefix, image, tail = match.groups()
        rewritten = image
        if image.lower() not in stages and image.lower() != 'scratch' and not image.startswith('$'):
            parts = image.split('/')
            if len(parts) > 1 and parts[0].lower() in ('docker.io', 'index.docker.io', 'registry-1.docker.io'):
                parts = parts[1:]
                is_hub = True
            else:
                is_hub = len(parts) == 1 or not ('.' in parts[0] or ':' in parts[0] or parts[0] == 'localhost')
            if is_hub:
                if len(parts) == 1:
                    parts.insert(0, 'library')
                rewritten = mirror + '/' + '/'.join(parts)
        alias = re.search(r'\s+AS\s+([A-Za-z0-9_.-]+)', tail, re.I)
        if alias:
            stages.add(alias.group(1).lower())
        ending = line[len(line.rstrip('\r\n')):]
        result.append(prefix + rewritten + tail + ending)
    return ''.join(result)

def dependency_image(source, use_local=False):
    if not use_local:
        run(['docker', 'pull', '--platform', 'linux/amd64', source])
    inspected = inspect_image(source)  # No pull fallback for missing/wrong local image.
    valid = [d for d in inspected.get('RepoDigests', [])
             if re.fullmatch(r'[^\s@]+@sha256:[a-f0-9]{64}', d)]
    if not valid:
        fail(f'No resolved repository digest for {source}; local dependency mode requires a trusted existing image with RepoDigest')
    repo = source.rsplit(':', 1)[0]
    valid.sort(key=lambda d: not d.startswith(repo + '@'))
    return inspected, valid[0]



def validate_https_url(value, option, origin_only=False):
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        fail(f'{option}: invalid HTTPS port')
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or any(c in value for c in '\r\n,|')
            or (origin_only and parsed.path not in ('', '/'))):
        fail(f'{option} requires an HTTPS URL without credentials, query or proxy fallback syntax')
    validate_registry_host(parsed.hostname + (f':{port}' if port else ''), option)
    return value.rstrip('/')

def frontend_arguments(commit, npm_registry=None):
    args = {'VITE_FRONTEND_COMMIT': commit[:12]}
    if npm_registry:
        args['NPM_REGISTRY'] = npm_registry
    return args

def frontend_runtime_arguments(arguments):
    # These arguments affect download transport/resources or revision metadata,
    # not generated product behavior. Every other override must match provenance.
    return {key: value for key, value in arguments.items()
            if key not in ('VITE_FRONTEND_COMMIT', 'NPM_REGISTRY', 'NODE_MAX_OLD_SPACE_SIZE')}

def verified_frontend_reuse(root, requested_revision, requested_image_id, current_tree, build_arguments):
    if not re.fullmatch(r'[a-fA-F0-9]{7,40}', requested_revision):
        fail('Frontend reuse revision must be an explicit commit SHA (7-40 hex characters)')
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', requested_image_id):
        fail('Frontend reuse requires the complete sha256 Image ID, not a mutable tag')
    revision = output(['git', '-C', root, 'rev-parse', '--verify', requested_revision + '^{commit}'])
    ref = f'shunio/frontend:{VERSION}'
    image = inspect_image(ref)  # Includes mandatory linux/amd64 check.
    if image['Id'] != requested_image_id:
        fail('Frontend reuse Image ID does not match the explicitly trusted image')
    labels = image.get('Config', {}).get('Labels') or {}
    if labels.get('org.opencontainers.image.revision') != revision:
        fail('Frontend reuse image revision label does not match the requested source commit')
    if labels.get('org.opencontainers.image.version') != VERSION:
        fail('Frontend reuse image version label does not match this customer release')
    source_tree = output(['git', '-C', root, 'rev-parse', revision + ':frontend'])
    if source_tree != current_tree:
        fail('Frontend source tree changed: runtime code/assets/lockfile/Dockerfile differences prohibit reuse')
    try:
        previous_runtime_args = json.loads(labels.get('io.shunio.frontend.runtime-build-args', '{}'))
    except (ValueError, TypeError):
        fail('Frontend reuse runtime build argument provenance is invalid')
    if previous_runtime_args != frontend_runtime_arguments(build_arguments):
        fail('Frontend runtime build arguments differ; reuse is prohibited')
    return {'kind': 'custom', 'role': 'frontend', 'ref': ref, 'id': image['Id'],
            'source_revision': revision, 'source_tree_hash': source_tree, 'reused': True}


def append_release_dependencies(records, extra, use_local_dependencies, local_dependencies=None):
    locks = {}
    local_dependencies = local_dependencies or {}
    for variable, source in DEPENDENCIES.items():
        inspected, resolved_digest = local_dependencies[source] if use_local_dependencies else dependency_image(source)
        alias = f'shunio/dependency-{variable.lower().removesuffix("_image").replace("_", "-")}:{VERSION}'
        run(['docker', 'tag', inspected['Id'], alias])
        locks[variable] = alias
        records.append({'kind': 'dependency', 'role': variable, 'ref': alias,
                        'source': source, 'digest': resolved_digest, 'id': inspected['Id'], 'used_local_cache': use_local_dependencies})
    base_refs = {r['ref'] for r in records}
    for ref in extra:
        if ref in base_refs:
            fail(f'Skill image duplicates a base image: {ref}')
        records.append({'kind': 'skill', 'ref': ref, 'id': inspect_image(ref)['Id']})
    return locks



MAX_IMAGE_CONFIG_BYTES = 16 * 1024 * 1024

def add_portable_config_digests(archive_path, records):
    """Bind exact saved RepoTags to Docker's raw config-content digest.

    containerd image stores may report the OCI index as .Id; classic Docker
    reports this config SHA256 after load. Neither labels nor RepoDigests are
    used as substitute identity evidence. Do not extract tar members to disk.
    """
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                fail('Ambiguous duplicate JSON key in image archive')
            result[key] = value
        return result
    with tarfile.open(archive_path, 'r:') as archive:
        members = {}
        for member in archive.getmembers():
            members.setdefault(member.name, []).append(member)
        def read_regular(name, limit):
            candidates = members.get(name, [])
            if len(candidates) != 1:
                fail(f'Missing/ambiguous image archive member: {name}')
            member = candidates[0]
            if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or member.size < 0 or member.size > limit:
                fail(f'Image archive member is not a bounded regular file: {name}')
            with archive.extractfile(member) as stream:
                content = stream.read(limit + 1)
            if len(content) != member.size or len(content) > limit:
                fail(f'Invalid image archive member size: {name}')
            return content
        manifest = json.loads(read_regular('manifest.json', 16 * 1024 * 1024), object_pairs_hook=unique_object)
        if not isinstance(manifest, list):
            fail('Docker save archive has no valid legacy manifest list')
        wanted = {record['ref'] for record in records}
        mapping = {}
        for entry in manifest:
            if not isinstance(entry, dict):
                fail('Invalid image archive manifest entry')
            tags = entry.get('RepoTags')
            if tags is None:
                tags = []  # Untagged/attestation entries are not runtime images.
            if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                fail('Invalid RepoTags in image archive manifest')
            for tag in tags:
                if tag in wanted:
                    if tag in mapping:
                        fail(f'Duplicate/ambiguous RepoTag in image archive: {tag}')
                    mapping[tag] = entry.get('Config')
        portable, cache = {}, {}
        for ref in wanted:
            name = mapping.get(ref)
            if not isinstance(name, str):
                fail(f'No unique saved config for image: {ref}')
            match = re.fullmatch(r'(?:blobs/sha256/([a-f0-9]{64})|([a-f0-9]{64})\.json)', name)
            if not match:
                fail(f'Unsafe/noncanonical image config path: {name}')
            if name not in cache:
                content = read_regular(name, MAX_IMAGE_CONFIG_BYTES)
                actual = hashlib.sha256(content).hexdigest()
                if actual != (match.group(1) or match.group(2)):
                    fail(f'Image config content SHA256 differs from archive path: {name}')
                config = json.loads(content, object_pairs_hook=unique_object)
                if not isinstance(config, dict) or config.get('os') != 'linux' or config.get('architecture') != 'amd64':
                    fail(f'Saved image config is not linux/amd64: {name}')
                cache[name] = 'sha256:' + actual
            portable[ref] = cache[name]
    # Only annotate records after the complete mapping has been verified.
    for record in records:
        record['portable_config_digest'] = portable[record['ref']]


def write_release_package(context, dest, records, locks, extra, commit, timestamp,
                          build_options, with_cli=False, packaging_tool_commit=None,
                          tool_directory=None, export_note=None):
    """Export exact inspected images; app config comes from the source archive.

    The optional current, clean tool directory permits a newer packager to ship
    with an older verified runtime source without falsifying its revision.
    """
    # Recheck exact source-store identity before archive export.
    for record in records:
        image = inspect_image(record['ref'])
        if image['Id'] != record['id']:
            fail(f'Image ID changed before packaging: {record["ref"]}')
    cli_artifact = None
    tool_directory = tool_directory or context / 'deploy/shunio'
    dest.mkdir(parents=True)
    (dest / 'config').mkdir()
    for name in ['compose.yml', 'customer.env.example', 'release.py', 'shunio', 'README.md']:
        shutil.copy2(tool_directory / name, dest / name)
    shutil.copy2(context / 'config/config.yaml', dest / 'config/config.yaml')
    if with_cli:
        (dest / 'bin').mkdir()
        container = output(['docker', 'create', '--platform', 'linux/amd64', '--entrypoint', '/bin/true', f'shunio/app:{VERSION}'])
        try:
            binary = dest / 'bin/shunio-linux-amd64'
            run(['docker', 'cp', f'{container}:/usr/local/bin/shunio', binary])
            with binary.open('rb') as stream:
                header = stream.read(20)
            if header[:6] != b'\x7fELF\x02\x01' or int.from_bytes(header[18:20], 'little') != 62:
                fail('Packaged CLI must be a Linux x86-64 ELF executable')
            binary.chmod(0o755)
            cli_artifact = {'path': 'bin/shunio-linux-amd64', 'platform': 'linux/amd64', 'sha256': digest(binary)}
        finally:
            run(['docker', 'rm', container])
    (dest / 'extra-skill-images.txt').write_text(
        '# Reviewed explicit image references; IDs/architecture are in manifest.json.\n' +
        ''.join(ref + '\n' for ref in extra))
    (dest / 'images.lock.env').write_text(''.join(f'{k}={v}\n' for k, v in locks.items()))
    manifest = {'version': VERSION, 'project': PROJECT,
        'platform': 'linux/amd64', 'source_commit': commit, 'created_at': timestamp,
        'packaging_tool_commit': packaging_tool_commit or commit,
        'deployment_config_commit': packaging_tool_commit or commit, 'build_options': build_options,
        'export_note': export_note,
        'base_image_count': 10, 'skill_image_count': len(extra), 'cli_artifact': cli_artifact, 'images': records}
    try:
        run(['docker', 'image', 'save', '--platform', 'linux/amd64', '-o', dest / 'images.tar', *[r['ref'] for r in records]])
    except subprocess.CalledProcessError:
        fail('Docker image save --platform linux/amd64 failed; build/export requires a compatible client and daemon API 1.48+. No unchecked platform fallback is performed.')
    add_portable_config_digests(dest / 'images.tar', records)
    (dest / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    checksums(dest)

def reviewed_skill_images(path):
    extra = []
    if path:
        for line in Path(path).read_text().splitlines():
            ref = line.strip()
            if not ref or ref.startswith('#'):
                continue
            if not re.fullmatch(r'[a-z0-9][a-z0-9._/:@-]*', ref) or (':' not in ref.rsplit('/', 1)[-1]) or '@' in ref:
                fail(f'Expected explicit image:tag: {ref}')
            if ref.endswith(':latest') or ref.startswith('sha256:'):
                fail(f'Skill images need explicit versioned tags: {ref}')
            inspect_image(ref)
            if ref not in extra:
                extra.append(ref)
    return extra

def build(args):
    if sys.version_info < (3, 12):
        fail('Building/exporting requires Python 3.12+ for safe git archive extraction; customer runtime tools require 3.9+')
    mirror = validate_registry_host(args.dockerhub_mirror) if args.dockerhub_mirror else None
    apt_mirror = validate_registry_host(args.apt_mirror, '--apt-mirror') if args.apt_mirror else None
    url_options = {}
    for key in ['npm_registry', 'python_index_url', 'goproxy', 'rust_mirror']:
        value = getattr(args, key, None)
        url_options[key] = validate_https_url(value, '--' + key.replace('_', '-'), key == 'rust_mirror') if value else None
    reuse_revision = getattr(args, 'reuse_frontend_from_revision', None)
    reuse_image_id = getattr(args, 'reuse_frontend_image_id', None)
    if bool(reuse_revision) != bool(reuse_image_id):
        fail('--reuse-frontend-from-revision and --reuse-frontend-image-id must be provided together')
    root = HERE.parents[1]
    if not (root / '.git').exists():
        fail('build must run from the source checkout')
    if output(['git', '-C', root, 'status', '--porcelain', '--untracked-files=all']):
        fail('Build requires a committed, clean checkout; no local business files or secrets are copied')
    commit = output(['git', '-C', root, 'rev-parse', 'HEAD'])
    source_tree = output(['git', '-C', root, 'rev-parse', commit + '^{tree}'])
    frontend_tree = output(['git', '-C', root, 'rev-parse', commit + ':frontend'])
    front_args = frontend_arguments(commit, url_options['npm_registry'])
    reused_frontend = verified_frontend_reuse(root, reuse_revision, reuse_image_id, frontend_tree, front_args) if reuse_revision else None
    dest = Path(args.output).expanduser().resolve()
    if dest.exists():
        fail('Output must be a new directory; existing releases are never overwritten')
    # Refuse output under source: it could enter a future build context by mistake.
    if dest.is_relative_to(root):
        fail('Choose an output directory outside the source checkout')
    extra = reviewed_skill_images(args.skill_images)
    # Validate all six cached dependencies before expensive builds when explicitly requested.
    local_dependencies = {source: dependency_image(source, True) for source in DEPENDENCIES.values()} if args.use_local_dependencies else {}
    records, locks = [], {}
    cli_artifact = None
    with tempfile.TemporaryDirectory(prefix='shunio-build-') as tmp:
        temp = Path(tmp)
        archive = temp / 'source.tar'
        run(['git', '-C', root, 'archive', '--format=tar', '-o', archive, commit])
        context = temp / 'source'
        context.mkdir()
        with tarfile.open(archive) as bundle:
            # git archive is local trusted committed source, not an uploaded archive.
            bundle.extractall(context, filter='data')
        definitions = [
            ('frontend', context / 'frontend/Dockerfile', context / 'frontend', []),
            ('app', context / 'docker/Dockerfile.app', context, []),
            ('docreader', context / 'docker/Dockerfile.docreader', context, []),
            ('sandbox', context / 'docker/Dockerfile.sandbox', context, ['--target', 'sandbox']),
        ]
        if mirror:
            for _, dockerfile, _, _ in definitions:
                dockerfile.write_text(rewrite_dockerhub_from(dockerfile.read_text(), mirror))
        timestamp = datetime.now(timezone.utc).isoformat()
        for name, dockerfile, cwd, extra_args in definitions:
            if name == 'frontend' and reused_frontend:
                records.append(reused_frontend)
                continue
            ref = f'shunio/{name}:{VERSION}'
            command = ['docker', 'buildx', 'build', '--platform', 'linux/amd64', '--load',
                       '-f', dockerfile, '-t', ref, '--label', f'org.opencontainers.image.revision={commit}',
                       '--label', f'org.opencontainers.image.version={VERSION}', *extra_args]
            if name == 'frontend':
                for key, value in front_args.items():
                    command += ['--build-arg', f'{key}={value}']
                command += ['--label', 'io.shunio.frontend.runtime-build-args=' + json.dumps(frontend_runtime_arguments(front_args), sort_keys=True)]
            else:
                command += ['--build-arg', f'VERSION_ARG={VERSION}', '--build-arg', f'COMMIT_ID_ARG={commit}']
                if name in ('app', 'docreader'):
                    command += ['--build-arg', f'BUILD_TIME_ARG={timestamp}']
            if apt_mirror:
                if name in ('app', 'sandbox'):
                    command += ['--build-arg', f'APK_MIRROR_ARG={apt_mirror}']
                elif name == 'docreader':
                    command += ['--build-arg', f'APT_MIRROR=http://{apt_mirror}']
            if name in ('app', 'sandbox') and url_options['npm_registry']:
                command += ['--build-arg', 'NPM_REGISTRY=' + url_options['npm_registry']]
            if name in ('app', 'sandbox', 'docreader') and url_options['python_index_url']:
                command += ['--build-arg', 'PYTHON_INDEX_URL=' + url_options['python_index_url']]
            if name in ('app', 'sandbox') and url_options['goproxy']:
                command += ['--build-arg', 'GOPROXY_ARG=' + url_options['goproxy']]
            if name == 'app' and url_options['rust_mirror']:
                command += ['--build-arg', 'RUST_MIRROR=' + url_options['rust_mirror']]
            run([*command, cwd])
            records.append({'kind': 'custom', 'role': name, 'ref': ref, 'id': inspect_image(ref)['Id'],
                'source_revision': commit, 'source_tree_hash': frontend_tree if name == 'frontend' else source_tree, 'reused': False})
        locks = append_release_dependencies(records, extra, args.use_local_dependencies, local_dependencies)
        write_release_package(context, dest, records, locks, extra, commit, timestamp,
            {'dockerhub_mirror': mirror, 'apt_mirror': apt_mirror, 'use_local_dependencies': args.use_local_dependencies,
             **url_options, 'reuse_frontend_from_revision': reused_frontend['source_revision'] if reused_frontend else None,
             'reuse_frontend_image_id': reused_frontend['id'] if reused_frontend else None}, with_cli=args.with_cli)

    print(f'Release ready: {dest}; 10 base images + {len(extra)} reviewed skill images')


CUSTOM_ROLES = ('frontend', 'app', 'docreader', 'sandbox')

def explicit_custom_image_ids(values):
    selected = {}
    for value in values or []:
        role, separator, identity = value.partition('=')
        if (not separator or role not in CUSTOM_ROLES or role in selected
                or not re.fullmatch(r'sha256:[a-f0-9]{64}', identity)):
            fail('--custom-image-id must specify each role once as ROLE=sha256:<64 hex>')
        selected[role] = identity
    missing = set(CUSTOM_ROLES) - set(selected)
    if missing:
        fail('Missing explicit custom image IDs for: ' + ', '.join(sorted(missing)))
    return selected

def existing_custom_records(root, source_commit, source_tree, frontend_tree, identities,
                            reuse_revision=None, reuse_image_id=None):
    if bool(reuse_revision) != bool(reuse_image_id):
        fail('Both frontend reuse flags must be provided together')
    if reuse_image_id and reuse_image_id != identities['frontend']:
        fail('Frontend reuse Image ID must equal its explicit --custom-image-id')
    records = []
    for role in CUSTOM_ROLES:
        ref = f'shunio/{role}:{VERSION}'
        image = inspect_image(ref)
        if image['Id'] != identities[role]:
            fail(f'{role}: fixed customer tag no longer matches the explicitly trusted Image ID')
        labels = image.get('Config', {}).get('Labels') or {}
        if labels.get('org.opencontainers.image.version') != VERSION:
            fail(f'{role}: image version label does not match the customer release')
        revision = labels.get('org.opencontainers.image.revision')
        if role == 'frontend':
            if revision != source_commit and not reuse_revision:
                fail('Frontend has a different source revision; explicit validated frontend reuse flags are required')
            records.append(verified_frontend_reuse(root, reuse_revision or source_commit,
                reuse_image_id or identities[role], frontend_tree, frontend_arguments(source_commit)))
        else:
            if revision != source_commit:
                fail(f'{role}: image source revision must match --source-revision, not the packaging tool HEAD')
            records.append({'kind': 'custom', 'role': role, 'ref': ref, 'id': image['Id'],
                'source_revision': source_commit, 'source_tree_hash': source_tree, 'reused': True})
    return records

def export_existing(args):
    """Package already-built exact images without any network pull or build."""
    if sys.version_info < (3, 12):
        fail('Exporting requires Python 3.12+ for safe source archive extraction')
    identities = explicit_custom_image_ids(args.custom_image_id)
    if not re.fullmatch(r'[a-fA-F0-9]{40}', args.source_revision):
        fail('--source-revision must be the full 40-character local commit SHA')
    if not args.use_local_dependencies:
        fail('Export requires explicit --use-local-dependencies; it never downloads runtime dependencies')
    root = HERE.parents[1]
    if not (root / '.git').exists():
        fail('export must run from the source checkout')
    if output(['git', '-C', root, 'status', '--porcelain', '--untracked-files=all']):
        fail('Export requires a committed, clean packaging tool HEAD')
    tool_commit = output(['git', '-C', root, 'rev-parse', 'HEAD'])
    source = output(['git', '-C', root, 'rev-parse', '--verify', args.source_revision + '^{commit}'])
    if source != args.source_revision.lower():
        fail('--source-revision does not resolve to the exact requested commit')
    dest = Path(args.output).expanduser().resolve()
    if dest.exists() or dest.is_relative_to(root):
        fail('Export output must be a new directory outside the source checkout')
    source_tree = output(['git', '-C', root, 'rev-parse', source + '^{tree}'])
    frontend_tree = output(['git', '-C', root, 'rev-parse', source + ':frontend'])
    records = existing_custom_records(root, source, source_tree, frontend_tree, identities,
        args.reuse_frontend_from_revision, args.reuse_frontend_image_id)
    extra = reviewed_skill_images(args.skill_images)
    local_dependencies = {ref: dependency_image(ref, True) for ref in DEPENDENCIES.values()}
    with tempfile.TemporaryDirectory(prefix='shunio-export-') as tmp:
        archive = Path(tmp) / 'source.tar'
        run(['git', '-C', root, 'archive', '--format=tar', '-o', archive, source])
        context = Path(tmp) / 'source'
        context.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(context, filter='data')
        locks = append_release_dependencies(records, extra, True, local_dependencies)
        write_release_package(context, dest, records, locks, extra, source,
            datetime.now(timezone.utc).isoformat(), build_options=None, with_cli=args.with_cli,
            packaging_tool_commit=tool_commit, tool_directory=HERE,
            export_note='Exported prebuilt explicitly verified image IDs; no build/download parameters are claimed. Image runtime source and config/config.yaml come from source_commit; deployment Compose/env templates/release tools/README come from packaging_tool_commit, also recorded as deployment_config_commit.')
    print(f'Existing images exported: {dest}; source={source}; packaging tool={tool_commit}')


def init_env(args):
    directory = Path(args.directory).resolve()
    path = directory / '.env'
    runtime_config = directory / 'config/runtime.yaml'
    if not runtime_config.exists():
        shutil.copy2(directory / 'config/config.yaml', runtime_config)
    if path.exists():
        print(f'Preserved existing {path}; no secrets rotated')
        return
    url = urlsplit(args.public_url)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in ('', '/'):
        fail('--public-url must be an http(s) origin, e.g. http://192.168.1.20')
    if not re.fullmatch(r'[A-Za-z0-9.-]+', url.hostname):
        fail('Use an IPv4 address or DNS name for this deployment')
    if not re.fullmatch(r'[^\s=@]+@[^\s=@]+', args.admin_email):
        fail('Provide the customer Langfuse administrator email')
    values = read_env(directory / 'customer.env.example')
    for key in ['DB_PASSWORD', 'REDIS_PASSWORD', 'JWT_SECRET', 'LANGFUSE_SALT', 'LANGFUSE_ENCRYPTION_KEY',
                'LANGFUSE_NEXTAUTH_SECRET', 'LANGFUSE_CLICKHOUSE_PASSWORD', 'LANGFUSE_MINIO_PASSWORD', 'LANGFUSE_INIT_USER_PASSWORD']:
        values[key] = secrets.token_hex(32)
    values['SYSTEM_AES_KEY'] = secrets.token_hex(16)  # exactly 32 ASCII bytes
    values['LANGFUSE_PUBLIC_KEY'] = 'pk-lf-' + secrets.token_hex(16)
    values['LANGFUSE_SECRET_KEY'] = 'sk-lf-' + secrets.token_hex(32)
    values['LANGFUSE_INIT_PROJECT_PUBLIC_KEY'] = values['LANGFUSE_PUBLIC_KEY']
    values['LANGFUSE_INIT_PROJECT_SECRET_KEY'] = values['LANGFUSE_SECRET_KEY']
    values['LANGFUSE_NEXTAUTH_URL'] = args.langfuse_url or f'{url.scheme}://{url.hostname}:3000'
    values['LANGFUSE_S3_MEDIA_UPLOAD_ENDPOINT'] = args.media_url or f'{url.scheme}://{url.hostname}:9100'
    values['LANGFUSE_INIT_USER_EMAIL'] = args.admin_email
    values['APP_EXTERNAL_URL'] = args.public_url.rstrip('/')
    for key, value in values.items():
        if any(c in value for c in '\r\n$#'):
            fail(f'{key}: unsupported newline or dotenv interpolation character')
    # O_EXCL ensures a concurrent invocation never replaces existing credentials.
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
        stream.write('# Customer secrets: preserve and back up; never copy into a release.\n')
        stream.write(''.join(f'{k}={v}\n' for k, v in values.items()))
    print(f'Created {path} once; administrator password is stored there, not printed')

def validate_config(directory):
    env = read_env(directory / '.env')
    if env.get('SHUNIO_VERSION') != VERSION:
        fail(f'SHUNIO_VERSION must match this release: {VERSION}')
    required = ['DB_USER', 'DB_NAME', 'DB_PASSWORD', 'REDIS_PASSWORD', 'JWT_SECRET', 'SYSTEM_AES_KEY',
                'LANGFUSE_SALT', 'LANGFUSE_ENCRYPTION_KEY', 'LANGFUSE_NEXTAUTH_SECRET',
                'LANGFUSE_CLICKHOUSE_PASSWORD', 'LANGFUSE_MINIO_PASSWORD', 'LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY']
    for key in required:
        if not env.get(key):
            fail(f'Missing {key}; no values are printed')
    if len(env['SYSTEM_AES_KEY'].encode()) != 32:
        fail('SYSTEM_AES_KEY must remain exactly 32 bytes')
    for key in ['DB_USER', 'DB_NAME', 'LANGFUSE_DB_NAME']:
        if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', env.get(key, '')):
            fail(f'{key} must be a simple SQL identifier')
    if env.get('LANGFUSE_HOST') != 'http://langfuse-web:3000':
        fail('LANGFUSE_HOST must use the internal URL http://langfuse-web:3000')
    if env.get('WEKNORA_SANDBOX_DOCKER_ENABLED') != 'true' or env.get('STORAGE_TYPE') != 'local':
        fail('This release requires local file storage and enabled Docker sandbox')
    compose(directory, 'config', '--quiet')
    return env

def manifest_images(directory):
    manifest = json.loads((directory / 'manifest.json').read_text())
    if manifest.get('project') != PROJECT or manifest.get('platform') != 'linux/amd64':
        fail('Wrong project/platform in release manifest')
    for record in manifest['images']:
        image = inspect_image(record['ref'])
        portable = record.get('portable_config_digest')
        if 'portable_config_digest' in record and (not isinstance(portable, str)
                or not re.fullmatch(r'sha256:[a-f0-9]{64}', portable)):
            fail(f'Invalid portable config digest in manifest: {record["ref"]}')
        if image['Id'] != record['id'] and image['Id'] != portable:
            # Without portable evidence, old manifests retain strict .Id checks.
            fail(f'Local image ID does not match source ID or verified portable config digest: {record["ref"]}')
    return manifest


def inspect_release(args):
    manifest = manifest_images(Path(args.directory).resolve())
    print(json.dumps({key: manifest.get(key) for key in
          ['version', 'project', 'platform', 'source_commit', 'packaging_tool_commit', 'deployment_config_commit', 'build_options', 'export_note', 'base_image_count',
           'skill_image_count', 'cli_artifact', 'images']}, indent=2))


def preflight(args):
    directory = Path(args.directory).resolve()
    if platform.system() != 'Linux' or platform.machine() not in ('x86_64', 'amd64'):
        fail('Customer runtime must be Linux x86_64/amd64')
    ostext = Path('/etc/os-release').read_text() if Path('/etc/os-release').exists() else ''
    if re.search(r'^ID="?centos"?$', ostext, re.M) and re.search(r'^VERSION_ID="?7', ostext, re.M):
        print('NOTICE: CentOS 7 is end-of-life; verify kernel/libseccomp/runtime compatibility and every image before acceptance')
    info = json.loads(output(['docker', 'info', '--format', '{{json .}}']))
    if info.get('OSType') != 'linux' or info.get('Architecture') not in ('x86_64', 'amd64'):
        fail('Docker server must report linux/amd64')
    if not Path('/var/run/docker.sock').is_socket():
        fail('Local /var/run/docker.sock is required for session sandboxes')
    if os.environ.get('DOCKER_HOST') or os.environ.get('DOCKER_CONTEXT'):
        fail('Unset DOCKER_HOST/DOCKER_CONTEXT and select the local Docker engine')
    if output(['docker', 'context', 'show']) != 'default':
        fail('Use the default local Docker context')
    print(f'Host kernel: {platform.release()}; Docker server: {info.get("ServerVersion", "unknown")}; storage: {info.get("Driver", "unknown")}')
    for warning in info.get('Warnings') or []:
        print(f'Docker warning: {warning}')
    run(['docker', 'compose', 'version'])
    validate_config(directory)
    print(f'Preflight passed; free disk: {shutil.disk_usage(directory).free // (1024**3)} GiB')

def install(args):
    directory = Path(args.directory).resolve()
    verify(directory)
    preflight(args)
    run(['docker', 'image', 'load', '-i', directory / 'images.tar'])
    manifest_images(directory)
    print('Images imported and IDs/platform verified. Run start explicitly when ready.')

def start(args):
    directory = Path(args.directory).resolve()
    preflight(args)
    manifest_images(directory)
    compose(directory, 'up', '-d', '--no-build', '--pull', 'never')
    compose(directory, 'ps', '--all')
    print('Startup requested; inspect status/health and accept only after the documented functional checks')

def status(args):
    directory = Path(args.directory).resolve()
    compose(directory, 'ps', '--all')
    ids = output(['docker', 'ps', '-aq', '--filter', f'label=com.docker.compose.project={PROJECT}']).splitlines()
    if ids:
        run(['docker', 'inspect', '--format', '{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}', *ids])


def sandbox_inventory(args):
    # Listing only: never commit/export/stop containers discovered by a label.
    preflight(args)
    command = ['docker', 'ps', '-aq', '--filter', 'label=com.weknora.sandbox.managed=true']
    for key, value in [('weknora_tenant_id', args.tenant_id),
                       ('weknora_sandbox_config_id', args.config_id),
                       ('weknora_session_id', args.session_id)]:
        if value:
            if any(c in value for c in '\r\n'):
                fail('Inventory filters cannot contain line breaks')
            command += ['--filter', f'label={key}={value}']
    ids = output(command).splitlines()
    records = []
    allowed_labels = ['weknora_tenant_id', 'weknora_owner_tenant_id',
        'weknora_sandbox_config_id', 'weknora_session_id', 'weknora_machine_digest',
        'weknora_allocation', 'weknora_binding_version', 'weknora_provider']
    for identity in ids:
        item = json.loads(output(['docker', 'inspect', identity]))[0]
        labels = item.get('Config', {}).get('Labels') or {}
        if labels.get('com.weknora.sandbox.managed') != 'true':
            fail(f'Inventory container lost ownership label: {identity}')
        records.append({'container_id': item['Id'], 'image_id': item['Image'],
            'image_ref': item.get('Config', {}).get('Image'), 'state': item['State']['Status'],
            'ownership': {key: labels[key] for key in allowed_labels if key in labels},
            'mounts': [{key: mount.get(key) for key in ['Type','Name','Source','Destination','RW']}
                       for mount in item.get('Mounts', [])],
            'writable_paths': ['/workspace', '/var/lib/weknora/workspace.git', '/var/lib/weknora/sessions'],
            'note': 'User allocation has machine_digest instead of session_id; map sessions via application database. No environment or credentials exported.'})
    target = Path(args.output).expanduser().resolve()
    data = {'project': PROJECT, 'created_at': datetime.now(timezone.utc).isoformat(),
        'filters': {'tenant_id': args.tenant_id, 'config_id': args.config_id, 'session_id': args.session_id},
        'scope_warning': 'Managed label is shared with other deployments; review tenant/config/session ownership before backing up any listed item.',
        'containers': records}
    with os.fdopen(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
        json.dump(data, stream, indent=2)
        stream.write('\n')
    print(f'Wrote metadata-only inventory for {len(records)} sandbox containers to {target}; no containers changed')


def backup(args):
    directory = Path(args.directory).resolve()
    dest = Path(args.output).expanduser().resolve()
    if dest.exists() or dest.is_relative_to(directory):
        fail('Backup output must be a new directory outside the deployment directory')
    if not args.confirm_quiesced:
        fail('Stop external traffic and all scheduled/API writers, drain queues and sandbox jobs, then pass --confirm-quiesced')
    preflight(args)
    print('NOTICE: Core backup excludes dynamic sandbox writable layers and mounts; follow README sandbox inventory/backup steps before claiming a full backup')
    env = read_env(directory / '.env')
    # Bind backup to the real daemon volume mountpoints; never use a broad host path.
    dest.mkdir(parents=True, mode=0o700)
    os.chmod(dest, 0o700)
    active = compose(directory, 'ps', '--status', 'running', '--services', capture=True).stdout.splitlines()
    running_writers = [s for s in STOP_WRITERS if s in active]
    compose(directory, 'stop', *STOP_WRITERS)
    # PG logical dumps include app + Langfuse databases and global roles.
    for database in [env['DB_NAME'], env['LANGFUSE_DB_NAME']]:
        with (dest / f'{database}.dump').open('wb') as stream:
            compose(directory, 'exec', '-T', 'postgres', 'pg_dump', '-U', env['DB_USER'], '-Fc', database, stdout=stream)
    with (dest / 'roles.sql').open('wb') as stream:
        compose(directory, 'exec', '-T', 'postgres', 'pg_dumpall', '-U', env['DB_USER'], '--globals-only', stdout=stream)
    compose(directory, 'stop', 'postgres', 'redis', 'langfuse-clickhouse', 'langfuse-minio')
    inventory = []
    for short in VOLUMES:
        volume = f'{PROJECT}_{short}'
        details = json.loads(output(['docker', 'volume', 'inspect', volume]))[0]
        if details.get('Labels', {}).get('com.docker.compose.project') != PROJECT:
            fail(f'Refusing volume outside project: {volume}')
        mount = Path(details['Mountpoint']).resolve()
        if not mount.is_dir():
            fail(f'Volume mountpoint unavailable: {mount}; run backup as root on the customer Linux host')
        target = dest / f'{short}.tar'
        run(['tar', '--numeric-owner', '--acls', '--xattrs', '-cpf', target, '-C', mount, '.'])
        inventory.append({'volume': volume, 'archive': target.name})
    for name in ['.env', 'images.lock.env', 'manifest.json', 'compose.yml']:
        shutil.copy2(directory / name, dest / name)
    shutil.copytree(directory / 'config', dest / 'config')
    (dest / 'backup.json').write_text(json.dumps({'project': PROJECT, 'version': VERSION,
        'created_at': datetime.now(timezone.utc).isoformat(), 'volumes': inventory,
        'writers_previously_running': running_writers, 'sandbox_coverage': 'NOT_INCLUDED: dynamic writable layers/mounts require reviewed separate backup',
        'note': 'Services deliberately left stopped; resume with shunio start after backup verification'}, indent=2) + '\n')
    checksums(dest)
    print(f'Consistent stopped-volume backup complete: {dest}. Services remain stopped; run start to resume.')

def restore(args):
    fail('Automatic overwrite restore is intentionally disabled. See README: verify backup, create an isolated target/project, restore exact volumes/databases, verify, then schedule cutover. No data was changed.')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('build', help='Build/export 4 custom + 6 dependency images; changes only local image store and output')
    p.add_argument('--output', required=True)
    p.add_argument('--skill-images', help='Explicit reviewed image:tag allowlist; no automatic discovery')
    p.add_argument('--with-cli', action='store_true', help='Extract Linux amd64 CLI from app image into package/bin; no extra image')
    p.add_argument('--dockerhub-mirror', help='Optional public Docker Hub build FROM mirror HOST[:PORT]; source files stay unchanged')
    p.add_argument('--apt-mirror', help='Optional Debian build mirror HOST[:PORT], without protocol/path/credentials; no signature checks disabled')
    p.add_argument('--npm-registry', help='Optional credential-free HTTPS npm registry')
    p.add_argument('--python-index-url', help='Optional credential-free HTTPS Python simple index')
    p.add_argument('--goproxy', help='Optional single HTTPS Go module proxy, without comma/direct fallback')
    p.add_argument('--rust-mirror', help='Optional credential-free HTTPS Rust mirror origin')
    p.add_argument('--reuse-frontend-from-revision', help='Explicit trusted prior frontend commit SHA; requires exact image ID and unchanged source tree/runtime args')
    p.add_argument('--reuse-frontend-image-id', help='Complete trusted sha256 Image ID; must accompany reuse revision')
    p.add_argument('--use-local-dependencies', action='store_true', help='Do not pull the six runtime dependencies; require all exact local tags, amd64 and RepoDigests')
    p.set_defaults(func=build)
    p = sub.add_parser('export', help='Export exact already-built images; never builds or pulls')
    p.add_argument('--source-revision', required=True, help='Full verified local runtime source commit SHA')
    p.add_argument('--output', required=True, help='New release directory outside the checkout')
    p.add_argument('--custom-image-id', action='append', required=True, help='Repeat for frontend/app/docreader/sandbox as ROLE=sha256:<full Image ID>')
    p.add_argument('--use-local-dependencies', action='store_true', help='Required: verify all six existing amd64 dependencies and RepoDigests')
    p.add_argument('--reuse-frontend-from-revision')
    p.add_argument('--reuse-frontend-image-id')
    p.add_argument('--skill-images')
    p.add_argument('--with-cli', action='store_true')
    p.set_defaults(func=export_existing)
    for name, function in [('verify', lambda a: verify(Path(a.directory))), ('inspect', inspect_release),
                           ('preflight', preflight), ('install', install), ('start', start), ('status', status), ('sandbox-inventory', sandbox_inventory), ('backup', backup), ('restore', restore), ('init-env', init_env)]:
        p = sub.add_parser(name)
        p.add_argument('--directory', default=str(HERE), help='Release package directory')
        if name == 'init-env':
            p.add_argument('--public-url', required=True)
            p.add_argument('--admin-email', required=True)
            p.add_argument('--langfuse-url')
            p.add_argument('--media-url')
        if name == 'sandbox-inventory':
            p.add_argument('--output', required=True, help='New 0600 JSON metadata inventory; no container contents copied')
            p.add_argument('--tenant-id')
            p.add_argument('--config-id')
            p.add_argument('--session-id')
        if name == 'backup':
            p.add_argument('--output', required=True)
            p.add_argument('--confirm-quiesced', action='store_true')
        p.set_defaults(func=function)
    args = parser.parse_args()
    try:
        args.func(args)
    except (RuntimeError, subprocess.CalledProcessError, OSError, ValueError, KeyError, tarfile.TarError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 1
    return 0

if __name__ == '__main__':
    sys.exit(main())
