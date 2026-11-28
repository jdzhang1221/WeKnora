"""Exercise generated readiness during PostgreSQL's socket-only init phase."""
import ast
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]


def postgres_block(compose):
    return re.search(r'^  postgres:\n.*?(?=^  [\w-]+:\n|\Z)', compose, re.M | re.S).group()


def readiness_command(block):
    test = re.search(r'^      test: (.*)$', block, re.M).group(1)
    kind, command = ast.literal_eval(test)
    if kind != 'CMD-SHELL':
        raise AssertionError('Review a changed upstream healthcheck format')
    return command


class PostgresReadinessTest(unittest.TestCase):
    def test_generated_probe_waits_for_tcp_and_keeps_upstream_tuning(self):
        upstream = (ROOT / 'docker-compose.yml').read_text()
        generator = ROOT / 'deploy/shunio/generate-compose.py'
        with tempfile.TemporaryDirectory(prefix='shunio-pg-readiness-') as temporary:
            project = Path(temporary)
            deployment = project / 'deploy/shunio'
            deployment.mkdir(parents=True)
            (project / 'docker-compose.yml').write_text(upstream)
            copied_generator = deployment / generator.name
            copied_generator.write_text(generator.read_text())
            subprocess.run([sys.executable, str(copied_generator)], check=True)
            generated = (deployment / 'compose.yml').read_text()
            self.assertEqual(generated, (ROOT / 'deploy/shunio/compose.yml').read_text())
            subprocess.run([sys.executable, str(copied_generator)], check=True)
            self.assertEqual(generated, (deployment / 'compose.yml').read_text())
            self.assertEqual(upstream, (project / 'docker-compose.yml').read_text())

            source_pg, customer_pg = postgres_block(upstream), postgres_block(generated)
            tuning = r'^      (?:interval|timeout|retries|start_period):.*$'
            self.assertEqual(re.findall(tuning, source_pg, re.M), re.findall(tuning, customer_pg, re.M))

            binary_dir = project / 'bin'
            binary_dir.mkdir()
            probe = binary_dir / 'pg_isready'
            probe.write_text('''#!/bin/sh
host= user= database=
while [ "$#" -gt 0 ]; do
  case "$1" in
    -h) host="$2"; shift 2 ;;
    -U) user="$2"; shift 2 ;;
    -d) database="$2"; shift 2 ;;
    *) exit 64 ;;
  esac
done
[ "$user" = "$DB_USER" ] && [ "$database" = "$DB_NAME" ] || exit 65
# The temporary initialization server accepts Unix sockets, but not TCP.
[ -n "$host" ] || exit 0
[ "$host" = 127.0.0.1 ] || exit 66
[ "$PG_TEST_STATE" = tcp-ready ]
''')
            probe.chmod(0o755)
            environment = {'PATH': str(binary_dir) + os.pathsep + os.defpath,
                           'DB_USER': 'smoke-user', 'DB_NAME': 'smoke-db',
                           'PG_TEST_STATE': 'socket-only'}

            def status(command):
                return subprocess.run(['/bin/sh', '-ec', command], env=environment,
                                      capture_output=True, text=True).returncode

            self.assertEqual(0, status(readiness_command(source_pg)), 'control reproduces early Unix-socket readiness')
            self.assertNotEqual(0, status(readiness_command(customer_pg)), 'customer must not unblock init on the socket-only server')
            environment['PG_TEST_STATE'] = 'tcp-ready'
            self.assertEqual(0, status(readiness_command(customer_pg)))


if __name__ == '__main__':
    unittest.main()
