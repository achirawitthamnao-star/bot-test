"""Security and access-control tests for the private dashboard endpoints."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import keep_alive


class DashboardRouteTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "DASHBOARD_PASSWORD": "test-dashboard-password",
                "DASHBOARD_SESSION_SECRET": "test-session-secret",
                "DASHBOARD_COOKIE_SECURE": "false",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        keep_alive.app.config.update(TESTING=True, SECRET_KEY="test-session-secret", SESSION_COOKIE_SECURE=False)
        keep_alive.set_dashboard_data_provider(
            lambda: {
                "discord_connected": True,
                "bot_name": "TestBot",
                "guild_count": 1,
                "member_count": 25,
                "latency_ms": 42.0,
                "uptime_seconds": 120,
                "guilds": [{"id": "123", "name": "Test server", "member_count": 25}],
            }
        )
        self.addCleanup(keep_alive.set_dashboard_data_provider, None)
        self.client = keep_alive.app.test_client()

    def _csrf(self):
        response = self.client.get("/api/dashboard/csrf")
        self.assertEqual(response.status_code, 200)
        return response.get_json()["csrf_token"]

    def test_status_requires_login(self):
        response = self.client.get("/api/dashboard/status")
        self.assertEqual(response.status_code, 401)

    def test_login_requires_valid_csrf_and_password(self):
        token = self._csrf()
        denied = self.client.post(
            "/api/dashboard/login",
            json={"password": "wrong"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(denied.status_code, 401)

        token = self._csrf()
        accepted = self.client.post(
            "/api/dashboard/login",
            json={"password": "test-dashboard-password"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.get_json()["ok"])

    def test_authenticated_user_can_read_metrics(self):
        token = self._csrf()
        login = self.client.post(
            "/api/dashboard/login",
            json={"password": "test-dashboard-password"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(login.status_code, 200)

        response = self.client.get("/api/dashboard/status")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["guild_count"], 1)
        self.assertEqual(response.get_json()["guilds"][0]["name"], "Test server")

    def test_dashboard_is_disabled_without_password(self):
        with patch.dict(os.environ, {"DASHBOARD_PASSWORD": "", "DASHBOARD_SESSION_SECRET": "test-session-secret"}):
            response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
