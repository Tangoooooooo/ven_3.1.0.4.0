import os
import json
import re
import urllib3
import xml.etree.ElementTree as ET
from datetime import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"]).strip()
STATE_FILE = "stato.json"
PREF_FILE = "preferenze.json"

TG_BASE = "".join(["https://", "api.telegram.org/bot"])
ARPAV_BASE = "".join(["https://", "meteo.arpa.veneto.it/meteo/dati_meteo/xml/"])
ARPAV_LIVE_PAGE = "".join(["https://", "www.arpa.veneto.it/dati-ambientali/dati-in-diretta/meteo-idro-nivo/livelloidrometrico"])
FVG_BASE = "".join(["https://", "monitor.protezionecivile.fvg.it/api"])

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def send_telegram(text):
    url = TG_BASE + TOKEN + "/sendMessage"
    for i in range(0, len(text), 3800):
        requests.post(url, json={"chat_id": CHAT_ID, "text": text[i:i+3800], "parse_mode": "HTML"}, timeout=15)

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

def badge_criticita(liv):
    return {
        0: ("🟢", "CODICE VERDE"),
        1: ("🟡", "CODICE GIALLO"),
        2: ("🟠", "CODICE ARANCIONE"),
        3: ("🔴", "CODICE ROSSO"),
    }[liv]

def split_data_ora(ts):
    s = str(ts or "").strip()
    if " " in s:
        p = s.split(" ", 1)
        return p[0], p[1][:5]
    if "T" in s:
        p = s.split("T", 1)
        return p[0], p[1][:5]
    return s or "00/00/00", "00:00"
def format_alert(item, s1_eff, new_soglia, tend):
    pallino, codice = badge_criticita(new_soglia)
    data_str, ora_str = split_data_ora(item["ora"])
    s1_txt = f"{s1_eff:.2f}m" if s1_eff and s1_eff > 0 else "N.D."
    return (
        f"<i>🕗 Rilevamento</i>  del  <b>{data_str}</b> ore <b>{ora_str}</b>\n\n"
        f"<i>🚨 Regione:</i> <b>{item['reg']}</b>\n\n"
        f"{pallino} <i>Allertamento Criticità:</i> <b>{codice}</b>\n\n"
        f"🌊 <i>Fiume:</i>  <b>{item['fiume']}</b>\n\n"
        f"❗️ <i>Livello rilevato:</i> <b>{item['val']:.2f}m</b>\n\n"
        f"⚠️ <i>Livello di guardia:</i> <b>{s1_txt}</b>\n\n"
        f"<i>📉  Tendenza rilevata:</i> <b>{tend}</b>\n\n"
        f"<i>📍 Stazione:</i>\n"
        f" <b>{item['nome']}</b>\n\n"
        f"<i>Fonte: {item['fonte']}</i>"
    )

def match_filtri(staz_text, filtri):
    if not filtri:
        return True
    t = staz_text.lower()
    return any(f.lower() in t for f in filtri)

def get_custom_soglia(staz_text, custom_soglie):
    t = staz_text.lower()
    for k, val in custom_soglie.items():
        if k.lower() in t:
            return to_float(val)
    return None

