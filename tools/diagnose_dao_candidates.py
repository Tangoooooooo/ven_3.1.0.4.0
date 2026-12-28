"""Scansione manuale DAO: individua i punti con misure idrometriche recenti.

Non modifica l'allowlist né i dati del bot. Produce un report JSON da revisionare.
"""
import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

import requests

# When executed as `python tools/diagnose_dao_candidates.py`, Python puts
# the tools/ directory (not the repository root) on sys.path. Add the root
# so the sibling dao_module.py can be imported reliably in GitHub Actions.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import dao_module as dao

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
EXCLUDED = {687, 9243, 1168, 10368, 10185, 10215}


def main():
    username = __import__("os").environ["DAO_USERNAME"].strip()
    password = __import__("os").environ["DAO_PASSWORD"]
    session = requests.Session()
    session.headers.update({"User-Agent": "MonitorIdrico/DAO-discovery", "Accept": "application/json"})
    try:
        token = dao._login(session, username, password)
        network_ids = dao._network_hydrometric_ids(session, token)
        metadata = dao._station_metadata(session, token)
        candidates = sorted(network_ids - EXCLUDED)
        end = datetime.now(dao.TIMEZONE).replace(tzinfo=None)
        start = end - timedelta(hours=48)
        observations = {}
        for offset in range(0, len(candidates), dao.BATCH_SIZE):
            batch = candidates[offset:offset + dao.BATCH_SIZE]
            payload = dao._request_json(
                session, f"/measures/{dao.MEASURE_TYPE_ID}", token,
                params={
                    "stationIDs": ",".join(map(str, batch)),
                    "startDate": start.strftime("%Y-%m-%d %H:%M:%S"),
                    "endDate": end.strftime("%Y-%m-%d %H:%M:%S"),
                    "format": "JSON",
                },
            )
            for raw in dao._measurement_rows(payload):
                parsed = dao._parse_measure(raw)
                if parsed is None:
                    continue
                station_id, stamp, value = parsed
                if station_id in batch:
                    observations.setdefault(station_id, []).append((stamp, value))
        found = []
        for station_id, samples in sorted(observations.items()):
            samples.sort(key=lambda item: item[0])
            meta = metadata.get(station_id, {})
            found.append({
                "id": station_id,
                "name": dao._pick(meta, "codice", "descr", "name"),
                "river": dao._pick(meta, "corsoAcqua", "waterBody", "fiume", "bacino"),
                "lat": dao._pick(meta, "lat"),
                "lon": dao._pick(meta, "lon"),
                "coordx": dao._pick(meta, "coordx"),
                "coordy": dao._pick(meta, "coordy"),
                "observations_48h": len(samples),
                "latest": samples[-1][0].isoformat(),
                "latest_value_m": samples[-1][1],
                "already_allowlisted": station_id in dao.DAO_STATION_ALLOWLIST,
            })
        report = {
            "network_ids": len(network_ids),
            "metadata_ids": len(metadata),
            "excluded_ids": sorted(EXCLUDED),
            "existing_allowlist_count": len(dao.DAO_STATION_ALLOWLIST),
            "found_with_recent_measurements": len(found),
            "stations": found,
        }
        Path("dao-candidates.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logging.info("DAO discovery: rete=%d, allowlist_attuale=%d, esclusi=%d, stazioni_con_misure_48h=%d",
                     len(network_ids), len(dao.DAO_STATION_ALLOWLIST), len(EXCLUDED), len(found))
        for item in found:
            logging.info("DAO_CANDIDATE %s", json.dumps(item, ensure_ascii=False))
    finally:
        session.close()


if __name__ == "__main__":
    main()
