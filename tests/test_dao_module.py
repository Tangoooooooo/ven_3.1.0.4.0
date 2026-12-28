import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

from dao_module import (
    DAO_STATION_ALLOWLIST, _parse_measure, _timestamp,
    collect_dao, _network_hydrometric_ids, _get_or_login,
)


class FakeSession:
    def __init__(self):
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append((url, params))
        class Response:
            def raise_for_status(self): pass
            def json(self):
                return [
                    {"idstazione": 418, "dataora": "2026-12-28 14:00:00", "valore": "6.849"},
                    {"idstazione": 418, "dataora": "2026-12-28 13:45:00", "valore": "6.850"},
                    {"idstazione": 687, "dataora": "2026-12-28 14:00:00", "valore": "-3.021"},
                ]
        return Response()


class DaoModuleTests(unittest.TestCase):
    def test_allowlist_keeps_confirmed_and_excludes_known_duplicates(self):
        self.assertIn(10157, DAO_STATION_ALLOWLIST)  # Chiampo ad Arzignano
        self.assertIn(10225, DAO_STATION_ALLOWLIST)  # Muson dei Sassi a Loreggia
        self.assertIn(9244, DAO_STATION_ALLOWLIST)   # Volta di Latisana
        self.assertIn(1159, DAO_STATION_ALLOWLIST)   # Ponte dei Granatieri
        self.assertNotIn(687, DAO_STATION_ALLOWLIST)
        self.assertNotIn(9243, DAO_STATION_ALLOWLIST)
        self.assertNotIn(1168, DAO_STATION_ALLOWLIST)
        self.assertNotIn(10185, DAO_STATION_ALLOWLIST)
        self.assertNotIn(10215, DAO_STATION_ALLOWLIST)

    def test_network_station_ids_are_read_from_nested_station_object(self):
        class Response:
            def raise_for_status(self): pass
            def json(self):
                return [
                    {"extcode": "875000", "idnetwork": "2",
                     "station": {"id": 1156, "codice": "Piave a Cortellazzo"}},
                    {"extcode": "PT.TG.02", "idnetwork": "2",
                     "station": {"id": "9240", "codice": "PT.TG.02"}},
                    {"extcode": "bad", "idnetwork": "2",
                     "station": {"id": "non-numerico"}},
                ]
        class Session:
            def get(self, *args, **kwargs): return Response()
        self.assertEqual(_network_hydrometric_ids(Session(), "token"), {1156, 9240})

    def test_parse_measure_preserves_negative_values(self):
        parsed = _parse_measure({
            "idstazione": 687, "dataora": "2026-12-28 14:00:00", "valore": "-3.021"
        })
        self.assertEqual(parsed[0], 687)
        self.assertEqual(parsed[2], -3.021)

    def test_timestamp_handles_local_api_format(self):
        result = _timestamp("2026-12-28 14:00:00")
        self.assertEqual(result.tzinfo, ZoneInfo("Europe/Rome"))

    def test_cached_token_is_reused_when_valid(self):
        session = object()
        with patch("dao_module._load_cached_token", return_value="cached-token") as load, patch("dao_module._token_is_valid", return_value=True), patch("dao_module._login") as login, patch("dao_module._save_cached_token") as save:
            token = _get_or_login(session, "user", "password")
        self.assertEqual(token, "cached-token")
        load.assert_called_once_with(session)
        login.assert_not_called()
        save.assert_not_called()

    def test_invalid_cached_token_triggers_one_login_and_save(self):
        session = object()
        with patch("dao_module._load_cached_token", return_value="expired-token"), patch("dao_module._token_is_valid", return_value=False), patch("dao_module._login", return_value="fresh-token") as login, patch("dao_module._save_cached_token") as save:
            token = _get_or_login(session, "user", "password")
        self.assertEqual(token, "fresh-token")
        login.assert_called_once_with(session, "user", "password")
        save.assert_called_once_with(session, "fresh-token")
    def test_collect_sorts_and_selects_latest_two_values(self):
        session = FakeSession()
        rows = collect_dao(
            session, "test-token", {418},
            {418: {"codice": "Pramaggiore - (DAO)"}},
            datetime(2026, 12, 27), datetime(2026, 12, 28, 14),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "DAO_418")
        self.assertEqual(rows[0]["nome"], "Pramaggiore")
        self.assertEqual(rows[0]["val"], 6.849)
        self.assertEqual(rows[0]["prev"], 6.850)
        self.assertEqual(rows[0]["unit"], "m")
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()
