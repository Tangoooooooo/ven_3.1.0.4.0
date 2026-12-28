"""Integrazione opzionale DAO (Osservatorio dei Cittadini sulle Piene).

La fonte è isolata: credenziali assenti o API non disponibile non interrompono
l'acquisizione ARPAV/FVG. Le stazioni sono ammesse tramite allowlist verificata;
non si deduplica per solo nome del fiume.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

LOG = logging.getLogger("monitor-idrico.dao")
BASE_URL = "https://www.amicoalpiorientali.eu/CoDataService/api"
NETWORK_ID = 2
MEASURE_TYPE_ID = 6
TIMEZONE = ZoneInfo("Europe/Rome")
TIMEOUT = (8, 25)
BATCH_SIZE = 10

# Punti DAO verificati e approvati. Esclusi deliberatamente:
# 687 (duplicato ARPAV Ponte di Piave), 9243 (duplicato FVG Latisana),
# 1168 (Eraclea esclusa), 10368 (nessuna misura nel test), 10185/10215
# (associazione sensore idrometrico non confermata), 10157 è incluso.
DAO_STATION_ALLOWLIST = {
    417, 418, 1156, 9241, 10225, 1154, 1173, 1167,
    1155, 1003, 1169, 1171, 1161, 10174, 1037, 1217,
    10224, 9244, 1159, 10153, 10159, 10151, 10149,
    10155, 10150, 10162, 10148, 10307, 10367, 10222,
    10172, 10157,
}


def _normalise_token(payload: str) -> str:
    value = payload.strip()
    if value.startswith('"') and value.endswith('"'):
        import json
        value = json.loads(value)
    value = str(value).strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    if not value:
        raise ValueError("Login DAO: token vuoto")
    return value


def _timestamp(value):
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M:%S.%f", "%d/%m/%Y %H:%M:%S"):
        try:
            parsed = datetime.strptime(raw.replace("Z", ""), fmt)
            return parsed.replace(tzinfo=TIMEZONE)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TIMEZONE)
        return parsed.astimezone(TIMEZONE)
    except ValueError:
        return None


def _pick(row, *keys):
    if not isinstance(row, dict):
        return None
    normal = {str(k).casefold().replace("_", "").replace("-", ""): v
              for k, v in row.items()}
    for key in keys:
        value = normal.get(key.casefold().replace("_", "").replace("-", ""))
        if value is not None:
            return value
    return None


def _json_list(payload, label):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "items", "stations", "measures", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    raise ValueError(f"Risposta DAO non valida per {label}: lista assente")


def _login(session, username, password):
    response = session.post(
        f"{BASE_URL}/Auth/login",
        data={"userName": username, "password": password},
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return _normalise_token(response.text)


def _request_json(session, path, token, params=None):
    response = session.get(
        f"{BASE_URL}{path}",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def _station_metadata(session, token):
    rows = _json_list(_request_json(session, "/stations", token), "/stations")
    return {
        int(_pick(row, "id")): row
        for row in rows
        if isinstance(row, dict) and _pick(row, "id") is not None
    }


def _network_hydrometric_ids(session, token):
    rows = _json_list(
        _request_json(session, f"/networks/{NETWORK_ID}/stations", token),
        "/networks/{id}/stations",
    )
    return {
        int(_pick(row, "idStazione", "stationId"))
        for row in rows
        if isinstance(row, dict)
        and str(_pick(row, "idTipoDato", "dataTypeId")) == str(MEASURE_TYPE_ID)
        and _pick(row, "idStazione", "stationId") is not None
    }


def _measurement_rows(payload):
    return _json_list(payload, "/measures/6")


def _parse_measure(row):
    station_id = _pick(row, "idstazione", "stationId", "id_station")
    value = _pick(row, "valore", "value", "misura", "vm")
    stamp = _pick(row, "dataora", "dateTime", "timestamp", "data_ora", "dt")
    if station_id is None or value is None:
        return None
    try:
        station_id = int(station_id)
        value = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    if not (-float("inf") < value < float("inf")):
        return None
    parsed_time = _timestamp(stamp)
    if parsed_time is None:
        return None
    return station_id, parsed_time, value


def collect_dao(session, token, station_ids, station_rows, start, end):
    """Scarica piccoli gruppi; seleziona le due misure più recenti per stazione."""
    observations = {}
    ordered_ids = sorted(station_ids)
    for offset in range(0, len(ordered_ids), BATCH_SIZE):
        batch = ordered_ids[offset:offset + BATCH_SIZE]
        payload = _request_json(
            session, f"/measures/{MEASURE_TYPE_ID}", token,
            params={
                "stationIDs": ",".join(str(item) for item in batch),
                "startDate": start.strftime("%Y-%m-%d %H:%M:%S"),
                "endDate": end.strftime("%Y-%m-%d %H:%M:%S"),
                "format": "JSON",
            },
        )
        for raw in _measurement_rows(payload):
            parsed = _parse_measure(raw)
            if parsed is None:
                continue
            station_id, stamp, value = parsed
            if station_id not in station_ids:
                continue
            observations.setdefault(station_id, []).append((stamp, value))

    output = []
    for station_id in sorted(station_ids):
        samples = sorted(observations.get(station_id, []), key=lambda item: item[0])
        if not samples:
            continue
        meta = station_rows.get(station_id, {})
        latest_time, latest_value = samples[-1]
        previous_value = samples[-2][1] if len(samples) > 1 else None
        name = str(_pick(meta, "codice", "descr", "name") or f"Stazione DAO {station_id}").strip()
        if name.endswith(" - (DAO)"):
            name = name[:-8].rstrip()
        river = str(_pick(meta, "corsoAcqua", "waterBody", "fiume", "bacino") or name).strip()
        output.append({
            "reg": "AUTORITÀ DI BACINO DISTRETTUALE DELLE ALPI ORIENTALI",
            "fonte": "DAO",
            "key": f"DAO_{station_id}",
            "nome": name,
            "fiume": river,
            "sensore": "Livello idrometrico",
            "val": latest_value,
            "prev": previous_value,
            "ora": latest_time.strftime("%d/%m/%y %H:%M"),
            "s1": None, "s2": None, "s3": None, "s4": None, "s0": None,
            "unit": "m",
        })
    return output


def get_dao_all(prefs=None):
    """Restituisce (stazioni, stato); non propaga errori di rete/autenticazione."""
    username = os.getenv("DAO_USERNAME", "").strip()
    password = os.getenv("DAO_PASSWORD", "")
    if not username or not password:
        return [], "DAO: non configurato (secrets DAO_USERNAME/DAO_PASSWORD assenti)"

    session = requests.Session()
    session.headers.update({
        "User-Agent": "MonitorIdrico/DAO-integration",
        "Accept": "application/json",
    })
    try:
        token = _login(session, username, password)
        network_ids = _network_hydrometric_ids(session, token)
        station_rows = _station_metadata(session, token)
        approved = DAO_STATION_ALLOWLIST.intersection(network_ids).intersection(station_rows)
        if not approved:
            return [], "DAO: nessuna stazione approvata con sensore idrometrico associato"
        end = datetime.now(TIMEZONE).replace(tzinfo=None)
        start = end - timedelta(hours=48)
        results = collect_dao(session, token, approved, station_rows, start, end)
        return results, (
            f"DAO: {len(results)} stazioni con misure recenti "
            f"({len(approved)} punti approvati interrogati)"
        )
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        LOG.warning("DAO non disponibile; continuo con ARPAV/FVG: %s", exc)
        return [], f"DAO: errore temporaneo ({type(exc).__name__})"
    finally:
        session.close()
