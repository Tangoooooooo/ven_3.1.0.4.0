import unittest
from unittest.mock import Mock

from tools.poll_portal_notifications import attachment_rows, event_from, fetch_rows


class PortalPollTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
