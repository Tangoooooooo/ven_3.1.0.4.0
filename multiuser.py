"""Fan-out degli avvisi idrometrici con preferenze e storico isolati per utente."""
from __future__ import annotations

import inspect
from typing import Callable, Iterable, Mapping, Any


def _call_level_fn(calc_fn: Callable, value: float, thresholds: Mapping[str, Any]) -> int:
    s1 = thresholds.get("s1")
    s2 = thresholds.get("s2")
    s3 = thresholds.get("s3")
    s4 = thresholds.get("s4")
    try:
        params = inspect.signature(calc_fn).parameters
        accepts_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params.values())
        if accepts_varargs or len(params) >= 5:
            return calc_fn(value, s1, s2, s3, s4)
    except (TypeError, ValueError):
        pass
    return calc_fn(value, s1, s2, s3)


def dispatch_user_alerts(
    stations: Iterable[Mapping[str, Any]],
    users: Iterable[Mapping[str, Any]],
    load_user_state: Callable[[str], dict],
    save_user_state: Callable[[str, dict], None],
    send_message: Callable[[str, str], None],
    *,
    match_filters: Callable[[str, list], bool],
    apply_overrides: Callable[[Mapping[str, Any], dict], dict],
    calculate_level: Callable[..., int],
    format_message: Callable[[Mapping[str, Any], dict, int, int, str], str],
    to_number: Callable[[Any], float | None],
) -> dict:
    summary = {"users": 0, "alerts": 0, "errors": 0}
    station_rows = list(stations)

    for profile in users:
        user_id = str(profile.get("telegram_id") or profile.get("id") or "").strip()
        prefs = profile.get("prefs")
        if not user_id or not isinstance(prefs, dict):
            summary["errors"] += 1
            continue

        filters = prefs.get("filtri") or []
        monitor_none = prefs.get("monitor_nessuna") is True
        custom = prefs.get("soglie_manuali") or {}
        if not isinstance(filters, list):
            filters = []
        if not isinstance(custom, dict):
            custom = {}

        try:
            user_state = load_user_state(user_id)
            if not isinstance(user_state, dict):
                user_state = {}
        except Exception:
            summary["errors"] += 1
            continue

        summary["users"] += 1
        for item in station_rows:
            value = to_number(item.get("val"))
            if value is None:
                continue
            label = " ".join((
                str(item.get("nome", "")),
                str(item.get("fiume", "")),
                str(item.get("sensore", "")),
            ))
            if monitor_none or not match_filters(label, filters):
                continue

            thresholds = apply_overrides(item, custom)
            if not any(thresholds.get(k) is not None for k in ("s1", "s2", "s3", "s4")):
                continue

            key = str(item.get("key") or "")
            if not key:
                continue
            previous = user_state.get(key) or {}
            old_level = int(previous.get("livello", 0) or 0)
            was_monitored = bool(previous.get("monitorata", False))

            s0 = to_number(thresholds.get("s0"))
            raw_level = _call_level_fn(calculate_level, value, thresholds)
            if raw_level == 0 and old_level >= 1 and s0 is not None and value >= s0:
                new_level = old_level
            else:
                new_level = raw_level

            prior_value = to_number(item.get("prev"))
            if prior_value is None:
                prior_value = to_number(previous.get("val"))
            tendency = "N.D." if prior_value is None else (
                f"{'+' if value - prior_value >= 0 else '-'} {abs(value - prior_value):.3f} m"
            )

            if was_monitored and new_level != old_level:
                try:
                    send_message(user_id, format_message(
                        item, thresholds, old_level, new_level, tendency
                    ))
                    summary["alerts"] += 1
                except Exception:
                    summary["errors"] += 1
                    continue

            user_state[key] = {
                "livello": new_level,
                "monitorata": True,
                "val": value,
                "ora": item.get("ora", ""),
            }

        try:
            save_user_state(user_id, user_state)
        except Exception:
            summary["errors"] += 1

    return summary
