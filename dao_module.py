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
# (associazione sensore idrometrico non confermata), 1160 (Retrone a Creazzo)
# e 10175 (Alpone a San Bonifacio) esclusi come duplicati ARPAV; 10157 è incluso.
DAO_STATION_ALLOWLIST = {
    417, 418, 1156, 9241, 10225, 1154, 1173, 1167,
    1155, 1003, 1169, 1171, 1161, 10174, 1037, 1217,
    10224, 9244, 1159, 10153, 10159, 10151, 10149,
    10155, 10150, 10162, 10148, 10307, 10367, 10222,
    10172, 10157,
    419, 1158, 1164, 1165, 1166, 1218, 10036, 10038, 10039,
    10040, 10152, 10154, 10158, 10160, 10161, 10163, 10166,
    10173, 10041, 9242,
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


def _cloudflare_token_request(session, method, path, token=None):
    """Legge/scrive il token DAO nel D1 del Worker, protetto da SYNC_SECRET."""
    worker_url = os.getenv("CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
    sync_secret = os.getenv("CLOUDFLARE_SYNC_SECRET", "").strip()
    if not worker_url or not sync_secret:
        return None
    response = session.request(
        method, f"{worker_url}{path}",
        headers={"Authorization": f"Bearer {sync_secret}"},
        json={"token": token} if token is not None else None,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def _load_cached_token(session):
    try:
        result = _cloudflare_token_request(session, "GET", "/internal/dao-token")
        token = result.get("token") if isinstance(result, dict) else None
        return str(token).strip() if token else None
    except (requests.RequestException, ValueError, AttributeError) as exc:
        # Worker route assente/non raggiungibile: login standard, senza bloccare DAO.
        LOG.info("Cache token DAO Cloudflare non disponibile (%s)", type(exc).__name__)
        return None


def _save_cached_token(session, token):
    try:
        _cloudflare_token_request(session, "POST", "/internal/dao-token", token)
        return True
    except (requests.RequestException, ValueError, AttributeError) as exc:
        LOG.warning("Salvataggio token DAO su Cloudflare non riuscito (%s)", type(exc).__name__)
        return False


def _token_is_valid(session, token):
    response = session.get(
        f"{BASE_URL}/Auth/token/valid",
        headers={"Authorization": f"Bearer {token}"},
        timeout=TIMEOUT,
    )
    if response.status_code in (401, 403):
        return False
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, bool):
        return payload
    if isinstance(payload, dict):
        for key in ("valid", "isValid", "is_valid", "success"):
            if key in payload and isinstance(payload[key], bool):
                return payload[key]
    return True


def _get_or_login(session, username, password, force_login=False):
    token = None if force_login else _load_cached_token(session)
    if token:
        try:
            if _token_is_valid(session, token):
                LOG.info("Token DAO riutilizzato dalla cache Cloudflare")
                return token
        except requests.RequestException as exc:
            # Un controllo non riuscito non deve impedire il tentativo di login.
            LOG.warning("Verifica token DAO non riuscita (%s); rinnovo autenticazione", type(exc).__name__)
    token = _login(session, username, password)
    _save_cached_token(session, token)
    return token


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
    result = {
        int(_pick(row, "id")): row
        for row in rows
        if isinstance(row, dict) and _pick(row, "id") is not None
    }
    sample_keys = sorted({str(key) for row in rows[:3] if isinstance(row, dict) for key in row})
    LOG.info(
        "DAO diagnostica anagrafica: righe=%d, ID validi=%d, campi_esempio=%s",
        len(rows), len(result), sample_keys,
    )
    return result


def _network_hydrometric_ids(session, token):
    rows = _json_list(
        _request_json(session, f"/networks/{NETWORK_ID}/stations", token),
        "/networks/{id}/stations",
    )
    type_values = sorted({
        str(_pick(row, "idTipoDato", "dataTypeId"))
        for row in rows if isinstance(row, dict)
        and _pick(row, "idTipoDato", "dataTypeId") is not None
    })
    sample_keys = sorted({str(key) for row in rows[:3] if isinstance(row, dict) for key in row})
    # Mostra solo i tre campi strutturali restituiti dall'API, mai header/token.
    # I valori sono limitati e servono a capire se "station" è ID, codice o oggetto.
    sample_links = []
    for row in rows[:5]:
        if not isinstance(row, dict):
            continue
        sample_links.append({
            key: str(row.get(key))[:120]
            for key in ("extcode", "idnetwork", "station")
            if key in row
        })
    network_values = sorted({
        str(row.get("idnetwork"))[:80]
        for row in rows if isinstance(row, dict) and row.get("idnetwork") is not None
    })[:20]
    # L'endpoint /networks/{id}/stations restituisce la relazione con
    # "station" annidata, non idTipoDato/dataTypeId. Il tipo idrometrico
    # è imposto successivamente interrogando esclusivamente /measures/6.
    ids = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        station = _pick(row, "station")
        station_id = _pick(station, "id") if isinstance(station, dict) else None
        if station_id is None:
            station_id = _pick(row, "idStazione", "stationId")
        if station_id is not None:
            try:
                ids.add(int(station_id))
            except (TypeError, ValueError):
                continue
    LOG.info(
        "DAO diagnostica rete: righe=%d, tipi_dato=%s, ID_stazioni_rete=%d, "
        "idnetwork_distinti=%s, campi_esempio=%s, relazioni_esempio=%s",
        len(rows), type_values, len(ids), network_values, sample_keys, sample_links,
    )
    return ids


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


def _collect_all(session, token):
    network_ids = _network_hydrometric_ids(session, token)
    station_rows = _station_metadata(session, token)
    allow_network = DAO_STATION_ALLOWLIST.intersection(network_ids)
    approved = allow_network.intersection(station_rows)
    LOG.info(
        "DAO diagnostica filtro: allowlist=%d, rete_idrometrica=%d, "
        "intersezione_allowlist_rete=%d, anagrafica=%d, approvate_finali=%d",
        len(DAO_STATION_ALLOWLIST), len(network_ids), len(allow_network),
        len(station_rows), len(approved),
    )
    if not approved:
        return [], "DAO: nessuna stazione approvata con sensore idrometrico associato"
    end = datetime.now(TIMEZONE).replace(tzinfo=None)
    start = end - timedelta(hours=48)
    results = collect_dao(session, token, approved, station_rows, start, end)
    return results, (
        f"DAO: {len(results)} stazioni con misure recenti "
        f"({len(approved)} punti approvati interrogati)"
    )


def get_dao_all(prefs=None):
    """Restituisce (stazioni, stato); riutilizza il token D1 e rinnova solo se non valido."""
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
        token = _get_or_login(session, username, password)
        try:
            return _collect_all(session, token)
        except requests.HTTPError as exc:
            # Se il token scade tra il controllo e le chiamate ai dati,
            # rinnova una sola volta e ripete l'acquisizione.
            if getattr(exc.response, "status_code", None) not in (401, 403):
                raise
            LOG.info("Token DAO rifiutato durante l'acquisizione; rinnovo una volta")
            token = _get_or_login(session, username, password, force_login=True)
            return _collect_all(session, token)
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        LOG.warning("DAO non disponibile; continuo con ARPAV/FVG: %s", type(exc).__name__)
        return [], f"DAO: errore temporaneo ({type(exc).__name__})"
    finally:
        session.close()
