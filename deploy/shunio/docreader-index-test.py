#!/usr/bin/env python3
"""Check docreader's optional index path without installing runtime packages."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / 'docker/Dockerfile.docreader'


def shell_run_blocks(text):
    """The Dockerfile uses shell RUN instructions with backslash continuation."""
    commands = []
    current = None
    for line in text.splitlines():
        if line.startswith('RUN '):
            current = line[4:]
        elif current is not None:
            current += '\n' + line
        else:
            continue
        if not line.rstrip().endswith('\\'):
            commands.append(current)
            current = None
    return commands


class DocreaderIndexTests(unittest.TestCase):
    def test_both_download_branches_and_runtime_paths_are_explicit(self):
        text = DOCKERFILE.read_text()
        self.assertEqual(text.count('ARG PYTHON_INDEX_URL=""'), 2)
        self.assertEqual(text.count('UV_INDEX_URL=${PYTHON_INDEX_URL:-https://pypi.org/simple}'), 2)
        self.assertIn('"uv==0.12.4"', text)
        self.assertIn('uv sync --locked --no-dev', text)
        self.assertIn('uv export --frozen --no-dev --no-emit-project', text)
        self.assertIn('--format requirements.txt', text)
        self.assertIn('uv venv --python /usr/local/bin/python3.10 /app/.venv', text)
        self.assertIn('uv pip sync --python /app/.venv/bin/python --require-hashes', text)
        self.assertIn('--index-url "$PYTHON_INDEX_URL"', text)
        self.assertNotIn('--no-hashes', text)
        self.assertNotIn('--no-verify-hashes', text)
        self.assertIn('COPY --from=builder ${VIRTUAL_ENV} ${VIRTUAL_ENV}', text)
        self.assertIn('bash docreader/scripts/generate_proto.sh', text)
        self.assertIn('ENTRYPOINT ["/app/.venv/bin/python"', text)

    def test_playwright_keeps_independent_download_configuration(self):
        text = DOCKERFILE.read_text()
        self.assertIn('ARG PLAYWRIGHT_DOWNLOAD_HOST=""', text)
        self.assertIn('ARG PLAYWRIGHT_WEBKIT_DOWNLOAD_HOST=""', text)
        self.assertIn('PLAYWRIGHT_WEBKIT_DOWNLOAD_HOST="$PLAYWRIGHT_WEBKIT_DOWNLOAD_HOST" python -m playwright install webkit', text)
        self.assertIn('PLAYWRIGHT_DOWNLOAD_HOST="$PLAYWRIGHT_DOWNLOAD_HOST" python -m playwright install webkit', text)
        self.assertIn('python -m playwright install-deps webkit', text)

    def test_all_build_shell_commands_parse(self):
        commands = shell_run_blocks(DOCKERFILE.read_text())
        self.assertGreater(len(commands), 5)
        for command in commands:
            subprocess.run(['sh', '-n'], input=command, text=True, check=True)

    @unittest.skipUnless(shutil.which('uv'), 'uv is needed for the offline lock export check')
    def test_frozen_export_needs_no_project_source_and_preserves_lock_hashes(self):
        original = (ROOT / 'docreader/uv.lock').read_bytes()
        lock = tomllib.loads(original.decode())
        known = {}
        for package in lock['package']:
            hashes = {item['hash'].split(':', 1)[1] for item in package.get('wheels', [])}
            if package.get('sdist', {}).get('hash'):
                hashes.add(package['sdist']['hash'].split(':', 1)[1])
            known[(package['name'].replace('_', '-').lower(), package['version'])] = hashes
        with tempfile.TemporaryDirectory(prefix='shunio-docreader-export-') as directory:
            project = Path(directory)
            (project / 'uv.lock').write_bytes(original)
            shutil.copy2(ROOT / 'docreader/pyproject.toml', project / 'pyproject.toml')
            env = dict(os.environ, UV_CACHE_DIR=str(project / 'cache'), UV_PYTHON_DOWNLOADS='never',
                       UV_INDEX_URL='https://mirror.example.invalid/simple',
                       PIP_INDEX_URL='https://mirror.example.invalid/simple')
            subprocess.run([
                'uv', 'export', '--offline', '--frozen', '--no-dev', '--no-emit-project',
                '--format', 'requirements.txt', '--output-file', 'requirements.txt',
            ], cwd=project, env=env, text=True, capture_output=True, check=True)
            exported = (project / 'requirements.txt').read_text()
            self.assertEqual((project / 'uv.lock').read_bytes(), original)
            self.assertFalse((project / 'docreader').exists())
            self.assertFalse((project / '.venv').exists())
            self.assertNotIn('-e .', exported)
            self.assertNotIn('--index-url', exported)
            self.assertNotIn('--extra-index-url', exported)
            count = 0
            for requirement in exported.replace('\\\n', '').splitlines():
                match = re.match(r'^([a-zA-Z0-9_.-]+)(?:\[[^]]+\])?==([^\s;]+)', requirement)
                if not match:
                    continue
                name, version = match.groups()
                locked = known[(name.replace('_', '-').lower(), version)]
                hashes = set(re.findall(r'--hash=sha256:([0-9a-f]{64})', requirement))
                self.assertTrue(hashes, f'{name} has no exported hashes')
                self.assertTrue(hashes <= locked, f'{name} changed hashes')
                count += 1
            self.assertGreater(count, 50)
            # Current requirements all use indexes. Do not silently imply that
            # direct URLs in a future lock would be rerouted through that index.
            if any('url' in package.get('source', {}) or 'git' in package.get('source', {})
                   for package in lock['package']):
                self.assertIn(' @ ', exported)
        self.assertEqual(hashlib.sha256((ROOT / 'docreader/uv.lock').read_bytes()).digest(),
                         hashlib.sha256(original).digest())


if __name__ == '__main__':
    unittest.main()
