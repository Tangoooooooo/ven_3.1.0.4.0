import os
import json
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = "stato.json"

TG_BASE = "".join(["https://", "api.telegram.org/bot"])
ARPAV_XML = "".join(["https://", "www.arpa.veneto.it/bollettini/meteo/h24/img_xml/dati_idro.xml"])
FVG_API = "".join(["https://", "monitor.protezionecivile.fvg.it/api"])

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

def send_telegram(text):
    url = TG_BASE + TOKEN + "/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)

def calc_level(val, s1, s2, s3):
    if s3 is not None and val >= s3:
        return 3
    if s2 is not None and val >= s2:
        return 2
    if s1 is not None and val >= s1:
        return 1
    return 0

def label_criticita(liv):
    return {
        0: "RIENTRO NORMALITÀ (CODICE VERDE)",
        1: "CODICE GIALLO (GUARDIA)",
        2: "CODICE ARANCIONE (PREALLARME)",
        3: "CODICE ROSSO (ALLARME)",
    }[liv]

def check_arpav(state):
    try:
        r = requests.get(ARPAV_XML, timeout=20)
        if r.status_code != 200:
            return
        root = ET.fromstring(r.content)
    except Exception:
        return

    for staz in root.findall(".//STAZIONE"):
        cod = staz.attrib.get("CODSEQST") or staz.findtext("CODSEQST") or ""
        nome = (staz.findtext("NOME") or staz.attrib.get("NOME") or "").strip()
        fiume = (staz.findtext("CORSO_ACQUA") or staz.findtext("FIUME") or "N.D.").strip()
        prov = (staz.findtext("PROVINCIA") or "").strip()

        def to_float(x):
            try:
                return float(str(x).replace(",", "."))
            except Exception:
                return None

        s1 = to_float(staz.findtext("SOGLIA1") or staz.attrib.get("SOGLIA1"))
        s2 = to_float(staz.findtext("SOGLIA2") or staz.attrib.get("SOGLIA2"))
        s3 = to_float(staz.findtext("SOGLIA3") or staz.attrib.get("SOGLIA3"))

        if s1 is None or s1 <= 0:
            continue

        misure = staz.findall(".//MISURA") or staz.findall(".//DATO")
        if not misure:
            continue

        last = misure[-1]
        val = to_float(last.text or last.attrib.get("VALORE"))
        ora = last.attrib.get("ISTANTE") or last.attrib.get("DATA") or ""
        if val is None:
            continue

        prev_val = to_float(misure[-2].text or misure[-2].attrib.get("VALORE")) if len(misure) >= 2 else None
        tend = f"{val - prev_val:+.2f}" if prev_val is not None else "N.D."

        key = f"VEN_{cod or nome}"
        old_soglia = state.get(key, {}).get("soglia", 0)
        new_soglia = calc_level(val, s1, s2, s3)

        if new_soglia != old_soglia:
            staz_label = f"{nome} {prov}".strip()
            msg = (
                f"🌊 <b>Rilevamento del {ora}</b>\n\n"
                f"🏛️ <b>Regione:</b> PROTEZIONE CIVILE VENETO\n"
                f"⚠️ <b>Allertamento Criticità:</b> <b>{label_criticita(new_soglia)}</b>\n"
                f"🔄 <b>Variazione:</b> Soglia {old_soglia} → Soglia {new_soglia}\n\n"
                f"📍 <b>Stazione:</b> {staz_label}\n"
                f"🏞️ <b>Fiume:</b> {fiume}\n\n"
                f"📏 <b>Livello rilevato:</b> <b>{val:.2f}m</b>\n"
                f"🚧 <b>Livello di guardia:</b> {s1:.2f}m\n"
                f"📉 <b>Tendenza rilevata:</b> {tend}\n\n"
                f"📌 <i>Fonte: ARPAV Veneto (dati non validati)</i>"
            )
            send_telegram(msg)

        state[key] = {"soglia": new_soglia, "val": val, "ora": ora}

def check_fvg(state):
    try:
        st_res = requests.get(FVG_API + "/stations", timeout=20)
        ms_res = requests.get(FVG_API + "/measures/latest", timeout=20)
        if st_res.status_code != 200 or ms_res.status_code != 200:
            return
        stations = {s["id"]: s for s in st_res.json() if isinstance(s, dict) and "id" in s}
        measures = ms_res.json()
    except Exception:
        return

    for m in measures:
        if not isinstance(m, dict):
            continue
        unit = str(m.get("unit") or m.get("measureUnit") or "").lower()
        sensor_type = str(m.get("sensorType") or m.get("type") or m.get("name") or "").lower()
        if "idro" not in sensor_type and "livello" not in sensor_type and unit not in ("m", "cm"):
            continue

        val = m.get("value")
        if val is None:
            continue
        val = float(val)
        if unit == "cm":
            val = val / 100.0

        s1 = m.get("threshold1") or m.get("warningThreshold")
        s2 = m.get("threshold2") or m.get("preAlarmThreshold")
        s3 = m.get("threshold3") or m.get("alarmThreshold")

        if s1 is None or float(s1) <= 0:
            continue
        s1 = float(s1)
        s2 = float(s2) if s2 is not None else None
        s3 = float(s3) if s3 is not None else None
        if unit == "cm":
            s1 /= 100.0
            if s2: s2 /= 100.0
            if s3: s3 /= 100.0

        st_id = m.get("stationId")
        st_info = stations.get(st_id, {})
        nome = st_info.get("name") or m.get("stationName") or f"Stazione {st_id}"
        fiume = st_info.get("river") or st_info.get("basin") or "Bacino FVG"
        ora = m.get("timestamp") or m.get("date") or datetime.now(ZoneInfo("Europe/Rome")).strftime("%d/%m/%y %H:%M")

        key = f"FVG_{st_id or nome}"
        old_data = state.get(key, {})
        old_soglia = old_data.get("soglia", 0)
        old_val = old_data.get("val")
        tend = f"{val - old_val:+.2f}" if old_val is not None else "N.D."

        new_soglia = calc_level(val, s1, s2, s3)

        if new_soglia != old_soglia:
            msg = (
                f"🌊 <b>Rilevamento del {ora}</b>\n\n"
                f"🏛️ <b>Regione:</b> PROTEZIONE CIVILE FVG\n"
                f"⚠️ <b>Allertamento Criticità:</b> <b>{label_criticita(new_soglia)}</b>\n"
                f"🔄 <b>Variazione:</b> Soglia {old_soglia} → Soglia {new_soglia}\n\n"
                f"📍 <b>Stazione:</b> {nome}\n"
                f"🏞️ <b>Fiume:</b> {fiume}\n\n"
                f"📏 <b>Livello rilevato:</b> <b>{val:.2f}m</b>\n"
                f"🚧 <b>Livello di guardia:</b> {s1:.2f}m\n"
                f"📉 <b>Tendenza rilevata:</b> {tend}\n\n"
                f"📌 <i>Fonte: Protezione Civile della Regione Friuli Venezia Giulia</i>"
            )
            send_telegram(msg)

        state[key] = {"soglia": new_soglia, "val": val, "ora": ora}

if __name__ == "__main__":
    stato = load_state()
    check_arpav(stato)
    check_fvg(stato)
    save_state(stato)
