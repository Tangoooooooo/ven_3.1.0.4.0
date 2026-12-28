import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from dao_module import (
    DAO_STATION_ALLOWLIST, _parse_measure, _timestamp,
    collect_dao, _network_hydrometric_ids,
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

    def test_parse_measure_preserves_negative_values(self):
        parsed = _parse_measure({
            "idstazione": 687, "dataora": "2026-12-28 14:00:00", "valore": "-3.021"
        })
        self.assertEqual(parsed[0], 687)
        self.assertEqual(parsed[2], -3.021)

    def test_timestamp_handles_local_api_format(self):
        result = _timestamp("2026-12-28 14:00:00")
        self.assertEqual(result.tzinfo, ZoneInfo("Europe/Rome"))

    def test_collect_sorts_and_selects_latest_two_values(self):
        session = FakeSession()
        rows = collect_dao(
            session, "test-token", {418},
            {418: {"codice": "Pramaggiore - (DAO)"}},
            datetime(2026, 12, 27), datetime(2026, 12, 28, 14),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "DAO_418")
        self.assertEqual(rows[0]["nome"], "Pramaggiore - (DAO)")
        self.assertEqual(rows[0]["val"], 6.849)
        self.assertEqual(rows[0]["prev"], 6.850)
        self.assertEqual(rows[0]["unit"], "m")
        self.assertEqual(len(session.calls), 1)


if __name__ == "__main__":
    unittest.main()
