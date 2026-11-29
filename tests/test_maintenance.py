import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import nault_push


class MaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_write_routes_blocked_in_maintenance(self):
        for method, path in [
            ("POST", "/api/push/subscriptions"),
            ("PUT", "/api/push/subscriptions/id"),
            ("DELETE", "/api/push/subscriptions/id"),
            ("POST", "/internal/releases"),
        ]:
            with self.subTest(method=method, path=path), patch.object(nault_push, "MAINTENANCE", True):
                handler = AsyncMock()
                result = await nault_push.maintenance_gate(SimpleNamespace(method=method, path=path), handler)
                self.assertEqual(result.status, 503)
                handler.assert_not_awaited()

    async def test_read_health_and_config_allowed(self):
        for path in ("/healthz", "/api/push/config"):
            with patch.object(nault_push, "MAINTENANCE", True):
                handler = AsyncMock(return_value="ok")
                self.assertEqual(await nault_push.maintenance_gate(SimpleNamespace(method="GET", path=path), handler), "ok")

    async def test_normal_mode_passes_request(self):
        with patch.object(nault_push, "MAINTENANCE", False):
            handler = AsyncMock(return_value="ok")
            self.assertEqual(await nault_push.maintenance_gate(SimpleNamespace(method="DELETE", path="/api/push/subscriptions/id"), handler), "ok")
