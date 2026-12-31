"""Polling isolato CO: lettura bacini e invio tramite Worker, dry-run predefinito."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import requests

BASE_URL = "https://www.amicoalpiorientali.eu/api"
TIMEOUT = (8, 20)
BASINS = (("ADIGE", 5), ("BRENTA", 6), ("LEMENE", 9),
          ("LIVENZA", 3), ("PIAVE", 4), ("TAGLIAMENTO", 8))


def rows_from(response: requests.Response) -> list[dict]:
    payload = response.json()
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("content", "data", "results"):
            if isinstance(payload.get(key), list):
                return [row for row in payload[key] if isinstance(row, dict)]
    raise ValueError("Formato risposta CO non riconosciuto")


def first_value(row: dict, *keys: str):
    for key in keys:
        value = row.get(key)
        if value is not None and value != "":
            return value
    return ""


def attachment_rows(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:20]:
        if isinstance(item, str):
            raw_url, name = item, "Allegato"
        elif isinstance(item, dict):
            raw_url = first_value(item, "url", "href", "downloadUrl", "fileUrl", "path", "uri")
            name = first_value(item, "nome", "name", "fileName", "filename") or "Allegato"
        else:
            continue
        if not isinstance(raw_url, str) or not raw_url.strip():
            continue
        url = urljoin("https://www.amicoalpiorientali.eu/", raw_url.strip())
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.netloc:
            continue
        result.append({"url": url, "name": str(name)[:120]})
    return result


def event_from(kind: str, basin_id: int, row: dict) -> dict | None:
    record_id = row.get("id")
    if record_id is None or str(record_id).strip() == "":
        return None
    event_id = f"{kind}:{basin_id}:{record_id}"
    attachments = first_value(row, "allegati", "fotografie", "foto", "attachments")
    latitude = first_value(row, "latitudine", "latitude", "lat")
    longitude = first_value(row, "longitudine", "longitude", "lon", "lng")
    return {
        "event_id": event_id,
        "kind": kind,
        "basin_id": basin_id,
        "data": first_value(row, "data", "dataOra", "createdDate", "date", "timestamp"),
        "comune": first_value(row, "nomeComune", "comune", "city"),
        "categoria": first_value(row, "categoria", "tipologiaSegnalazione", "category"),
        "titolo": first_value(row, "titolo", "title", "titoloSegnalazione"),
        "livello": first_value(row, "livelloAcqua", "livello", "waterLevel"),
        "note": first_value(row, "note", "descrizione", "messaggio", "description"),
        "indirizzo": first_value(row, "indirizzo", "address"),
        # Zero è una coordinata valida: non usare una selezione basata su truthiness.
        "latitudine": latitude,
        "longitudine": longitude,
        "allegati": attachment_rows(attachments),
    }


def fetch_rows(session: requests.Session, path: str, params: dict) -> list[dict]:
    page_size = 100
    page = 0
    collected: dict[str, dict] = {}
    previous_signature = None
    for _ in range(100):
        query = {**params, "page": page, "size": page_size}
        response = session.get(f"{BASE_URL}{path}", params=query, timeout=TIMEOUT)
        response.raise_for_status()
        rows = rows_from(response)
        signature = tuple(str(row.get("id", "")) for row in rows)
        for index, row in enumerate(rows):
            key = str(row.get("id", f"page{page}-row{index}"))
            collected[key] = row
        total_pages = None
        try:
            payload = response.json()
            if isinstance(payload, dict) and isinstance(payload.get("totalPages"), int):
                total_pages = payload["totalPages"]
        except ValueError:
            pass
        total_header = response.headers.get("X-Total-Count")
        if total_header and total_header.isdigit():
            total_pages = (int(total_header) + page_size - 1) // page_size
        if not rows or len(rows) < page_size or (total_pages is not None and page + 1 >= total_pages):
            break
        if signature == previous_signature:
            raise ValueError(f"Paginazione ripetuta senza avanzamento per {path}")
        previous_signature = signature
        page += 1
    else:
        raise ValueError(f"Superato limite di sicurezza paginazione per {path}")
    return list(collected.values())


def _load_cached_session(worker_url: str, sync_secret: str) -> dict | None:
    if not worker_url or not sync_secret:
        return None
    try:
        response = requests.get(
            f"{worker_url}/internal/portal-session",
            headers={"Authorization": f"Bearer {sync_secret}"},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        cached = payload.get("session") if isinstance(payload, dict) else None
        if isinstance(cached, dict) and cached.get("token") and cached.get("cookie"):
            return cached
    except (requests.RequestException, ValueError, AttributeError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        print(f"Cache sessione CO non disponibile ({type(exc).__name__}, HTTP {status or 'n/d'}): userò il login.")
    return None


def _save_cached_session(worker_url: str, sync_secret: str, token: str, cookie: str) -> None:
    if not worker_url or not sync_secret:
        return
    try:
        response = requests.post(
            f"{worker_url}/internal/portal-session",
            headers={"Authorization": f"Bearer {sync_secret}"},
            json={"token": token, "cookie": cookie},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
    except (requests.RequestException, ValueError) as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        # Il Worker restituisce solo un motivo generico/sicuro: non stampare mai token o cookie.
        reason = ""
        if response is not None:
            try:
                payload = response.json()
                raw_reason = payload.get("error", "") if isinstance(payload, dict) else ""
                if isinstance(raw_reason, str):
                    reason = " ".join(raw_reason.split())[:160]
            except ValueError:
                pass
        suffix = f": {reason}" if reason else ""
        print(f"Avviso: impossibile aggiornare la cache sessione CO ({type(exc).__name__}, HTTP {status or 'n/d'}){suffix}.")


def _report_poll_status(status: str, detail: str = "", code: str = "", basin: str = "") -> None:
    if os.getenv("PORTAL_NOTIFY_DRY_RUN", "true").strip().lower() not in {"0", "false", "no"}:
        print("DRY-RUN: avviso amministratori non inviato.")
        return
    worker_url = os.getenv("CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
    sync_secret = os.getenv("CLOUDFLARE_SYNC_SECRET", "").strip()
    if not worker_url or not sync_secret:
        print("Avviso: impossibile inviare lo stato polling agli amministratori (Worker non configurato).")
        return
    try:
        response = requests.post(
            f"{worker_url}/internal/portal-poll-status",
            headers={"Authorization": f"Bearer {sync_secret}"},
            json={"status": status, "detail": detail[:500], "code": code[:40], "basin": basin[:80]},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"Avviso: invio stato polling non riuscito ({type(exc).__name__}).")


def _safe_auth_error(response: requests.Response, username: str = "", password: str = "") -> str:
    """Riepilogo diagnostico senza stampare credenziali, cookie o token."""
    status = getattr(response, "status_code", None)
    headers = getattr(response, "headers", {}) or {}
    content_type = str(headers.get("Content-Type", "n/d")).split(";")[0][:80]
    request_id = str(headers.get("X-Request-ID") or headers.get("X-Correlation-ID") or "")[:100]
    details = []
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        payload = None
    if isinstance(payload, dict):
        for key in ("message", "error", "title", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                details.append(" ".join(value.split())[:180])
    summary = " | ".join(details)
    # Rimuove credenziali eventualmente riflesse dal server e stringhe simili a token.
    for secret in (username, password):
        if secret:
            summary = summary.replace(secret, "[redatto]")
    import re
    summary = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[redatto]", summary)
    summary = re.sub(r"(?i)(token|cookie|password|authorization)\s*[:=]\s*[^,\s]+", r"\1=[redatto]", summary)
    summary = re.sub(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", "[email redatta]", summary)
    summary = summary[:240]
    metadata = f"HTTP {status or 'n/d'}, Content-Type={content_type}"
    if request_id:
        metadata += f", request-id={request_id}"
    return metadata + (f", risposta={summary}" if summary else ", nessun messaggio JSON standard")


def _login(session: requests.Session, username: str, password: str) -> tuple[str, str]:
    response = session.post(
        f"{BASE_URL}/authenticate",
        json={"username": username, "password": password},
        timeout=TIMEOUT,
    )
    if not response.ok:
        print("Diagnostica login CO:", _safe_auth_error(response, username, password))
    response.raise_for_status()
    payload = response.json()
    token = payload.get("id_token") if isinstance(payload, dict) else None
    cookie = next((c.value for c in session.cookies if c.name == "sl-session"), None)
    if not isinstance(token, str) or not token.strip() or not cookie:
        raise ValueError("Login CO senza token o cookie di sessione")
    return token.strip(), cookie


def _apply_cached_session(session: requests.Session, token: str, cookie: str) -> None:
    session.headers["Authorization"] = f"Bearer {token}"
    session.cookies.set("sl-session", cookie, domain="www.amicoalpiorientali.eu", path="/")


def _clear_cached_session(session: requests.Session) -> None:
    """Rimuove ogni residuo della sessione scaduta prima del login pulito."""
    session.headers.pop("Authorization", None)
    session.cookies.clear()


def _fetch_events_with_renewal(
    session: requests.Session,
    since: str,
    *,
    used_cache: bool,
    username: str,
    password: str,
    worker_url: str = "",
    sync_secret: str = "",
    dry_run: bool = True,
) -> list[dict]:
    """Legge gli eventi e rinnova una sola volta una sessione in cache scaduta."""
    try:
        return _fetch_events(session, since)
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)
        if status != 401 or not used_cache:
            raise
        print("401: sessione CO scaduta. Rinnovo una sola volta.")
        _clear_cached_session(session)
        token, cookie = _login(session, username, password)
        _apply_cached_session(session, token, cookie)
        if not dry_run:
            _save_cached_session(worker_url, sync_secret, token, cookie)
        return _fetch_events(session, since)


def _fetch_events(session: requests.Session, since: str) -> list[dict]:
    events: list[dict] = []
    for basin_name, basin_id in BASINS:
        for kind, path, params in (
            ("segnalazione", "/segnalaziones", {
                "uomId.equals": basin_id, "data.greaterThan": since,
                "validazione.equals": "true", "comuneId.equals": "",
                "page": -1, "size": 999,
            }),
            ("allarme", "/allarmes", {
                "uomId.equals": basin_id, "valido.equals": "true",
                "page": -1, "size": 999,
            }),
        ):
            try:
                rows = fetch_rows(session, path, params)
            except requests.RequestException as exc:
                setattr(exc, "portal_basin", basin_name)
                raise
            for row in rows:
                event = event_from(kind, basin_id, row)
                if event:
                    events.append(event)
        print(f"{basin_name}: lettura completata")
    unique = {event["event_id"]: event for event in events}
    return list(unique.values())


def _deliver_pending_signal_test(worker_url: str, sync_secret: str, events: list[dict]) -> str | None:
    """Completa una richiesta /testsegnalazione senza passare dalla deduplicazione ordinaria."""
    if not worker_url or not sync_secret:
        return
    headers = {"Authorization": f"Bearer {sync_secret}"}
    try:
        response = requests.get(
            f"{worker_url}/internal/portal-test-request",
            headers=headers, timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
        request = payload.get("request") if isinstance(payload, dict) else None
        if not isinstance(request, dict) or not request.get("request_id"):
            return None
        signals = [event for event in events if event.get("kind") == "segnalazione"]
        signals.sort(key=lambda event: str(event.get("data") or ""), reverse=True)
        result = requests.post(
            f"{worker_url}/internal/portal-test-result",
            headers={**headers, "Content-Type": "application/json"},
            json={"request_id": request["request_id"], "event": signals[0] if signals else None},
            timeout=TIMEOUT,
        )
        result.raise_for_status()
        summary = result.json()
        print("Test segnalazione:", summary.get("delivered", 0), "messaggi inviati su", summary.get("users", 0), "utenti.")
        return signals[0].get("event_id") if signals else None
    except (requests.RequestException, ValueError, AttributeError) as exc:
        print(f"Test segnalazione pendente non completato ({type(exc).__name__}).")
        raise


def main() -> int:
    username = os.getenv("PORTAL_USERNAME", "").strip()
    password = os.getenv("PORTAL_PASSWORD", "")
    if not username or not password:
        print("ERRORE: credenziali portale non configurate.")
        return 2

    worker_url = os.getenv("CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
    sync_secret = os.getenv("CLOUDFLARE_SYNC_SECRET", "").strip()
    dry_run = os.getenv("PORTAL_NOTIFY_DRY_RUN", "true").strip().lower() not in {"0", "false", "no"}
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    events: list[dict] = []
    with requests.Session() as session:
        session.headers.update({
            "Accept": "application/json",
            "User-Agent": "MonitorIdrico-CO/1.0",
        })
        cached = _load_cached_session(worker_url, sync_secret) if not dry_run else None
        used_cache = bool(cached)
        if cached:
            _apply_cached_session(session, str(cached["token"]), str(cached["cookie"]))
        else:
            token, cookie = _login(session, username, password)
            _apply_cached_session(session, token, cookie)
            if not dry_run:
                _save_cached_session(worker_url, sync_secret, token, cookie)

        try:
            events = _fetch_events_with_renewal(
                session, since, used_cache=used_cache,
                username=username, password=password,
                worker_url=worker_url, sync_secret=sync_secret,
                dry_run=dry_run,
            )
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status == 403:
                print("403: accesso negato dal portale. Interrompo il ciclo senza riprovare.")
                _report_poll_status("error", "Il portale ha negato l'accesso; ciclo interrotto senza nuovi tentativi.", "HTTP 403", getattr(exc, "portal_basin", ""))
                return 10
            elif status == 429:
                retry_after = exc.response.headers.get("Retry-After") if exc.response is not None else None
                detail = f"Limite richieste raggiunto; ciclo interrotto. Retry-After={retry_after or 'non indicato'}."
                print("429: " + detail)
                _report_poll_status("error", detail, "HTTP 429", getattr(exc, "portal_basin", ""))
                return 11
            else:
                raise

    print(f"Eventi validati/validi rilevati (ultimi 30 giorni): {len(events)}")
    if not dry_run:
        tested_event_id = _deliver_pending_signal_test(worker_url, sync_secret, events)
        if tested_event_id:
            # Non inviare lo stesso evento una seconda volta come notifica ordinaria
            # nello stesso ciclo. La baseline/deduplicazione resta invariata.
            events = [event for event in events if event.get("event_id") != tested_event_id]
    if dry_run:
        for kind in ("segnalazione", "allarme"):
            subset = [event for event in events if event["kind"] == kind]
            with_date = sum(bool(event.get("data")) for event in subset)
            with_notes = sum(bool(event.get("note")) for event in subset)
            with_location = sum(
                event.get("latitudine") not in (None, "") and event.get("longitudine") not in (None, "")
                for event in subset
            )
            with_attachments = sum(bool(event.get("allegati")) for event in subset)
            print(
                f"DRY-RUN {kind}: {len(subset)} eventi; data={with_date}; "
                f"note={with_notes}; coordinate={with_location}; allegati={with_attachments}"
            )
        print("DRY-RUN: nessun messaggio Telegram inviato e nessuno stato di salute produzione modificato.")
        return 0

    if not worker_url or not sync_secret:
        print("ERRORE: endpoint/secret Worker mancanti.")
        return 4
    totals = {"delivered": 0, "duplicates": 0, "skipped": 0, "failed": 0}
    # Il Worker limita ogni richiesta a 200 eventi: inviare lotti evita perdite.
    for offset in range(0, len(events), 200):
        result = requests.post(
            f"{worker_url}/internal/portal-notifications",
            headers={"Authorization": f"Bearer {sync_secret}", "Content-Type": "application/json"},
            json={"events": events[offset:offset + 200]}, timeout=(8, 90),
        )
        result.raise_for_status()
        summary = result.json()
        if not summary.get("ok"):
            print("ERRORE: Worker non ha accettato gli eventi.")
            return 5
        for key in totals:
            totals[key] += int(summary.get(key, 0) or 0)
    print("Invii:", totals["delivered"],
          "| duplicati evitati:", totals["duplicates"],
          "| saltati:", totals["skipped"],
          "| non inviati:", totals["failed"])
    if totals["failed"]:
        _report_poll_status("error", f"Worker: {totals['failed']} notifiche non consegnate.", "INVIO TELEGRAM")
        return 6
    _report_poll_status("ok")
    return 0


if __name__ == "__main__":
    try:
        exit_code = main()
    except Exception as exc:
        safe_detail = f"{type(exc).__name__}: {str(exc)[:350]}"
        print("ERRORE polling CO:", safe_detail)
        _report_poll_status("error", safe_detail, "ERRORE POLLING", getattr(exc, "portal_basin", ""))
        exit_code = 1
    sys.exit(exit_code)
