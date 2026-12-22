import unittest

from multiuser import dispatch_user_alerts


def match_filters(label, filters):
    return not filters or any(value.casefold() in label.casefold() for value in filters)


def overrides(item, custom):
    result = {key: item.get(key) for key in ("s1", "s2", "s3")}
    for station, values in custom.items():
        if station.casefold() in (item.get("nome", "") + " " + item.get("fiume", "")).casefold():
            if isinstance(values, dict):
                result.update({k: v for k, v in values.items() if k in result and v is not None})
    return result


def level(value, s1, s2, s3):
    result = 0
    for number, threshold in enumerate((s1, s2, s3), 1):
        if threshold is not None and value >= threshold:
            result = number
    return result


def format_message(item, thresholds, old, new, tendency):
    return f"{item['key']}:{old}->{new}:{tendency}"


def number(value):
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class MultiuserDispatchTests(unittest.TestCase):
    def setUp(self):
        self.stations = [{
            "key": "VEN_1", "nome": "Adige", "fiume": "Adige",
            "sensore": "Livello", "val": 2.4, "prev": 2.2, "ora": "oggi",
            "s1": 1.0, "s2": 2.0, "s3": 3.0,
        }]
        self.states = {
            "101": {"VEN_1": {"livello": 1, "monitorata": True, "val": 1.5}},
            "202": {"VEN_1": {"livello": 0, "monitorata": True, "val": 1.0}},
        }
        self.sent = []

    def dispatch(self, users):
        return dispatch_user_alerts(
            self.stations, users,
            lambda user: self.states.get(user, {}).copy(),
            lambda user, state: self.states.__setitem__(user, state),
            lambda user, message: self.sent.append((user, message)),
            match_filters=match_filters,
            apply_overrides=overrides,
            calculate_level=level,
            format_message=format_message,
            to_number=number,
        )

    def test_alerts_are_independent_by_user(self):
        users = [
            {"telegram_id": "101", "prefs": {"filtri": ["Adige"], "soglie_manuali": {}}},
            {"telegram_id": "202", "prefs": {"filtri": ["Piave"], "soglie_manuali": {}}},
        ]
        result = self.dispatch(users)
        self.assertEqual(result["alerts"], 1)
        self.assertEqual([user for user, _ in self.sent], ["101"])
        self.assertEqual(self.states["101"]["VEN_1"]["livello"], 2)
        self.assertEqual(self.states["202"]["VEN_1"]["livello"], 0)

    def test_personal_thresholds_are_applied_per_user(self):
        self.states["101"]["VEN_1"]["livello"] = 0
        users = [
            {"telegram_id": "101", "prefs": {"filtri": [], "soglie_manuali": {"Adige": {"s1": 2.5, "s2": 2.8, "s3": 3.2}}}},
            {"telegram_id": "202", "prefs": {"filtri": [], "soglie_manuali": {}}},
        ]
        self.dispatch(users)
        self.assertEqual([user for user, _ in self.sent], ["202"])

    def test_newly_selected_station_does_not_send_false_alert(self):
        self.states["303"] = {}
        self.dispatch([{"telegram_id": "303", "prefs": {"filtri": [], "soglie_manuali": {}}}])
        self.assertEqual(self.sent, [])
        self.assertTrue(self.states["303"]["VEN_1"]["monitorata"])


if __name__ == "__main__":
    unittest.main()
