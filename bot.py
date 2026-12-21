import os
import json
import urllib3
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
STATE_FILE = "stato.json"

TG_BASE = "".join(["https://", "api.telegram.org/bot"])
ARPAV_BASE = "".join(["https://", "meteo.arpa.veneto.it/meteo/dati_meteo/xml/"])
FVG_BASE = "".join(["https://", "monitor.protezionecivile.fvg.it/api"])

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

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

def to_float(x):
    if x is None:
        return None
    try:
        return float(str(x).strip().replace(",", "."))
    except Exception:
        return None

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

def extract_arpav_val(dato_el):
    vm = dato_el.findtext("VM")
    if vm is not None:
        return to_float(vm)
    return to_float(dato_el.text or dato_el.attrib.get("VALORE"))

def fetch_arpav_station(st_info):
    link = st_info["link"]
    if not link:
        return None
    try:
        r = requests.get(ARPAV_BASE + link, headers=HEADERS, timeout=15, verify=False)
        if r.status_code != 200:
            return None
        root = ET.fromstring(r.content)
        for sens in root.findall(".//SENSORE"):
            stype = (sens.findtext("TYPE") or sens.attrib.get("PARAMNM") or "").upper()
            if "LIVIDRO" not in stype and "IDRO" not in stype:
                continue
            s1 = to_float(sens.findtext("SOGLIA1") or sens.attrib.get("SOGLIA1"))
            s2 = to_float(sens.findtext("SOGLIA2") or sens.attrib.get("SOGLIA2"))
            s3 = to_float(sens.findtext("SOGLIA3") or sens.attrib.get("SOGLIA3"))
            dati = sens.findall(".//DATI") or sens.findall(".//MISURA")
            if not dati:
                continue
            last = dati[-1]
            val = extract_arpav_val(last)
            ora = last.attrib.get("ISTANTE") or last.attrib.get("DATA") or ""
            if len(ora) == 12 and ora.isdigit():
                ora = f"{ora[6:8]}/{ora[4:6]}/{ora[2:4]} {ora[8:10]}:{ora[10:12]}"
            prev = extract_arpav_val(dati[-2]) if len(dati) >= 2 else None
            return {
                "id": st_info["id"],
                "nome": st_info["nome"],
                "prov": st_info["prov"],
                "val": val,
                "prev": prev,
                "ora": ora,
                "s1": s1,
                "s2": s2,
                "s3": s3,
            }
    except Exception:
        return None
    return None

def check_arpav(state):
    try:
        r = requests.get(ARPAV_BASE + "stazioni.xml", headers=HEADERS, timeout=20, verify=False)
        if r.status_code != 200:
            return f"ARPAV HTTP {r.status_code}"
        root = ET.fromstring(r.content)
    except Exception as e:
        return f"ARPAV err: {str(e)[:50]}"

    st_list = []
    for st in root.findall(".//STAZIONE"):
        nome = (st.findtext("NOME") or "").strip()
        link = (st.findtext("LINKSTAZ") or "").strip()
        if link:
            st_list.append({
                "id": (st.findtext("IDSTAZ") or nome).strip(),
                "nome": nome,
                "prov": (st.findtext("PROVINCIA") or "").strip(),
                "link": link,
            })

    idro_count = 0
    soglia_count = 0
    with ThreadPoolExecutor(max_workers=15) as ex:
        results = list(ex.map(fetch_arpav_station, st_list))

    for res in results:
        if not res or res["val"] is None:
            continue
        idro_count += 1
        s1, s2, s3 = res["s1"], res["s2"], res["s3"]
        if s1 is None or s1 <= 0:
            continue
        soglia_count += 1
        val = res["val"]
        ora = res["ora"]
        tend = f"{val - res['prev']:+.2f}" if res["prev"] is not None else "N.D."

        key = f"VEN_{res['id']}"
        old_soglia = state.get(key, {}).get("soglia", 0)
        new_soglia = calc_level(val, s1, s2, s3)

        if new_soglia != old_soglia:
            staz_label = f"{res['nome']} {res['prov']}".strip()
            msg = (
                f"🌊 <b>Rilevamento del {ora}</b>\n\n"
                f"🏛️ <b>Regione:</b> PROTEZIONE CIVILE VENETO\n"
                f"⚠️ <b>Allertamento Criticità:</b> <b>{label_criticita(new_soglia)}</b>\n"
                f"🔄 <b>Variazione:</b> Soglia {old_soglia} → Soglia {new_soglia}\n\n"
                f"📍 <b>Stazione:</b> {staz_label}\n\n"
                f"📏 <b>Livello rilevato:</b> <b>{val:.2f}m</b>\n"
                f"🚧 <b>Livello di guardia:</b> {s1:.2f}m\n"
                f"📉 <b>Tendenza rilevata:</b> {tend}\n\n"
                f"📌 <i>Fonte: ARPAV Veneto (dati non validati)</i>"
            )
            send_telegram(msg)

        state[key] = {"soglia": new_soglia, "val": val, "ora": ora}

    return f"ARPAV: {idro_count} idro ({soglia_count} con soglia)"

