import os
import json
import re
import math
import logging
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# ============================================================
# CONFIGURAZIONE
# ============================================================

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"]).strip()

STATE_FILE = "stato.json"
PREF_FILE = "preferenze.json"

TG_BASE = "https://api.telegram.org/bot"
ARPAV_BASE = "https://meteo.arpa.veneto.it/meteo/dati_meteo/xml/"
FVG_BASE = "https://monitor.protezionecivile.fvg.it/api"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MonitorIdrico/2.0)",
    "Accept": "application/json, application/xml, text/xml, */*",
}
TIMEZONE = ZoneInfo("Europe/Rome")
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(message)s",
)
LOG = logging.getLogger("monitor-idrico")

# Il filtro è semantico: l'unità m/cm da sola NON basta.
# Include livelli di fiumi, torrenti, laghi, invasi, falde,
# maree e livelli costieri; esclude neve, meteo e portata.
WATER_LEVEL_TERMS = (
    "idrom", "idro", "livello", "marea", "mare", "lago",
    "invaso", "bacino", "laguna", "falda", "costiero",
    "acqua", "water level",
)
NON_WATER_TERMS = (
    "neve", "nivo", "snow", "pressione", "barometr",
    "temperatura", "termometr", "piogg", "precipit",
    "pluvi", "vento", "anemometr", "umidita", "radiaz",
    "portata", "velocita", "battente neve",
)


# ============================================================
# UTILITÀ E FILE JSON
# ============================================================

def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data
    except (OSError, json.JSONDecodeError) as exc:
        LOG.error("Impossibile leggere %s: %s", path, exc)
        # Non sovrascrivere automaticamente un file illeggibile.
        raise RuntimeError(
            f"Il file {path} non è leggibile. Correggilo prima di continuare."
        ) from exc


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def now_text():
    return datetime.now(TIMEZONE).strftime("%d/%m/%y %H:%M")