def process_telegram_commands(prefs):
    offset = prefs.get("last_update_id", 0)
    url = f"{TG_BASE}{TOKEN}/getUpdates?offset={offset + 1}&timeout=5"
    ask_stato = False
    try:
        r = requests.get(url, timeout=15)
        if r.status_code != 200:
            return False
        updates = r.json().get("result", list())
    except Exception:
        return False

    filtri = prefs.get("filtri", list())
    custom_soglie = prefs.get("soglie_manuali", dict())
    pending = prefs.get("pending_cmd", "")
    pending_staz = prefs.get("pending_staz", "")

    for upd in updates:
        uid = upd.get("update_id", 0)
        if uid > prefs.get("last_update_id", 0):
            prefs["last_update_id"] = uid
        msg = upd.get("message") or dict()
        if str(msg.get("chat", dict()).get("id", "")) != CHAT_ID:
            continue
        text = (msg.get("text") or "").strip()
        if not text:
            continue

        if not text.startswith("/") and pending:
            if pending == "aggiungi":
                if text.lower() not in [x.lower() for x in filtri]:
                    filtri.append(text)
                    send_telegram(f"✅ Aggiunto <b>{text}</b> al monitoraggio.\nUsa <code>/lista</code> per vedere i filtri attivi.")
                else:
                    send_telegram(f"ℹ️ <b>{text}</b> è già nella tua lista.")
                pending = ""
            elif pending == "rimuovi":
                new_f = [x for x in filtri if x.lower() != text.lower()]
                if len(new_f) < len(filtri):
                    filtri = new_f
                    send_telegram(f"🗑️ Rimosso <b>{text}</b> dal monitoraggio.")
                else:
                    send_telegram(f"⚠️ <b>{text}</b> non era nella tua lista.")
                pending = ""
            elif pending == "soglia_nome":
                pending_staz = text
                pending = "soglia_val"
                send_telegram(f"📏 Scrivi ora la <b>soglia di guardia in metri</b> per <b>{text}</b> (es. <code>2.50</code>, oppure <code>0</code> per eliminarla):")
            elif pending == "soglia_val":
                val_s = to_float(text)
                if val_s is None or val_s < 0:
                    send_telegram("⚠️ Valore non valido. Riprova scrivendo un numero in metri (es. <code>2.50</code>):")
                elif val_s == 0:
                    for k in [k for k in custom_soglie if k.lower() == pending_staz.lower()]:
                        del custom_soglie[k]
                    send_telegram(f"🗑️ Soglia manuale rimossa per <b>{pending_staz}</b>.")
                    pending = ""
                    pending_staz = ""
                else:
                    custom_soglie[pending_staz] = val_s
                    send_telegram(f"✅ Soglia manuale impostata: <b>{pending_staz}</b> → <b>{val_s:.2f}m</b>.")
                    pending = ""
                    pending_staz = ""
            continue
        if not text.startswith("/"):
            continue

        parts = text.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/aggiungi":
            pending_staz = ""
            if not arg:
                pending = "aggiungi"
                send_telegram("✍️ Scrivi ora il nome del <b>fiume</b> o della <b>stazione</b> da aggiungere (es. <code>Livenza</code> o <code>Gorgo</code>):")
            else:
                pending = ""
                if arg.lower() not in [x.lower() for x in filtri]:
                    filtri.append(arg)
                    send_telegram(f"✅ Aggiunto <b>{arg}</b> al monitoraggio.")
                else:
                    send_telegram(f"ℹ️ <b>{arg}</b> è già nella tua lista.")

        elif cmd == "/rimuovi":
            pending_staz = ""
            if not arg:
                pending = "rimuovi"
                send_telegram("✍️ Scrivi ora il nome del <b>fiume</b> o della <b>stazione</b> da rimuovere:")
            else:
                pending = ""
                new_f = [x for x in filtri if x.lower() != arg.lower()]
                if len(new_f) < len(filtri):
                    filtri = new_f
                    send_telegram(f"🗑️ Rimosso <b>{arg}</b> dal monitoraggio.")
                else:
                    send_telegram(f"⚠️ <b>{arg}</b> non era nella tua lista.")

        elif cmd == "/soglia":
            pending_staz = ""
            if not arg:
                pending = "soglia_nome"
                send_telegram("✍️ Scrivi ora il nome della <b>stazione</b> a cui vuoi dare una soglia manuale (es. <code>Gorgo</code>):")
            else:
                pending = ""
                sub = arg.rsplit(maxsplit=1)
                val_s = to_float(sub[1]) if len(sub) == 2 else None
                if val_s is not None and val_s >= 0:
                    if val_s == 0:
                        for k in [k for k in custom_soglie if k.lower() == sub[0].lower()]:
                            del custom_soglie[k]
                        send_telegram(f"🗑️ Soglia manuale rimossa per <b>{sub[0]}</b>.")
                    else:
                        custom_soglie[sub[0]] = val_s
                        send_telegram(f"✅ Soglia manuale impostata: <b>{sub[0]}</b> → <b>{val_s:.2f}m</b>.")
                else:
                    pending = "soglia_val"
                    pending_staz = arg
                    send_telegram(f"📏 Scrivi ora la <b>soglia di guardia in metri</b> per <b>{arg}</b> (es. <code>2.50</code>):")

        elif cmd == "/lista":
            pending = ""
            pending_staz = ""
            righe = list()
            if not filtri:
                righe.append("📋 <b>Filtri attivi:</b> NESSUNO (tutte le stazioni)")
            else:
                righe.append("📋 <b>Stazioni / fiumi monitorati:</b>\n" + "\n".join(f"• {x}" for x in filtri))
            if custom_soglie:
                righe.append("\n⚠️ <b>Soglie manuali impostate:</b>\n" + "\n".join(f"• {k}: <b>{v:.2f}m</b>" for k, v in custom_soglie.items()))
            send_telegram("\n".join(righe))

        elif cmd == "/tutte":
            pending = ""
            pending_staz = ""
            filtri = list()
            send_telegram("🌍 Filtri azzerati: ora monitori <b>tutte le stazioni</b> di Veneto e FVG.")

        elif cmd == "/stato":
            pending = ""
            pending_staz = ""
            ask_stato = True

    prefs["filtri"] = filtri
    prefs["soglie_manuali"] = custom_soglie
    prefs["pending_cmd"] = pending
    prefs["pending_staz"] = pending_staz
    return ask_stato
