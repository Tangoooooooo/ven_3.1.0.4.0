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
        "categoria": row.get("categoria") or row.get("titolo") or "",
        "livello": row.get("livelloAcqua") or row.get("livello") or "",
        "descrizione": row.get("descrizione") or row.get("messaggio") or "",
    }


def main() -> int:
    username, password = os.getenv("PORTAL_USERNAME", "").strip(), os.getenv("PORTAL_PASSWORD", "")
    if not username or not password:
        print("ERRORE: credenziali portale non configurate.")
        return 2

    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    events: list[dict] = []
    with requests.Session() as session:
        session.headers.update({"Accept": "application/json", "User-Agent": "MonitorIdrico-CO/1.0"})
        login = session.post(f"{BASE_URL}/authenticate",
                             json={"username": username, "password": password}, timeout=TIMEOUT)
        login.raise_for_status()
        payload = login.json()
        token = payload.get("id_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            print("ERRORE: autenticazione CO senza token.")
            return 3
        session.headers["Authorization"] = f"Bearer {token.strip()}"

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
                response = session.get(f"{BASE_URL}{path}", params=params, timeout=TIMEOUT)
                response.raise_for_status()
                for row in rows_from(response):
                    event = event_from(kind, basin_id, row)
                    if event:
                        events.append(event)
            print(f"{basin_name}: lettura completata")

    # Evita doppioni anche se l'API ripete un record in pagine diverse.
    unique = {event["event_id"]: event for event in events}
    events = list(unique.values())
    print(f"Eventi validati/validi rilevati (ultimi 30 giorni): {len(events)}")

    dry_run = os.getenv("PORTAL_NOTIFY_DRY_RUN", "true").strip().lower() not in {"0", "false", "no"}
    if dry_run:
        print("DRY-RUN: nessun messaggio Telegram inviato e nessuno stato modificato.")
        return 0

    worker_url = os.getenv("STAGING_CLOUDFLARE_WORKER_URL", "").rstrip("/")
    sync_secret = os.getenv("STAGING_CLOUDFLARE_SYNC_SECRET", "")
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
    return 0 if not summary.get("failed") else 6


if __name__ == "__main__":
    sys.exit(main())
