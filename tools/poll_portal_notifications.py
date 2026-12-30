"""Polling isolato CO: lettura bacini e invio tramite Worker, dry-run predefinito."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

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


def event_from(kind: str, basin_id: int, row: dict) -> dict | None:
    record_id = row.get("id")
    if record_id is None:
        return None
    # ID + bacino + tipologia costituiscono la chiave stabile anti-duplicato.
    event_id = f"{kind}:{basin_id}:{record_id}"
    return {
        "event_id": event_id,
        "kind": kind,
        "basin_id": basin_id,
        "data": row.get("data") or row.get("dataOra") or row.get("createdDate") or "",
        "comune": row.get("nomeComune") or row.get("comune") or "",
        # Categoria e titolo restano distinti: in Telegram saranno mostrati
        # nella stessa riga, nell'ordine Categoria - Titolo.
        "categoria": row.get("categoria") or row.get("tipologiaSegnalazione") or "",
        "titolo": row.get("titolo") or row.get("title") or row.get("titoloSegnalazione") or "",
        "livello": row.get("livelloAcqua") or row.get("livello") or "",
        "note": row.get("note") or row.get("descrizione") or row.get("messaggio") or "",
        "indirizzo": row.get("indirizzo") or row.get("address") or "",
        "latitudine": row.get("latitudine") or row.get("latitude") or row.get("lat"),
        "longitudine": row.get("longitudine") or row.get("longitude") or row.get("lon") or row.get("lng"),
        "allegati": row.get("allegati") or row.get("fotografie") or row.get("foto") or row.get("attachments") or [],
    }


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
    except (requests.RequestException, ValueError, AttributeError):
        print("Cache sessione CO non disponibile: userò il login.")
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
    except (requests.RequestException, ValueError):
        print("Avviso: impossibile aggiornare la cache sessione CO.")


def _report_poll_status(status: str, detail: str = "", code: str = "", basin: str = "") -> None:
    worker_url = os.getenv("STAGING_CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
    sync_secret = os.getenv("STAGING_CLOUDFLARE_SYNC_SECRET", "").strip()
    if not worker_url or not sync_secret:
        print("Avviso: impossibile inviare lo stato polling agli amministratori (Worker staging non configurato).")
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


def _login(session: requests.Session, username: str, password: str) -> tuple[str, str]:
    response = session.post(
        f"{BASE_URL}/authenticate",
        json={"username": username, "password": password},
        timeout=TIMEOUT,
    )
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
                response = session.get(f"{BASE_URL}{path}", params=params, timeout=TIMEOUT)
                response.raise_for_status()
            except requests.RequestException as exc:
                setattr(exc, "portal_basin", basin_name)
                raise
            for row in rows_from(response):
                event = event_from(kind, basin_id, row)
                if event:
                    events.append(event)
        print(f"{basin_name}: lettura completata")
    unique = {event["event_id"]: event for event in events}
    return list(unique.values())


def main() -> int:
    username = os.getenv("PORTAL_USERNAME", "").strip()
    password = os.getenv("PORTAL_PASSWORD", "")
    if not username or not password:
        print("ERRORE: credenziali portale non configurate.")
        return 2

    worker_url = os.getenv("STAGING_CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
    sync_secret = os.getenv("STAGING_CLOUDFLARE_SYNC_SECRET", "").strip()
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    events: list[dict] = []
    with requests.Session() as session:
        session.headers.update({
            "Accept": "application/json",
            "User-Agent": "MonitorIdrico-CO/1.0",
        })
        cached = _load_cached_session(worker_url, sync_secret)
        used_cache = bool(cached)
        if cached:
            _apply_cached_session(session, str(cached["token"]), str(cached["cookie"]))
        else:
            token, cookie = _login(session, username, password)
            _apply_cached_session(session, token, cookie)
            _save_cached_session(worker_url, sync_secret, token, cookie)

        try:
            events = _fetch_events(session, since)
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", None)
            if status == 401 and used_cache:
                print("401: sessione CO scaduta. Rinnovo una sola volta.")
                session.cookies.clear()
                token, cookie = _login(session, username, password)
                _apply_cached_session(session, token, cookie)
                _save_cached_session(worker_url, sync_secret, token, cookie)
                events = _fetch_events(session, since)
            elif status == 403:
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
    dry_run = os.getenv("PORTAL_NOTIFY_DRY_RUN", "true").strip().lower() not in {"0", "false", "no"}
    if dry_run:
        print("DRY-RUN: nessun messaggio Telegram inviato e nessuno stato notifiche modificato.")
        _report_poll_status("ok")
        return 0

    if not worker_url or not sync_secret:
        print("ERRORE: endpoint/secret Worker staging mancanti.")
        return 4
    result = requests.post(
        f"{worker_url}/internal/portal-notifications",
        headers={"Authorization": f"Bearer {sync_secret}", "Content-Type": "application/json"},
        json={"events": events}, timeout=TIMEOUT,
    )
    result.raise_for_status()
    summary = result.json()
    if not summary.get("ok"):
        print("ERRORE: Worker non ha accettato gli eventi.")
        return 5
    print("Invii:", summary.get("delivered", 0),
          "| duplicati evitati:", summary.get("duplicates", 0),
          "| non inviati:", summary.get("failed", 0))
    if summary.get("failed"):
        _report_poll_status("error", f"Worker: {summary.get('failed', 0)} notifiche non consegnate.", "INVIO TELEGRAM")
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
