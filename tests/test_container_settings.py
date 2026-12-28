import os
import subprocess
import sys
import unittest
from pathlib import Path

class ContainerSettingsTest(unittest.TestCase):
    def run_settings(self, code, **overrides):
        env = dict(os.environ, NAULT_PUSH_PROFILE="production",
                   NAULT_PUSH_ORIGIN="https://wallet.example.org",
                   NAULT_PUSH_VAPID_CONTACT="mailto:operator@example.org",
                   NAULT_PUSH_CONTAINER="0",
                   CREDENTIALS_DIRECTORY="/run/nault-credentials")
        env.update(overrides)
        backend = Path(__file__).resolve().parents[1] / "backend"
        return subprocess.run([sys.executable, "-c", code], cwd=backend,
                              env=env, capture_output=True, text=True)

    def test_default_systemd(self):
        r = self.run_settings("import settings as s; assert s.HOST == '127.0.0.1'; "
            "assert s.RPC_URL == 'http://[::1]:7076'; "
            "assert not s.trusted_proxy(('172.29.65.2', 80))")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_container_exact_proxy(self):
        r = self.run_settings("import settings as s; assert s.HOST == '0.0.0.0'; "
            "assert s.RPC_URL == 'http://rsnano:7076'; "
            "assert s.trusted_proxy(('172.29.65.2', 80)); "
            "assert not s.trusted_proxy(('172.29.65.4', 80)); "
            "assert str(s.RELEASE_TOKEN_PATH) == '/run/nault-credentials/release.token'",
            NAULT_PUSH_CONTAINER="1", NAULT_PUSH_NODE_HOST="rsnano",
            NAULT_PUSH_PROXY_IP="172.29.65.2")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_proxy_or_node(self):
        for proxy, node in [('0.0.0.0','rsnano'), ('172.29.65.0/24','rsnano'),
                            ('172.29.65.2','http://rsnano'), ('','rsnano')]:
            with self.subTest(proxy=proxy, node=node):
                r = self.run_settings("import settings", NAULT_PUSH_CONTAINER="1",
                    NAULT_PUSH_PROXY_IP=proxy, NAULT_PUSH_NODE_HOST=node)
                self.assertNotEqual(r.returncode, 0)
