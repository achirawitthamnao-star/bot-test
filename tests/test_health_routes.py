"""Regression tests for the bot availability and Discord readiness routes."""

from __future__ import annotations

import unittest

import keep_alive


class HealthRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = keep_alive.app.test_client()
        self.addCleanup(keep_alive.set_readiness_check, None)

    def assert_bot_health_response(self, path: str) -> None:
        response = self.client.get(path)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data(as_text=True), "I am alive!")
        self.assertEqual(response.mimetype, "text/plain")

    def test_bot_health_paths_return_exact_plain_text_response(self) -> None:
        self.assert_bot_health_response("/bot")
        self.assert_bot_health_response("/bot/")

    def test_discord_readiness_reports_disconnected_and_connected_states(self) -> None:
        keep_alive.set_readiness_check(lambda: False)
        disconnected = self.client.get("/bot/ready")

        self.assertEqual(disconnected.status_code, 503)
        self.assertEqual(
            disconnected.get_json(),
            {"discord_connected": False, "status": "not_ready"},
        )

        keep_alive.set_readiness_check(lambda: True)
        connected = self.client.get("/bot/ready")

        self.assertEqual(connected.status_code, 200)
        self.assertEqual(
            connected.get_json(),
            {"discord_connected": True, "status": "ready"},
        )

    def test_readiness_changes_do_not_change_bot_health_response(self) -> None:
        for readiness in (False, True):
            with self.subTest(discord_connected=readiness):
                keep_alive.set_readiness_check(lambda: readiness)
                self.assert_bot_health_response("/bot")
                self.assert_bot_health_response("/bot/")


if __name__ == "__main__":
    unittest.main()