def extract_arpav_val(dato_el):
    for child in list(dato_el):
        v = to_float(child.text)
        if v is not None:
            return v
    return to_float(dato_el.text or dato_el.attrib.get("VALORE") or dato_el.attrib.get("VM"))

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
            param_all = " ".join([
                str(sens.findtext("TYPE") or ""),
                str(sens.findtext("PARAMNM") or ""),
                str(sens.findtext("NOME") or ""),
                str(sens.attrib.get("PARAMNM") or ""),
                str(sens.attrib.get("TYPE") or ""),
            ]).upper()
            if "IDRO" not in param_all and "LIVELLO" not in param_all:
                continue
            s1 = to_float(sens.findtext("SOGLIA1") or sens.attrib.get("SOGLIA1") or st_info.get("s1"))
            s2 = to_float(sens.findtext("SOGLIA2") or sens.attrib.get("SOGLIA2") or st_info.get("s2"))
            s3 = to_float(sens.findtext("SOGLIA3") or sens.attrib.get("SOGLIA3") or st_info.get("s3"))
            dati = list(sens.findall(".//DATI")) + list(sens.findall(".//DATO")) + list(sens.findall(".//MISURA"))
            if not dati:
                continue
            last = dati[-1]
            val = extract_arpav_val(last)
            ora = last.attrib.get("ISTANTE") or last.attrib.get("DATA") or ""
            if len(ora) == 12 and ora.isdigit():
                ora = f"{ora[6:8]}/{ora[4:6]}/{ora[2:4]} {ora[8:10]}:{ora[10:12]}"
            prev = extract_arpav_val(dati[-2]) if len(dati) >= 2 else None
            prov_str = f"({st_info['prov']})" if st_info["prov"] else ""
            return {
                "reg": "PROTEZIONE CIVILE REGIONE DEL VENETO",
                "fonte": "ARPAV Veneto (dati non validati)",
                "key": f"VEN_{st_info['id']}",
                "nome": f"{st_info['nome']} {prov_str}".strip(),
                "fiume": st_info["fiume"],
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

def get_arpav_from_live_page():
    found = dict()
    try:
        r = requests.get(ARPAV_LIVE_PAGE, headers=HEADERS, timeout=20, verify=False)
        if r.status_code != 200:
            return found
        html = r.text
        urls = set(re.findall(r'https?://[^\s"\'<>]+(?:idro|livell|staz|dati)[^\s"\'<>]*\.(?:json|xml)', html, re.I))
        rel_urls = set(re.findall(r'["\'](/[^"\']+(?:idro|livell|staz)[^"\']*\.(?:json|xml))["\']', html, re.I))
        for u in rel_urls:
            urls.add("https://arpa.veneto.it" + u)
        for u in list(urls)[:6]:
            try:
                ru = requests.get(u, headers=HEADERS, timeout=15, verify=False)
                if ru.status_code == 200 and ru.text.strip().startswith("{"):
                    jdata = ru.json()
                    items = jdata if isinstance(jdata, list) else (jdata.get("data") or jdata.get("stazioni") or jdata.get("features") or list())
                    for it in items:
                        if not isinstance(it, dict):
                            continue
                        props = it.get("properties") if isinstance(it.get("properties"), dict) else it
                        nome = str(props.get("nome") or props.get("stazione") or props.get("NOME") or "").strip()
                        val = to_float(props.get("valore") or props.get("livello") or props.get("VALORE"))
                        if nome and val is not None:
                            s1 = to_float(props.get("soglia1") or props.get("SOGLIA1"))
                            s2 = to_float(props.get("soglia2") or props.get("SOGLIA2"))
                            s3 = to_float(props.get("soglia3") or props.get("SOGLIA3"))
                            prov = str(props.get("provincia") or props.get("PROVINCIA") or "").strip()
                            fiume = str(props.get("corso_acqua") or props.get("fiume") or props.get("FIUME") or "Bacino Veneto").strip()
                            ora = str(props.get("data") or props.get("istante") or datetime.now(ZoneInfo("Europe/Rome")).strftime("%d/%m/%y %H:%M"))
                            sid = str(props.get("codseqst") or props.get("id") or nome).strip()
                            prov_str = f"({prov})" if prov else ""
                            found[f"VEN_{sid}"] = {
                                "reg": "PROTEZIONE CIVILE REGIONE DEL VENETO",
                                "fonte": "ARPAV Veneto (dati non validati)",
                                "key": f"VEN_{sid}",
                                "nome": f"{nome} {prov_str}".strip(),
                                "fiume": fiume,
                                "val": val,
                                "prev": None,
                                "ora": ora,
                                "s1": s1,
                                "s2": s2,
                                "s3": s3,
                            }
            except Exception:
                continue
    except Exception:
        pass
    return found
def get_arpav_all():
    by_key = get_arpav_from_live_page()
    try:
        r = requests.get(ARPAV_BASE + "stazioni.xml", headers=HEADERS, timeout=20, verify=False)
        if r.status_code == 200:
            root = ET.fromstring(r.content)
            st_list = list()
            for st in root.findall(".//STAZIONE"):
                nome = (st.findtext("NOME") or "").strip()
                link = (st.findtext("LINKSTAZ") or "").strip()
                fiume = (st.findtext("CORSO_ACQUA") or st.findtext("FIUME") or "Bacino Veneto").strip()
                if link:
                    st_list.append({
                        "id": (st.findtext("IDSTAZ") or nome).strip(),
                        "nome": nome,
                        "prov": (st.findtext("PROVINCIA") or "").strip(),
                        "fiume": fiume,
                        "link": link,
                        "s1": to_float(st.findtext("SOGLIA1") or st.attrib.get("SOGLIA1")),
                        "s2": to_float(st.findtext("SOGLIA2") or st.attrib.get("SOGLIA2")),
                        "s3": to_float(st.findtext("SOGLIA3") or st.attrib.get("SOGLIA3")),
                    })
            with ThreadPoolExecutor(max_workers=15) as ex:
                for x in ex.map(fetch_arpav_station, st_list):
                    if x and x["val"] is not None:
                        by_key[x["key"]] = x
    except Exception:
        pass
    results = list(by_key.values())
    con_soglia = [x for x in results if x["s1"] is not None and x["s1"] > 0]
    return results, f"ARPAV: {len(results)} idro ({len(con_soglia)} con soglia)"

def get_fvg_all():
    try:
        sr = requests.get(FVG_BASE + "/stations", headers=HEADERS, timeout=20, verify=False)
        if sr.status_code != 200:
            return list(), f"FVG HTTP {sr.status_code}"
        raw = sr.json()
        stations = raw if isinstance(raw, list) else (raw.get("stations") or raw.get("data") or list(raw.values()))
    except Exception as e:
        return list(), f"FVG err: {str(e)[:40]}"

    def fetch_fvg_st(st):
        if not isinstance(st, dict):
            return list()
        sid = st.get("id")
        if not sid:
            return list()
        out = list()
        try:
            rs = requests.get(f"{FVG_BASE}/stations/{sid}/sensors", headers=HEADERS, timeout=15, verify=False)
            if rs.status_code != 200:
                return list()
            sdata = rs.json()
            if isinstance(sdata, dict):
                sdata = sdata.get("sensors") or sdata.get("data") or list(sdata.values())
            idro_sensors = dict()
            for s in sdata:
                if not isinstance(s, dict):
                    continue
                txt = json.dumps(s).lower()
                unit = str(s.get("unit") or "").lower()
                if "idro" in txt or "livello" in txt or unit in ("m", "cm"):
                    idro_sensors[s.get("id")] = s
            if not idro_sensors:
                return list()
            rm = requests.get(f"{FVG_BASE}/stations/{sid}/measures", headers=HEADERS, timeout=15, verify=False)
            if rm.status_code != 200:
                return list()
            mdata = rm.json()
            if isinstance(mdata, dict):
                mdata = mdata.get("measures") or mdata.get("data") or list(mdata.values())
            by_sens = dict()
            for m in mdata:
                if not isinstance(m, dict):
                    continue
                sens_id = m.get("sensor_id") or m.get("sensorId")
                if sens_id in idro_sensors:
                    by_sens.setdefault(sens_id, list()).append(m)
            for sens_id, mlist in by_sens.items():
                s = idro_sensors[sens_id]
                unit = str(s.get("unit") or "").lower()
                last = mlist[-1]
                val = to_float(last.get("value"))
                if val is None:
                    continue
                prev = to_float(mlist[-2].get("value")) if len(mlist) >= 2 else None
                if unit == "cm":
                    val /= 100.0
                    if prev is not None:
                        prev /= 100.0
                s1 = to_float(s.get("threshold1") or s.get("warningThreshold") or s.get("soglia1") or st.get("threshold1"))
                s2 = to_float(s.get("threshold2") or s.get("preAlarmThreshold") or s.get("soglia2") or st.get("threshold2"))
                s3 = to_float(s.get("threshold3") or s.get("alarmThreshold") or s.get("soglia3") or st.get("threshold3"))
                if unit == "cm":
                    if s1: s1 /= 100.0
                    if s2: s2 /= 100.0
                    if s3: s3 /= 100.0
                ora = last.get("timestamp") or last.get("date") or datetime.now(ZoneInfo("Europe/Rome")).strftime("%d/%m/%y %H:%M")
                out.append({
                    "reg": "PROTEZIONE CIVILE REGIONE AUTONOMA FRIULI VENEZIA GIULIA",
                    "fonte": "Protezione Civile della Regione Friuli Venezia Giulia",
                    "key": f"FVG_{sid}_{sens_id}",
                    "nome": st.get("name") or f"Stazione {sid}",
                    "fiume": st.get("river") or st.get("basin") or "Bacino FVG",
                    "val": val,
                    "prev": prev,
                    "ora": ora,
                    "s1": s1,
                    "s2": s2,
                    "s3": s3,
                })
        except Exception:
            pass
        return out

    with ThreadPoolExecutor(max_workers=12) as ex:
        results = [item for sub in ex.map(fetch_fvg_st, stations) for item in sub]
    con_soglia = [x for x in results if x["s1"] is not None and x["s1"] > 0]
    return results, f"FVG: {len(results)} idro ({len(con_soglia)} con soglia)"

if __name__ == "__main__":
    stato = load_json(STATE_FILE, dict())
    prefs = load_json(PREF_FILE, {"filtri": list(), "soglie_manuali": dict(), "last_update_id": 0, "pending_cmd": "", "pending_staz": ""})
    ask_stato = process_telegram_commands(prefs)
    filtri = prefs.get("filtri", list())
    custom_soglie = prefs.get("soglie_manuali", dict())
    ven_all, res_ven = get_arpav_all()
    fvg_all, res_fvg = get_fvg_all()
    all_stations = ven_all + fvg_all
    first_run = (len(stato) == 0)
    righe_stato = list()
    for item in all_stations:
        full_label = f"{item['nome']} {item['fiume']}"
        if not match_filtri(full_label, filtri):
            continue
        val = item["val"]
        s1_man = get_custom_soglia(full_label, custom_soglie)
        s1 = s1_man if (s1_man is not None and s1_man > 0) else item["s1"]
        s2 = None if (s1_man is not None and s1_man > 0) else item["s2"]
        s3 = None if (s1_man is not None and s1_man > 0) else item["s3"]
        if item["prev"] is not None:
            diff = val - item["prev"]
            segno = "+" if diff >= 0 else "-"
            tend = f"{segno} {abs(diff):.2f}"
        else:
            tend = "N.D."
        has_soglia = (s1 is not None and s1 > 0)
        key = item["key"]
        old_soglia = stato.get(key, dict()).get("soglia", 0)
        new_soglia = calc_level(val, s1, s2, s3) if has_soglia else 0
        if ask_stato and filtri:
            s_txt = f" (guardia {s1:.2f}m)" if has_soglia else " (senza soglia)"
            righe_stato.append(f"• <b>{item['nome']}</b>: <b>{val:.2f}m</b>{s_txt}")
        if has_soglia:
            if ask_stato and not filtri and new_soglia > 0:
                _, cod_txt = badge_criticita(new_soglia)
                righe_stato.append(f"• <b>{item['nome']}</b>: <b>{val:.2f}m</b> ({cod_txt})")
            if new_soglia != old_soglia:
                send_telegram(format_alert(item, s1, new_soglia, tend))
        stato[key] = {"nome": item["nome"], "soglia": new_soglia, "val": val, "ora": item["ora"]}
    if ask_stato:
        if righe_stato:
            titolo = "📊 <b>Stazioni scelte:</b>\n" if filtri else "⚠️ <b>Stazioni attualmente sopra soglia:</b>\n"
            send_telegram(titolo + "\n".join(righe_stato))
        else:
            send_telegram("✅ Nessuna stazione sopra soglia (o nessuna stazione trovata con i filtri attuali).")
    save_json(STATE_FILE, stato)
    save_json(PREF_FILE, prefs)
    if first_run:
        send_telegram(f"🤖 <b>Diagnostica avvio bot:</b>\n• {res_ven}\n• {res_fvg}\n• Totale idrometri salvati: <b>{len(stato)}</b>")
