"""Verifica isolata del login del portale CO su tutti i bacini."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import requests

BASE_URL = "https://www.amicoalpiorientali.eu/api"
TIMEOUT = (8, 20)
BASINS = (
    ("ADIGE", 5),
    ("BRENTA", 6),
    ("LEMENE", 9),
    ("LIVENZA", 3),
    ("PIAVE", 4),
    ("TAGLIAMENTO", 8),
)


def describe_payload(response: requests.Response) -> None:
    """Stampa solo struttura e tipi: mai valori personali o testo delle segnalazioni."""
    try:
        payload = response.json()
    except ValueError:
        print("  Struttura risposta: non JSON")
        return

    print(f"  Tipo JSON: {type(payload).__name__}")
    rows = payload if isinstance(payload, list) else None
    if isinstance(payload, dict):
        print(f"  Chiavi radice: {', '.join(sorted(str(k) for k in payload.keys())[:40]) or '(nessuna)'}")
        for value in payload.values():
            if isinstance(value, list):
                rows = value
                break
    if rows is not None:
        print(f"  Elementi restituiti: {len(rows)}")
        if rows and isinstance(rows[0], dict):
            print(f"  Campi elemento: {', '.join(sorted(str(k) for k in rows[0].keys())[:60])}")
            print("  Tipi campi: " + ", ".join(
                f"{k}={type(v).__name__}" for k, v in sorted(rows[0].items())[:60]
            ))
    elif isinstance(payload, dict):
        print("  Tipi campi radice: " + ", ".join(
            f"{k}={type(v).__name__}" for k, v in sorted(payload.items())[:40]
        ))
    for header in ("X-Total-Count", "Link", "Content-Range"):
        if response.headers.get(header):
            value = response.headers[header]
            print(f"  Header {header}: {value[:300]}")


def main() -> int:
    username = os.getenv("PORTAL_USERNAME", "").strip()
    password = os.getenv("PORTAL_PASSWORD", "")
    if not username or not password:
        print("ERRORE: configurare i GitHub Secrets PORTAL_USERNAME e PORTAL_PASSWORD.")
        return 2

    with requests.Session() as session:
        session.headers.update({
            "Accept": "application/json",
            "User-Agent": "MonitorIdrico-PortalAuthCheck/1.1",
        })

        login = session.post(
            f"{BASE_URL}/authenticate",
            json={"username": username, "password": password},
            timeout=TIMEOUT,
        )
        print(f"Login HTTP: {login.status_code}")
        login.raise_for_status()

        try:
            payload = login.json()
        except ValueError:
            print("ERRORE: risposta login non JSON.")
            return 3

        token = payload.get("id_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token.strip():
            print("ERRORE: id_token assente nella risposta login.")
            return 4

        cookie_present = any(cookie.name == "sl-session" for cookie in session.cookies)
        print(f"Cookie sl-session acquisito: {'sì' if cookie_present else 'no'}")
        session.headers["Authorization"] = f"Bearer {token.strip()}"

        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
        checks = (
            ("segnalazioni validate", "/segnalaziones", lambda basin_id: {
                "uomId.equals": basin_id,
                "data.greaterThan": since,
                "validazione.equals": "true",
                "comuneId.equals": "",
            }),
            ("allarmi validi", "/allarmes", lambda basin_id: {
                "uomId.equals": basin_id,
                "valido.equals": "true",
            }),
        )

        failed = []
        for basin_name, basin_id in BASINS:
            for label, path, make_params in checks:
                response = session.get(
                    f"{BASE_URL}{path}",
                    params=make_params(basin_id),
                    timeout=TIMEOUT,
                )
                print(f"{basin_name} — {label}: HTTP {response.status_code}")
                if not response.ok:
                    failed.append(f"{basin_name} {label} HTTP {response.status_code}")
                else:
                    describe_payload(response)

        if failed:
            print("ESITO: una o più verifiche non riuscite:")
            for item in failed:
                print(f"- {item}")
            return 5

        print("ESITO: login e lettura segnalazioni/allarmi riusciti per tutti e sei i bacini.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