def to_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).strip().replace(",", "."))
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def clean_text(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def html_escape(value):
    from html import escape
    return escape(str(value or ""))


# ============================================================
# TELEGRAM
# ============================================================

def send_telegram(message):
    url = f"{TG_BASE}{TOKEN}/sendMessage"
    # Telegram limita il testo a 4096 caratteri.
    for start in range(0, len(message), 3800):
        chunk = message[start:start + 3800]
        try:
            response = SESSION.post(
                url,
                json={
                    "chat_id": CHAT_ID,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                LOG.error("Telegram ha rifiutato il messaggio: %s", payload)
        except requests.RequestException as exc:
            LOG.error("Invio Telegram non riuscito: %s", exc)


# ============================================================
# SOGLIE E LIVELLI
# ============================================================

LEVEL_NAMES = {
    0: ("🟢", "SOTTO SOGLIA"),
    1: ("🟡", "SOGLIA DI GUARDIA"),
    2: ("🟠", "SOGLIA ARANCIONE"),
    3: ("🔴", "SOGLIA ROSSA"),
}


def calc_level(value, s1, s2, s3):
    level = 0
    for number, threshold in ((1, s1), (2, s2), (3, s3)):
        if threshold is not None and value >= threshold:
            level = number
    return level


def normalize_thresholds(s1, s2, s3):
    values = [to_float(s1), to_float(s2), to_float(s3)]
    present = [v for v in values if v is not None]
    if any(present[i] >= present[i + 1] for i in range(len(present) - 1)):
        return None
    return tuple(values)


def threshold_text(value):
    return "N.D." if value is None else f"{value:.2f} m"


def get_station_overrides(station_text, custom_thresholds):
    """Compatibilità con il vecchio formato: nome stazione -> numero (guardia)."""
    wanted = clean_text(station_text).casefold()
    for key, raw in custom_thresholds.items():
        candidate = clean_text(key).casefold()
        if candidate == wanted or (candidate and candidate in wanted):
            if isinstance(raw, dict):
                return {
                    "s1": to_float(raw.get("s1")),
                    "s2": to_float(raw.get("s2")),
                    "s3": to_float(raw.get("s3")),
                }
            # Vecchio preferenze.json: il numero rappresentava solo la guardia.
            return {"s1": to_float(raw), "s2": None, "s3": None}
    return {"s1": None, "s2": None, "s3": None}


def apply_threshold_overrides(item, custom_thresholds):
    result = {"s1": item.get("s1"), "s2": item.get("s2"), "s3": item.get("s3")}
    overrides = get_station_overrides(
        f"{item.get('nome', '')} {item.get('fiume', '')}",
        custom_thresholds,
    )
    for key in ("s1", "s2", "s3"):
        if overrides[key] is not None:
            result[key] = overrides[key]
    normalized = normalize_thresholds(result["s1"], result["s2"], result["s3"])
    if normalized is None:
        LOG.warning(
            "Soglie non ordinate per %s: %s",
            item.get("nome"), result
        )
        return {"s1": None, "s2": None, "s3": None}
    return dict(zip(("s1", "s2", "s3"), normalized))


def parse_threshold_input(text):
    """
    Restituisce tre valori:
      numero = imposta override
      '-'    = lascia invariata la soglia attuale/ufficiale
      'default' = rimuove l'override di quella soglia
    """
    parts = text.split()
    if len(parts) != 3:
        return None
    values = []
    for part in parts:
        if part.lower() in ("-", "default"):
            values.append(part.lower())
            continue
        value = to_float(part)
        if value is None:
            return None
        values.append(value)
    numeric = [v for v in values if isinstance(v, float)]
    if any(numeric[i] >= numeric[i + 1] for i in range(len(numeric) - 1)):
        return None
    return values


def set_station_overrides(custom_thresholds, station, values):
    current = custom_thresholds.get(station, {})
    if not isinstance(current, dict):
        current = {"s1": current}
    updated = dict(current)
    for key, value in zip(("s1", "s2", "s3"), values):
        if value == "default":
            updated.pop(key, None)
        elif value == "-":
            pass
        else:
            updated[key] = value
    if updated:
        custom_thresholds[station] = updated
    else:
        custom_thresholds.pop(station, None)


def badge_criticita(level):
    return LEVEL_NAMES.get(level, LEVEL_NAMES[0])


def split_data_ora(timestamp):
    value = str(timestamp or "").strip()
    if " " in value:
        date_part, time_part = value.split(" ", 1)
        return date_part, time_part[:5]
    if "T" in value:
        date_part, time_part = value.split("T", 1)
        return date_part, time_part[:5]
    return value or "N.D.", "N.D."


def crossed_levels(old_level, new_level):
    if new_level > old_level:
        return [
            (level, "superata")
            for level in range(old_level + 1, new_level + 1)
        ]
    if new_level < old_level:
        return [
            (level, "rientro sotto")
            for level in range(old_level, new_level, -1)
        ]
    return []


def format_alert(item, thresholds, old_level, new_level, tendency):
    dot, label = badge_criticita(new_level)
    date_text, time_text = split_data_ora(item.get("ora"))
    direction = "in aumento" if new_level > old_level else "in diminuzione"
    transitions = crossed_levels(old_level, new_level)

    if new_level > old_level:
        details = ", ".join(
            LEVEL_NAMES[level][1].lower() for level, _ in transitions
        )
        transition_text = f"🚨 Soglie superate tra due rilevazioni: <b>{details}</b>."
    else:
        details = ", ".join(
            LEVEL_NAMES[level][1].lower() for level, _ in transitions
        )
        transition_text = f"↘️ Rientro sotto: <b>{details}</b>."

    body_name = html_escape(item.get("nome", "Stazione"))
    waterbody = html_escape(item.get("fiume", "Corpo idrico"))
    region = html_escape(item.get("reg", ""))
    source = html_escape(item.get("fonte", ""))
    unit = item.get("unit", "m")
    unit = html_escape(unit)

    return (
        f"<i>🕗 Rilevamento</i> <b>{html_escape(date_text)}</b> ore "
        f"<b>{html_escape(time_text)}</b>\n\n"
        f"<i>🚨 Regione:</i> <b>{region}</b>\n\n"
        f"{dot} <i>Livello attuale:</i> <b>{label}</b>\n\n"
        f"<i>🌊 Corpo idrico:</i> <b>{waterbody}</b>\n\n"
        f"<i>📍 Stazione:</i> <b>{body_name}</b>\n\n"
        f"<i>📏 Livello rilevato:</i> <b>{item['val']:.3f} {unit}</b>\n\n"
        f"<i>🟡 Guardia:</i> <b>{threshold_text(thresholds['s1'])}</b>\n"
        f"<i>🟠 Arancione:</i> <b>{threshold_text(thresholds['s2'])}</b>\n"
        f"<i>🔴 Rossa:</i> <b>{threshold_text(thresholds['s3'])}</b>\n\n"
        f"{transition_text}\n\n"
        f"<i>📈 Tendenza:</i> <b>{html_escape(tendency)}</b> "
        f"({direction})\n\n"
        f"<i>Fonte: {source}</i>"
    )


# ============================================================
# FILTRI E COMANDI TELEGRAM
# ============================================================

def match_filtri(station_text, filters):
    if not filters:
        return True
    text = clean_text(station_text).casefold()
    return any(clean_text(f).casefold() in text for f in filters)


def process_telegram_commands(prefs):
    offset = int(prefs.get("last_update_id", 0) or 0)
    url = f"{TG_BASE}{TOKEN}/getUpdates"
    ask_status = False

    try:
        response = SESSION.get(
            url,
            params={"offset": offset + 1, "timeout": 5},
            timeout=15,
        )
        response.raise_for_status()
        updates = response.json().get("result", [])
    except (requests.RequestException, ValueError) as exc:
        LOG.error("Lettura comandi Telegram non riuscita: %s", exc)
        return False

    filters = prefs.setdefault("filtri", [])
    custom = prefs.setdefault("soglie_manuali", {})
    pending = prefs.get("pending_cmd", "")
    pending_station = prefs.get("pending_staz", "")

    for update in updates:
        update_id = update.get("update_id", 0)
        prefs["last_update_id"] = max(
            int(prefs.get("last_update_id", 0) or 0), int(update_id)
        )

        message = update.get("message") or {}
        if str((message.get("chat") or {}).get("id", "")) != CHAT_ID:
            continue

        text = clean_text(message.get("text"))
        if not text:
            continue

        if text == "/annulla":
            pending = ""
            pending_station = ""
            send_telegram("Operazione annullata.")
            continue

        if not text.startswith("/") and pending:
            if pending == "aggiungi":
                if text.casefold() not in [x.casefold() for x in filters]:
                    filters.append(text)
                    send_telegram(
                        f"✅ Aggiunto <b>{html_escape(text)}</b> al monitoraggio."
                    )
                else:
                    send_telegram("ℹ️ La stazione è già presente nei filtri.")
                pending = ""

            elif pending == "rimuovi":
                new_filters = [x for x in filters if x.casefold() != text.casefold()]
                if len(new_filters) < len(filters):
                    filters = new_filters
                    send_telegram(f"🗑️ Rimosso <b>{html_escape(text)}</b>.")
                else:
                    send_telegram("⚠️ Stazione non presente nei filtri.")
                pending = ""

            elif pending == "soglia_nome":
                pending_station = text
                pending = "soglia_valori"
                send_telegram(
                    f"📏 Per <b>{html_escape(text)}</b> scrivi tre soglie, "
                    "nell'ordine <b>guardia arancione rossa</b> (in metri), "
                    "esempio <code>1.20 1.80 2.30</code>.\n"
                    "Usa <code>-</code> per lasciare invariata una soglia "
                    "e <code>default</code> per rimuovere la personalizzazione."
                )

            elif pending == "soglia_valori":
                values = parse_threshold_input(text)
                if values is None:
                    send_telegram(
                        "⚠️ Formato non valido. Scrivi tre valori crescenti, "
                        "es. <code>1.20 1.80 2.30</code>. Usa /annulla per uscire."
                    )
                else:
                    set_station_overrides(custom, pending_station, values)
                    send_telegram(
                        f"✅ Soglie aggiornate per <b>{html_escape(pending_station)}</b>."
                    )
                    pending = ""
                    pending_station = ""
            continue

        if not text.startswith("/"):
            continue

        parts = text.split(maxsplit=1)
        command = parts[0].lower().split("@")[0]
        argument = parts[1].strip() if len(parts) > 1 else ""

        if command == "/start" or command == "/help":
            pending = ""
            pending_station = ""
            send_telegram(
                "<b>Comandi disponibili</b>\n"
                "/aggiungi — aggiunge un filtro\n"
                "/rimuovi — rimuove un filtro\n"
                "/soglia — personalizza guardia, arancione e rossa\n"
                "/lista — mostra filtri e soglie personalizzate\n"
                "/tutte — monitora tutte le stazioni\n"
                "/stato — riepilogo delle stazioni\n"
                "/annulla — annulla un'operazione in corso"
            )

        elif command == "/aggiungi":
            pending_station = ""
            if argument:
                if argument.casefold() not in [x.casefold() for x in filters]:
                    filters.append(argument)
                    send_telegram(f"✅ Aggiunto <b>{html_escape(argument)}</b>.")
                else:
                    send_telegram("ℹ️ Stazione già presente.")
                pending = ""
            else:
                pending = "aggiungi"
                send_telegram("Scrivi il nome del fiume, lago, invaso, marea o stazione da aggiungere.")

        elif command == "/rimuovi":
            pending_station = ""
            if argument:
                new_filters = [x for x in filters if x.casefold() != argument.casefold()]
                if len(new_filters) < len(filters):
                    filters = new_filters
                    send_telegram(f"🗑️ Rimosso <b>{html_escape(argument)}</b>.")
                else:
                    send_telegram("⚠️ Filtro non trovato.")
                pending = ""
            else:
                pending = "rimuovi"
                send_telegram("Scrivi il filtro da rimuovere.")

        elif command == "/soglia":
            if argument:
                # /soglia Nome stazione 1.20 1.80 2.30
                tokens = argument.split()
                if len(tokens) >= 4:
                    station = " ".join(tokens[:-3])
                    values = parse_threshold_input(" ".join(tokens[-3:]))
                    if values is None:
                        send_telegram(
                            "⚠️ Usa: <code>/soglia Nome stazione 1.20 1.80 2.30</code>"
                        )
                    else:
                        set_station_overrides(custom, station, values)
                        pending = ""
                        pending_station = ""
                        send_telegram(f"✅ Soglie aggiornate per <b>{html_escape(station)}</b>.")
                else:
                    pending_station = argument
                    pending = "soglia_valori"
                    send_telegram(
                        f"📏 Per <b>{html_escape(argument)}</b> scrivi "
                        "<b>guardia arancione rossa</b> in metri, es. "
                        "<code>1.20 1.80 2.30</code>. Usa '-' per non modificare "
                        "una soglia e 'default' per rimuovere il valore personalizzato."
                    )
            else:
                pending = "soglia_nome"
                pending_station = ""
                send_telegram("Scrivi il nome esatto della stazione/corpo idrico da personalizzare.")

        elif command == "/lista":
            pending = ""
            pending_station = ""
            lines = []
            if filters:
                lines.append("<b>Filtri attivi:</b>\n" + "\n".join(
                    f"• {html_escape(value)}" for value in filters
                ))
            else:
                lines.append("<b>Filtri:</b> nessuno (tutte le stazioni).")
            if custom:
                lines.append(
                    "<b>Soglie personalizzate:</b>\n" + "\n".join(
                        f"• {html_escape(key)}: " +
                        (
                            ", ".join(
                                f"{name} {threshold_text(to_float(value))}"
                                for name, value in raw.items()
                            ) if isinstance(raw, dict)
                            else f"guardia {threshold_text(to_float(raw))}"
                        )
                        for key, raw in custom.items()
                    )
                )
            send_telegram("\n\n".join(lines))

        elif command == "/tutte":
            filters = []
            pending = ""
            pending_station = ""
            send_telegram("🌍 Filtri azzerati: monitoraggio di tutte le stazioni idriche disponibili.")

        elif command == "/stato":
            pending = ""
            pending_station = ""
            ask_status = True

    prefs["filtri"] = filters
    prefs["soglie_manuali"] = custom
    prefs["pending_cmd"] = pending
    prefs["pending_staz"] = pending_station
    return ask_status


# ============================================================
# ARPAV
# ============================================================

def extract_arpav_value(data_element):
    """
    Legge il valore numerico del dato. Il chiamante seleziona prima
    un sensore identificato semanticamente come livello idrico.
    """
    preferred_tags = ("VALORE", "VM", "VAL", "MISURA", "VALUE")
    for tag in preferred_tags:
        found = data_element.findtext(tag)
        value = to_float(found)
        if value is not None:
            return value
    for attr in ("VALORE", "VM", "VAL", "VALUE"):
        value = to_float(data_element.attrib.get(attr))
        if value is not None:
            return value
    # Non usare il primo campo numerico generico: potrebbe essere quota,
    # codice o un parametro diverso dal livello idrico.
    return to_float(data_element.text)


def is_water_level_sensor(text):
    value = clean_text(text).casefold()
    if any(term in value for term in NON_WATER_TERMS):
        return False
    return any(term in value for term in WATER_LEVEL_TERMS)


def fetch_arpav_station(station_info):
    # LINK nell'indice ARPAV può essere assoluto oppure relativo.
    link = station_info.get("link")
    if not link:
        return []
    station_url = urljoin(ARPAV_BASE, link)

    try:
        response = SESSION.get(station_url, timeout=20)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        LOG.warning("ARPAV stazione %s (%s): %s", station_info.get("nome"), station_url, exc)
        return []

    output = []
    # Il formato storico ARPAV separa i sensori idrometrici e pluviometrici.
    # Manteniamo anche il formato SENSORE usato dal parser precedente, ma
    # non interpretiamo mai la pioggia come livello idrometrico.
    sensor_nodes = root.findall(".//SENSORE")
    if not sensor_nodes:
        sensor_nodes = root.findall(".//LIVIDRO")

    for sensor in sensor_nodes:
        sensor_text = " ".join([
            sensor.tag,
            sensor.findtext("TYPE") or "",
            sensor.findtext("PARAMNM") or "",
            sensor.findtext("NOME") or "",
            sensor.findtext("PARAMETRO") or "",
            sensor.findtext("TIPO") or "",
            sensor.attrib.get("PARAMNM") or "",
            sensor.attrib.get("TYPE") or "",
        ])
        # Un nodo LIVIDRO è già identificato dal formato ARPAV come
        # componente idrometrica; per SENSORE serve la verifica semantica.
        if sensor.tag.upper() != "LIVIDRO" and not is_water_level_sensor(sensor_text):
            continue

        data_rows = []
        for tag in ("DATI", "DATO", "MISURA", "VALORE"):
            data_rows.extend(sensor.findall(f".//{tag}"))
        if not data_rows:
            # In alcuni XML la serie temporale è direttamente sotto LIVIDRO.
            data_rows = [node for node in list(sensor) if len(node) > 0]
        if not data_rows:
            continue

        unique_rows = []
        seen = set()
        for row in data_rows:
            marker = (row.tag, ET.tostring(row, encoding="unicode"))
            if marker not in seen:
                seen.add(marker)
                unique_rows.append(row)
        data_rows = unique_rows

        parsed_rows = []
        for row in data_rows:
            row_value = extract_arpav_value(row)
            if row_value is not None:
                parsed_rows.append((row, row_value))
        if not parsed_rows:
            # Non si sceglie un numero arbitrario dal documento: evitiamo
            # di confondere quota, codice stazione o pioggia con il livello.
            continue

        last, value = parsed_rows[-1]
        previous = parsed_rows[-2][1] if len(parsed_rows) >= 2 else None
        timestamp = (
            last.attrib.get("ISTANTE") or last.attrib.get("DATA")
            or last.findtext("ISTANTE") or last.findtext("DATA")
            or last.findtext("ORA") or now_text()
        )
        timestamp = clean_text(timestamp)
        if len(timestamp) == 12 and timestamp.isdigit():
            timestamp = f"{timestamp[6:8]}/{timestamp[4:6]}/{timestamp[2:4]} {timestamp[8:10]}:{timestamp[10:12]}"

        thresholds = normalize_thresholds(
            sensor.findtext("SOGLIA1") or sensor.attrib.get("SOGLIA1") or station_info.get("s1"),
            sensor.findtext("SOGLIA2") or sensor.attrib.get("SOGLIA2") or station_info.get("s2"),
            sensor.findtext("SOGLIA3") or sensor.attrib.get("SOGLIA3") or station_info.get("s3"),
        )
        if thresholds is None:
            thresholds = (None, None, None)

        station_id = station_info.get("id") or station_info.get("nome")
        sensor_name = clean_text(sensor.findtext("NOME") or sensor.findtext("PARAMNM") or sensor.tag or "Livello idrico")
        station_name = clean_text(station_info.get("nome"))
        output.append({
            "reg": "PROTEZIONE CIVILE REGIONE DEL VENETO",
            "fonte": "ARPAV Veneto",
            "key": f"VEN_{station_id}",
            "nome": station_name,
            "fiume": clean_text(station_info.get("fiume") or station_info.get("bacino") or "Corpo idrico Veneto"),
            "sensore": sensor_name,
            "val": value,
            "prev": previous,
            "ora": timestamp,
            "s1": thresholds[0], "s2": thresholds[1], "s3": thresholds[2],
            "unit": "m",
        })
    return output


def get_arpav_all():
    # L'indice pubblicato nella pagina ufficiale ARPAV è stazioni_idro.xml,
    # non stazioni.xml (che non è l'indice della rete idrometrica).
    index_url = urljoin(ARPAV_BASE, "stazioni_idro.xml")
    try:
        response = SESSION.get(index_url, timeout=25)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        LOG.error("Indice idrometrico ARPAV non disponibile (%s): %s", index_url, exc)
        return [], f"ARPAV: errore lettura indice idrometrico ({type(exc).__name__})"

    station_list = []
    # Schema documentato: STAZIONE con ID, NOME, BACINO, LINK e TIPOSTAZ.
    # Accettiamo anche i nomi alternativi presenti in vecchie esportazioni.
    for station in root.findall(".//STAZIONE"):
        def first_text(*tags):
            for tag in tags:
                value = station.findtext(tag)
                if value and clean_text(value):
                    return clean_text(value)
            return ""

        station_type = first_text("TIPOSTAZ", "TIPO", "TYPE").upper()
        if station_type and station_type not in ("IDRO", "IDROMETRICA", "IDROMETRICO"):
            continue

        name = first_text("NOME", "DENOMINAZIONE", "STAZIONE")
        link = first_text("LINK", "LINKSTAZ", "URL")
        station_id = first_text("ID", "IDSTAZ", "CODICE") or name
        if not name or not link:
            LOG.warning("ARPAV: elemento stazione incompleto (ID=%r, nome=%r, link=%r)", station_id, name, link)
            continue

        station_list.append({
            "id": station_id,
            "nome": name,
            "bacino": first_text("BACINO", "CORPO_IDRICO", "CORSO_ACQUA", "FIUME"),
            "fiume": first_text("CORPO_IDRICO", "CORSO_ACQUA", "FIUME", "BACINO"),
            "link": link,
            "s1": to_float(first_text("SOGLIA1")),
            "s2": to_float(first_text("SOGLIA2")),
            "s3": to_float(first_text("SOGLIA3")),
        })

    if not station_list:
        LOG.error("ARPAV: indice XML raggiunto ma nessuna stazione valida trovata. Radice=%s", root.tag)
        return [], "ARPAV: indice letto ma nessuna stazione riconosciuta (schema XML da verificare)"

    results = []
    with ThreadPoolExecutor(max_workers=12) as executor:
        futures = [executor.submit(fetch_arpav_station, station) for station in station_list]
        for future in as_completed(futures):
            try:
                results.extend(future.result())
            except Exception:
                LOG.exception("Errore imprevisto durante lettura ARPAV")

    with_thresholds = sum(
        1 for item in results
        if any(item.get(key) is not None for key in ("s1", "s2", "s3"))
    )
    return results, f"ARPAV: {len(results)} sensori di livello su {len(station_list)} stazioni ({with_thresholds} con soglie)"


# ============================================================
# PROTEZIONE CIVILE FVG
# ============================================================

def unwrap_list(payload, keys):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, list):
                return value
        for value in payload.values():
            if isinstance(value, list):
                return value
    return []


def sensor_description(sensor):
    fields = (
        "name", "description", "parameter", "parameter_name",
        "type", "sensor_type", "label", "unit_name", "measure",
    )
    return " ".join(str(sensor.get(field) or "") for field in fields)


def fetch_fvg_station(station):
    station_id = station.get("id")
    if station_id is None:
        return []

    try:
        sensors_response = SESSION.get(
            f"{FVG_BASE}/stations/{station_id}/sensors", timeout=20
        )
        sensors_response.raise_for_status()
        sensors = unwrap_list(sensors_response.json(), ("sensors", "data"))
    except (requests.RequestException, ValueError) as exc:
        LOG.warning("FVG sensori stazione %s: %s", station_id, exc)
        return []

    water_sensors = {}
    for sensor in sensors:
        if not isinstance(sensor, dict) or sensor.get("id") is None:
            continue
        description = sensor_description(sensor)
        if not is_water_level_sensor(description):
            continue
        water_sensors[str(sensor["id"])] = sensor

    if not water_sensors:
        return []

    try:
        measures_response = SESSION.get(
            f"{FVG_BASE}/stations/{station_id}/measures", timeout=20
        )
        measures_response.raise_for_status()
        measures = unwrap_list(measures_response.json(), ("measures", "data"))
    except (requests.RequestException, ValueError) as exc:
        LOG.warning("FVG misure stazione %s: %s", station_id, exc)
        return []

    by_sensor = {}
    for measure in measures:
        if not isinstance(measure, dict):
            continue
        sensor_id = measure.get("sensor_id", measure.get("sensorId"))
        if sensor_id is None:
            continue
        sensor_id = str(sensor_id)
        if sensor_id in water_sensors:
            by_sensor.setdefault(sensor_id, []).append(measure)

    output = []
    for sensor_id, rows in by_sensor.items():
        sensor = water_sensors[sensor_id]
        rows.sort(
            key=lambda row: str(
                row.get("timestamp") or row.get("date") or row.get("datetime") or ""
            )
        )
        last = rows[-1]
        value = to_float(last.get("value", last.get("valore")))
        if value is None:
            continue
        previous = (
            to_float(rows[-2].get("value", rows[-2].get("valore")))
            if len(rows) >= 2 else None
        )

        unit_raw = clean_text(sensor.get("unit") or sensor.get("unit_name") or "m").lower()
        unit = "cm" if unit_raw in ("cm", "centimetri", "centimeter", "centimeters") else "m"
        if unit == "cm":
            value /= 100.0
            if previous is not None:
                previous /= 100.0

        thresholds_raw = (
            sensor.get("threshold1", sensor.get("warningThreshold", sensor.get("soglia1"))),
            sensor.get("threshold2", sensor.get("preAlarmThreshold", sensor.get("soglia2"))),
            sensor.get("threshold3", sensor.get("alarmThreshold", sensor.get("soglia3"))),
        )
        thresholds = normalize_thresholds(*thresholds_raw)
        if thresholds is None:
            thresholds = (None, None, None)
        if unit == "cm":
            thresholds = tuple(
                value / 100.0 if value is not None else None
                for value in thresholds
            )

        timestamp = (
            last.get("timestamp")
            or last.get("date")
            or last.get("datetime")
            or now_text()
        )
        station_name = clean_text(station.get("name") or station.get("nome") or f"Stazione {station_id}")
        waterbody = clean_text(
            station.get("water_body")
            or station.get("waterBody")
            or station.get("river")
            or station.get("lake")
            or station.get("basin")
            or station.get("name")
            or "Corpo idrico FVG"
        )
        sensor_name = clean_text(sensor_description(sensor) or "Livello idrico")

        output.append({
            "reg": "PROTEZIONE CIVILE REGIONE AUTONOMA FRIULI VENEZIA GIULIA",
            "fonte": "Protezione Civile della Regione Friuli Venezia Giulia",
            "key": f"FVG_{station_id}_{sensor_id}",
            "nome": station_name,
            "fiume": waterbody,
            "sensore": sensor_name,
            "val": value,
            "prev": previous,
            "ora": clean_text(timestamp),
            "s1": thresholds[0],
            "s2": thresholds[1],
            "s3": thresholds[2],
            "unit": "m",
        })
    return output


def get_fvg_all():
    try:
        response = SESSION.get(f"{FVG_BASE}/stations", timeout=25)
        response.raise_for_status()
        stations = unwrap_list(response.json(), ("stations", "data"))
    except (requests.RequestException, ValueError) as exc:
        LOG.error("Elenco stazioni FVG non disponibile: %s", exc)
        return [], f"FVG: errore lettura stazioni ({type(exc).__name__})"

    results = []
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(fetch_fvg_station, station) for station in stations]
        for future in as_completed(futures):
            try:
                results.extend(future.result())
            except Exception:
                LOG.exception("Errore imprevisto durante lettura FVG")

    with_thresholds = sum(
        1 for item in results
        if any(item.get(key) is not None for key in ("s1", "s2", "s3"))
    )
    return results, f"FVG: {len(results)} sensori di livello ({with_thresholds} con soglie)"


# ============================================================
# ESECUZIONE
# ============================================================

def main():
    default_prefs = {
        "filtri": [],
        "last_update_id": 0,
        "pending_cmd": "",
        "pending_staz": "",
        "soglie_manuali": {},
    }
    stato = load_json(STATE_FILE, {})
    prefs = load_json(PREF_FILE, default_prefs)

    if not isinstance(stato, dict):
        raise RuntimeError("stato.json deve contenere un oggetto JSON.")
    if not isinstance(prefs, dict):
        raise RuntimeError("preferenze.json deve contenere un oggetto JSON.")

    # Migrazione del vecchio stato pending: la prova precedente viene annullata.
    if prefs.get("pending_cmd") == "soglia_nome":
        prefs["pending_cmd"] = ""
        prefs["pending_staz"] = ""

    for key, value in default_prefs.items():
        prefs.setdefault(key, value)

    ask_status = process_telegram_commands(prefs)
    filters = prefs.get("filtri", [])
    custom_thresholds = prefs.get("soglie_manuali", {})

    veneto, veneto_status = get_arpav_all()
    fvg, fvg_status = get_fvg_all()
    all_stations = veneto + fvg

    if not all_stations:
        send_telegram(
            "⚠️ Non è stato possibile recuperare alcuna misura idrica. "
            "Non aggiorno lo storico delle stazioni per evitare di registrare "
            "dati mancanti come valori reali."
        )
        save_json(PREF_FILE, prefs)
        return

    first_run = not bool(stato)
    status_rows = []
    processed = 0

    for item in all_stations:
        full_label = f"{item.get('nome', '')} {item.get('fiume', '')} {item.get('sensore', '')}"
        if not match_filtri(full_label, filters):
            continue

        value = to_float(item.get("val"))
        if value is None:
            continue

        thresholds = apply_threshold_overrides(item, custom_thresholds)
        has_threshold = any(
            thresholds[name] is not None for name in ("s1", "s2", "s3")
        )
        key = item["key"]
        old_record = stato.get(key, {})
        old_level = int(old_record.get("soglia", 0) or 0)
        new_level = calc_level(
            value,
            thresholds["s1"],
            thresholds["s2"],
            thresholds["s3"],
        ) if has_threshold else 0

        previous = to_float(item.get("prev"))
        if previous is None:
            previous = to_float(old_record.get("val"))
        if previous is None:
            tendency = "N.D."
        else:
            difference = value - previous
            tendency = f"{'+' if difference >= 0 else '-'} {abs(difference):.3f} m"

        # Alla prima acquisizione di una stazione nuova si registra lo stato,
        # ma non si invia un falso avviso di attraversamento.
        if key in stato and new_level != old_level and has_threshold:
            send_telegram(
                format_alert(item, thresholds, old_level, new_level, tendency)
            )

        if ask_status:
            level_dot, level_name = badge_criticita(new_level)
            status_rows.append(
                f"• {level_dot} <b>{html_escape(item['nome'])}</b>: "
                f"<b>{value:.3f} m</b> — {level_name}"
            )

        stato[key] = {
            "nome": item.get("nome", ""),
            "corpo_idrico": item.get("fiume", ""),
            "sensore": item.get("sensore", ""),
            "soglia": new_level,
            "val": value,
            "ora": item.get("ora", ""),
            "s1": thresholds["s1"],
            "s2": thresholds["s2"],
            "s3": thresholds["s3"],
        }
        processed += 1

    if ask_status:
        if status_rows:
            send_telegram(
                "<b>📊 Stato monitoraggio</b>\n\n"
                + "\n".join(status_rows[:100])
                + (f"\n\n…altre {len(status_rows) - 100} stazioni." if len(status_rows) > 100 else "")
            )
        else:
            send_telegram("Nessuna stazione trovata con i filtri attuali.")

    save_json(STATE_FILE, stato)
    save_json(PREF_FILE, prefs)

    if first_run:
        send_telegram(
            "🤖 <b>Diagnostica monitoraggio idrico</b>\n"
            f"• {html_escape(veneto_status)}\n"
            f"• {html_escape(fvg_status)}\n"
            f"• Sensori elaborati: <b>{processed}</b>\n"
            "• Tipi di corpo idrico: fiumi, torrenti, laghi, invasi, "
            "lagune e maree, se pubblicati dalle fonti."
        )


if __name__ == "__main__":
    main()
