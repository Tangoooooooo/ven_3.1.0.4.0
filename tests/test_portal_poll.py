import unittest
from unittest.mock import Mock, patch

import requests

from tools.poll_portal_notifications import (
    attachment_rows, event_from, fetch_rows, _deliver_pending_signal_test,
    _safe_auth_error, _apply_cached_session, _clear_cached_session,
    _fetch_events_with_renewal,
)


class PortalPollTests(unittest.TestCase):
    def test_expired_cached_session_is_fully_cleared_before_relogin(self):
        session = Mock()
        session.headers = {"Accept": "application/json", "Authorization": "Bearer expired-token"}
        session.cookies = Mock()
        _clear_cached_session(session)
        self.assertNotIn("Authorization", session.headers)
        session.cookies.clear.assert_called_once_with()

    @patch("tools.poll_portal_notifications._fetch_events")
    def test_cached_session_401_clears_old_auth_then_relogs_and_resumes(self, fetch_events):
        session = Mock()
        session.headers = {"Accept": "application/json"}
        session.cookies = requests.cookies.RequestsCookieJar()
        _apply_cached_session(session, "expired-token", "expired-cookie")

        unauthorized = requests.Response()
        unauthorized.status_code = 401
        unauthorized.url = "https://www.amicoalpiorientali.eu/api/segnalaziones"
        fetch_events.side_effect = [
            requests.HTTPError("401", response=unauthorized),
            [{"event_id": "segnalazione:5:123"}],
        ]

        login_response = Mock()
        login_response.ok = True
        login_response.json.return_value = {"id_token": "fresh-token"}

        def login_post(*args, **kwargs):
            self.assertNotIn("Authorization", session.headers)
            self.assertFalse(session.cookies)
            session.cookies.set(
                "sl-session", "fresh-cookie",
                domain="www.amicoalpiorientali.eu", path="/",
            )
            return login_response

        session.post.side_effect = login_post

        result = _fetch_events_with_renewal(
            session, "2026-12-01T00:00:00+00:00",
            used_cache=True, username="portal-user", password="portal-pass",
            dry_run=True,
        )

        self.assertEqual(result, [{"event_id": "segnalazione:5:123"}])
        self.assertEqual(session.post.call_count, 1)
        self.assertEqual(session.post.call_args.args[0].rsplit("/", 1)[-1], "authenticate")
        self.assertEqual(session.headers["Authorization"], "Bearer fresh-token")
        self.assertEqual(
            session.cookies.get("sl-session", domain="www.amicoalpiorientali.eu", path="/"),
            "fresh-cookie",
        )
        self.assertEqual(fetch_events.call_count, 2)

    def test_auth_error_diagnostics_redact_credentials_and_tokens(self):
        response = Mock()
        response.status_code = 401
        response.headers = {
            "Content-Type": "application/json; charset=utf-8",
            "X-Request-ID": "req-safe-123",
        }
        response.json.return_value = {
            "message": "Login failed for user@example.com",
            "error": "password=secret-pass token=eyJhbGciOi.test.signature",
        }
        summary = _safe_auth_error(response, "user@example.com", "secret-pass")
        self.assertIn("HTTP 401", summary)
        self.assertIn("Content-Type=application/json", summary)
        self.assertIn("req-safe-123", summary)
        self.assertNotIn("user@example.com", summary)
        self.assertNotIn("secret-pass", summary)
        self.assertNotIn("eyJhbGciOi", summary)
        self.assertIn("[redatto]", summary)

    def test_zero_coordinates_are_preserved(self):
        event = event_from("segnalazione", 4, {
            "id": 12, "latitudine": 0, "longitudine": 0,
            "categoria": "Idraulica", "titolo": "Livello alto",
        })
        self.assertEqual(event["latitudine"], 0)
        self.assertEqual(event["longitudine"], 0)

    def test_attachments_accept_https_and_resolve_relative_urls(self):
        files = attachment_rows([
            {"url": "/files/photo.jpg", "name": "photo.jpg"},
            {"url": "http://insecure.example/file.jpg"},
            {"url": "javascript:alert(1)"},
            {"url": "https://cdn.example/photo2.jpg"},
        ])
        self.assertEqual(len(files), 2)
        self.assertEqual(files[0]["url"], "https://www.amicoalpiorientali.eu/files/photo.jpg")
        self.assertEqual(files[1]["url"], "https://cdn.example/photo2.jpg")

    def test_fetch_rows_paginates_and_deduplicates(self):
        session = Mock()
        first = Mock()
        first.json.return_value = {"content": [{"id": i} for i in range(100)], "totalPages": 2}
        first.headers = {}
        second = Mock()
        second.json.return_value = {"content": [{"id": 99}, {"id": 100}], "totalPages": 2}
        second.headers = {}
        session.get.side_effect = [first, second]
        rows = fetch_rows(session, "/segnalaziones", {"uomId.equals": 4})
        self.assertEqual(len(rows), 101)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["page"], 0)
        self.assertEqual(session.get.call_args_list[1].kwargs["params"]["page"], 1)

    def test_pending_signal_test_uses_latest_real_signal_and_dedicated_endpoint(self):
        import unittest.mock as mock
        worker_url = "https://worker.example"
        secret = "sync-secret"
        request_response = Mock()
        request_response.json.return_value = {"request": {"request_id": "req-1"}}
        request_response.raise_for_status.return_value = None
        result_response = Mock()
        result_response.json.return_value = {"ok": True, "delivered": 2, "users": 2}
        result_response.raise_for_status.return_value = None
        events = [
            {"event_id": "segnalazione:4:old", "kind": "segnalazione", "data": "2026-12-01"},
            {"event_id": "allarme:4:alarm", "kind": "allarme", "data": "2026-12-30"},
            {"event_id": "segnalazione:4:new", "kind": "segnalazione", "data": "2026-12-29"},
        ]
        with mock.patch("tools.poll_portal_notifications.requests.get", return_value=request_response) as get, \
             mock.patch("tools.poll_portal_notifications.requests.post", return_value=result_response) as post:
            tested_event_id = _deliver_pending_signal_test(worker_url, secret, events)
        self.assertEqual(tested_event_id, "segnalazione:4:new")
        self.assertIn("/internal/portal-test-request", get.call_args.args[0])
        self.assertIn("/internal/portal-test-result", post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs["json"]["request_id"], "req-1")
        self.assertEqual(post.call_args.kwargs["json"]["event"]["event_id"], "segnalazione:4:new")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer sync-secret")

    def test_pending_signal_test_sends_null_when_no_validated_signal_exists(self):
        import unittest.mock as mock
        request_response = Mock()
        request_response.json.return_value = {"request": {"request_id": "req-2"}}
        request_response.raise_for_status.return_value = None
        result_response = Mock()
        result_response.json.return_value = {"ok": True, "delivered": 0}
        result_response.raise_for_status.return_value = None
        with mock.patch("tools.poll_portal_notifications.requests.get", return_value=request_response), \
             mock.patch("tools.poll_portal_notifications.requests.post", return_value=result_response) as post:
            tested_event_id = _deliver_pending_signal_test("https://worker.example", "secret", [{"kind": "allarme"}])
        self.assertIsNone(tested_event_id)
        self.assertIsNone(post.call_args.kwargs["json"]["event"])


if __name__ == "__main__":
    unittest.main()
