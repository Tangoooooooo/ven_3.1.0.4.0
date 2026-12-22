"""Fan-out degli avvisi idrometrici con preferenze e storico isolati per utente.

Il modulo non effettua chiamate di rete: il chiamante fornisce i callback.
"""
from __future__ import annotations

from typing import Callable, Iterable, Mapping, Any


def dispatch_user_alerts(
    stations: Iterable[Mapping[str, Any]],
    users: Iterable[Mapping[str, Any]],
    load_user_state: Callable[[str], dict],
    save_user_state: Callable[[str, dict], None],
    send_message: Callable[[str, str], None],
    *,
    match_filters: Callable[[str, list], bool],
    apply_overrides: Callable[[Mapping[str, Any], dict], dict],
    calculate_level: Callable[[float, float | None, float | None, float | None], int],
    format_message: Callable[[Mapping[str, Any], dict, int, int, str], str],
    to_number: Callable[[Any], float | None],
) -> dict:
    """Invia le transizioni pertinenti e aggiorna uno storico indipendente per utente.

    Il profilo utente deve avere telegram_id (o id) e prefs. Gli utenti senza
    identificativo valido o con preferenze malformate vengono ignorati.
    """
    summary = {"users": 0, "alerts": 0, "errors": 0}
    station_rows = list(stations)

    for profile in users:
        user_id = str(profile.get("telegram_id") or profile.get("id") or "").strip()
        prefs = profile.get("prefs")
        if not user_id or not isinstance(prefs, dict):
            summary["errors"] += 1
            continue

        filters = prefs.get("filtri", [])
        custom = prefs.get("soglie_manuali", {})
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
            if not match_filters(label, filters):
                continue

            thresholds = apply_overrides(item, custom)
            if not any(thresholds.get(key) is not None for key in ("s1", "s2", "s3")):
                continue

            new_level = calculate_level(
                value, thresholds.get("s1"), thresholds.get("s2"), thresholds.get("s3")
            )
            key = str(item.get("key") or "")
            if not key:
                continue
            previous = user_state.get(key, {})
            old_level = int(previous.get("livello", 0) or 0)
            was_monitored = bool(previous.get("monitorata", False))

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
                    # Non aggiornare lo storico se Telegram non ha accettato l'invio:
                    # il ciclo successivo potrà ritentare la notifica.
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