def check_fvg(state):
    try:
        sr = requests.get(FVG_BASE + "/stations", headers=HEADERS, timeout=20, verify=False)
        if sr.status_code != 200:
            return f"FVG HTTP {sr.status_code}"
        raw = sr.json()
        if isinstance(raw, dict):
            stations = raw.get("stations") or raw.get("data") or raw.get("items") or list(raw.values())
        elif isinstance(raw, list):
            stations = raw
        else:
            return f"FVG formato: {type(raw).__name__}"
    except Exception as e:
        return f"FVG err: {type(e).__name__}: {str(e)[:50]}"

    def fetch_fvg_st(st):
        if not isinstance(st, dict):
            return []
        sid = st.get("id")
        if not sid:
            return []
        out = []
        try:
            r = requests.get(f"{FVG_BASE}/stations/{sid}/sensors", headers=HEADERS, timeout=15, verify=False)
            if r.status_code != 200:
                return []
            sdata = r.json()
            if isinstance(sdata, dict):
                sdata = sdata.get("sensors") or sdata.get("data") or list(sdata.values())
            for s in sdata:
                if not isinstance(s, dict):
                    continue
                unit = str(s.get("unit") or "").lower()
                name = str(s.get("name") or s.get("type") or "").lower()
                if "idro" not in name and "livello" not in name and unit not in ("m", "cm"):
                    continue
                val = to_float(s.get("lastValue") or (s.get("lastMeasure") or {}).get("value"))
                if val is None:
                    continue
                if unit == "cm":
                    val /= 100.0
                s1 = to_float(s.get("threshold1") or s.get("warningThreshold"))
                s2 = to_float(s.get("threshold2") or s.get("preAlarmThreshold"))
                s3 = to_float(s.get("threshold3") or s.get("alarmThreshold"))
                if unit == "cm":
                    if s1: s1 /= 100.0
                    if s2: s2 /= 100.0
                    if s3: s3 /= 100.0
                ora = (s.get("lastMeasure") or {}).get("timestamp") or datetime.now(ZoneInfo("Europe/Rome")).strftime("%d/%m/%y %H:%M")
                out.append({
                    "id": f"{sid}_{s.get('id', '')}",
                    "nome": st.get("name") or f"Stazione {sid}",
                    "fiume": st.get("river") or st.get("basin") or "Bacino FVG",
                    "val": val,
                    "ora": ora,
                    "s1": s1,
                    "s2": s2,
                    "s3": s3,
                })
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=12) as ex:
        all_res = [item for sub in ex.map(fetch_fvg_st, stations) for item in sub]

    soglia_count = 0
    for res in all_res:
        s1, s2, s3 = res["s1"], res["s2"], res["s3"]
        if s1 is None or s1 <= 0:
            continue
        soglia_count += 1
        val = res["val"]
        ora = res["ora"]
        key = f"FVG_{res['id']}"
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
                f"📍 <b>Stazione:</b> {res['nome']}\n"
                f"🏞️ <b>Fiume:</b> {res['fiume']}\n\n"
                f"📏 <b>Livello rilevato:</b> <b>{val:.2f}m</b>\n"
                f"🚧 <b>Livello di guardia:</b> {s1:.2f}m\n"
                f"📉 <b>Tendenza rilevata:</b> {tend}\n\n"
                f"📌 <i>Fonte: Protezione Civile della Regione Friuli Venezia Giulia</i>"
            )
            send_telegram(msg)
        state[key] = {"soglia": new_soglia, "val": val, "ora": ora}

    return f"FVG: {len(all_res)} idro ({soglia_count} con soglia)"

if __name__ == "__main__":
    stato = load_state()
    first_run = (len(stato) == 0)
    res_ven = check_arpav(stato)
    res_fvg = check_fvg(stato)
    save_state(stato)
    if first_run:
        send_telegram(f"🤖 <b>Diagnostica avvio bot:</b>\n• {res_ven}\n• {res_fvg}\n• Stazioni attive monitorate: <b>{len(stato)}</b>")

