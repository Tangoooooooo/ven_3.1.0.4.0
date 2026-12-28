import os
import csv
import json
import re
import math
import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from multiuser import dispatch_user_alerts
from dao_module import get_dao_all
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ============================================================
# CONFIGURAZIONE
# ============================================================

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"]).strip()

# In modalita Cloudflare i comandi arrivano via webhook; GitHub Actions
# continua a occuparsi dell acquisizione idrometrica.
CLOUDFLARE_WORKER_URL = os.getenv("CLOUDFLARE_WORKER_URL", "").strip().rstrip("/")
CLOUDFLARE_SYNC_SECRET = os.getenv("CLOUDFLARE_SYNC_SECRET", "").strip()
CLOUDFLARE_ENABLED = bool(CLOUDFLARE_WORKER_URL and CLOUDFLARE_SYNC_SECRET)
MULTIUSER_ENABLED = os.getenv("MULTIUSER_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
if MULTIUSER_ENABLED and not CLOUDFLARE_ENABLED:
    raise RuntimeError("MULTIUSER_ENABLED richiede Cloudflare e CLOUDFLARE_SYNC_SECRET")

STATE_FILE = "stato.json"
PREF_FILE = "preferenze.json"

TG_BASE = "https://api.telegram.org/bot"
ARPAV_BASE = "https://meteo.arpa.veneto.it/meteo/dati_meteo/xml/"
FVG_BASE = "https://monitor.protezionecivile.fvg.it/api"
# File XML aggregato pubblicato da ARPAV nella sezione Open Data:
# contiene i dati idrografici delle stazioni incluse nel dataset ufficiale.
ARPAV_AGGREGATE_URL = "https://www.arpa.veneto.it/api/risorse/data-meteo/xml/Ultime48ore.xml"
# Indice JSON del portale dati ARPAV: ultimo valore disponibile per ogni stazione con sensore LIVIDRO.
ARPAV_LIVIDRO_INDEX_URL = "https://dati.ambienteveneto.it/stazioni.php?json=&sens=LIVIDRO"
ARPAV_PORTATA_INDEX_URL = "https://dati.ambienteveneto.it/stazioni.php?json=&sens=PORT"
SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/e/2PACX-1vSlOVOLzykc2XlmGtR54MGdHNzfiXN6njZJHxI0AGdsrnYbvbKCv--jrCyZ6Kn77g7cOfx_bGLYtPJd/pub?gid=0&single=true&output=csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MonitorIdrico/2.0)",
    "Accept": "application/json, application/xml, text/xml, */*",
}
TIMEZONE = ZoneInfo("Europe/Rome")

# Le letture ARPAV/FVG sono concorrenti. Il pool predefinito di requests
# (10 connessioni per host) era troppo piccolo e generava warning.
# Per le richieste GET abilitiamo anche retry automatici su timeout,
# errori temporanei di rete e risposte HTTP temporanee.
RETRY_POLICY = Retry(
    total=2,
    connect=2,
    read=1,
    status=2,
    backoff_factor=1.0,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(("GET", "HEAD")),
    respect_retry_after_header=True,
)
HTTP_ADAPTER = HTTPAdapter(
    pool_connections=12,
    pool_maxsize=12,
    max_retries=RETRY_POLICY,
    pool_block=True,
)
SESSION = requests.Session()
SESSION.headers.update(HEADERS)
SESSION.mount("https://", HTTP_ADAPTER)
SESSION.mount("http://", HTTP_ADAPTER)

# Sessione ARPAV separata: niente retry lunghi su host che non rispondono.
ARPAV_SESSION = requests.Session()
ARPAV_SESSION.headers.update(HEADERS)
ARPAV_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=Retry(total=0)))
ARPAV_SESSION.mount("http://", HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=Retry(total=0)))
ARPAV_TIMEOUT = (8, 18)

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
    "portata", "velocita", "battente neve", "onda", "onde",
    "wave", "moto ondoso", "salinita", "ossigeno disciolto",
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


def load_station_name_overrides():
    """Legge da Google Sheets la mappa nome originale -> nome personalizzato."""
    try:
        response = SESSION.get(SHEET_CSV_URL, timeout=15)
        response.raise_for_status()
        rows = csv.DictReader(response.text.lstrip("\ufeff").splitlines())
        overrides = {}
        for row in rows:
            original = clean_text(row.get("Originale", ""))
            custom = clean_text(row.get("Personalizzato", ""))
            if original and custom:
                overrides[original.casefold()] = custom
        return overrides
    except (requests.RequestException, csv.Error, UnicodeError) as exc:
        LOG.warning("Lettura nomi personalizzati Google Sheets non riuscita: %s", exc)
        return {}

def resolve_station_name(value, name_overrides):
    """Converte un nome personalizzato o originale nel nome originale canonico."""
    wanted = clean_text(value).casefold()
    if not wanted:
        return clean_text(value)
    for original_key, custom_name in name_overrides.items():
        if clean_text(custom_name).casefold() == wanted:
            return original_key
    return clean_text(value)


def display_station_name(value, name_overrides):
    """Restituisce il nome personalizzato, mantenendo esattamente il case del foglio."""
    original = clean_text(value)
    return name_overrides.get(original.casefold(), original)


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
    4: ("🔴", "SOGLIA DI ESONDAZIONE"),
}


def calc_level(value, s1, s2, s3, s4=None, s0=None):
    """Calcola il livello di allerta; S0 è la soglia di rientro sotto S1."""
    level = 0
    for number, threshold in ((1, s1), (2, s2), (3, s3), (4, s4)):
        if threshold is not None and value >= threshold:
            level = number
    return level


def normalize_thresholds(s1, s2, s3, s4=None, s0=None):
    """Restituisce S1-S4 e S0; S0 deve essere inferiore a S1."""
    values = [to_float(s1), to_float(s2), to_float(s3), to_float(s4), to_float(s0)]
    present_main = [v for v in values[:4] if v is not None]
    if any(present_main[i] >= present_main[i + 1] for i in range(len(present_main) - 1)):
        return None
    if values[4] is not None and values[0] is not None and values[4] >= values[0]:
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
                    "s4": to_float(raw.get("s4")),
                    "s0": to_float(raw.get("s0")),
                }
            # Vecchio preferenze.json: il numero rappresentava solo la guardia.
            return {"s1": to_float(raw), "s2": None, "s3": None, "s4": None, "s0": None}
    return {"s1": None, "s2": None, "s3": None, "s4": None, "s0": None}


def apply_threshold_overrides(item, custom_thresholds):
    result = {key: item.get(key) for key in ("s1", "s2", "s3", "s4", "s0")}
    overrides = get_station_overrides(
        f"{item.get('nome', '')} {item.get('fiume', '')}",
        custom_thresholds,
    )
    for key in ("s1", "s2", "s3", "s4", "s0"):
        if overrides[key] is not None:
            result[key] = overrides[key]
    normalized = normalize_thresholds(result["s1"], result["s2"], result["s3"], result["s4"], result["s0"])
    if normalized is None:
        LOG.warning(
            "Soglie non ordinate per %s: %s",
            item.get("nome"), result
        )
        return {"s1": None, "s2": None, "s3": None, "s4": None, "s0": None}
    return dict(zip(("s1", "s2", "s3", "s4", "s0"), normalized))


def parse_threshold_input(text):
    """
    Restituisce cinque valori (S1 S2 S3 S4 S0):
      numero = imposta override
      '-'    = lascia invariata la soglia attuale/ufficiale
      'default' = rimuove l'override di quella soglia
    """
    parts = text.split()
    if len(parts) not in (4, 5):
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
    if len(values) == 4:
        values.append("-")
    main_numeric = [v for v in values[:4] if isinstance(v, float)]
    if any(main_numeric[i] >= main_numeric[i + 1] for i in range(len(main_numeric) - 1)):
        return None
    if isinstance(values[4], float) and isinstance(values[0], float) and values[4] >= values[0]:
        return None
    return values


def set_station_overrides(custom_thresholds, station, values):
    current = custom_thresholds.get(station, {})
    if not isinstance(current, dict):
        current = {"s1": current}
    updated = dict(current)
    for key, value in zip(("s1", "s2", "s3", "s4", "s0"), values):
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


def sentence_case(value):
    text = clean_text(value).lower()
    return text[:1].upper() + text[1:] if text else text


def format_region_label(value):
    normalized = clean_text(value).casefold()
    if "friuli" in normalized or normalized == "fvg":
        return "Protezione civile Regione Autonoma Friuli Venezia Giulia"
    if "veneto" in normalized or normalized == "ven":
        return "Protezione civile Regione del Veneto"
    return sentence_case(value)


def format_alert(item, thresholds, old_level, new_level, tendency):
    if old_level == 1 and new_level == 0 and thresholds.get("s0") is not None:
        date_text, time_text = split_data_ora(item.get("ora"))
        return (
            f"🟢 <b>RIENTRO ALLA SOGLIA S0</b>\n\n"
            f"📍 <b>{html_escape(item.get('nome_personalizzato') or item.get('nome', 'Stazione'))}</b>\n"
            f"🌊 {html_escape(item.get('fiume', 'Corpo idrico'))}\n"
            f"📏 Livello rilevato: <b>{item['val']:.2f} m</b>\n"
            f"📉 Soglia S0: <b>{thresholds['s0']:.2f} m</b>\n"
            f"🕗 {html_escape(date_text)} {html_escape(time_text)}\n"
            f"↘️ Il livello è rientrato da S1 a S0."
        )
    # Il messaggio segue i layout concordati per i quattro colori.
    # Il livello 4 resta rosso e sostituisce la quarta soglia con l'avviso
    # di possibile esondazione; i valori provengono sempre dai dati acquisiti.
    alert_levels = {
        0: ("🟢", "CODICE VERDE", "ORDINARIA"),
        1: ("🟡", "CODICE GIALLO", "ATTENZIONE"),
        2: ("🟠", "CODICE ARANCIONE", "PREALLARME"),
        3: ("🔴", "CODICE ROSSO", "ALLARME"),
        4: ("🔴", "CODICE ROSSO", "EMERGENZA IN CORSO"),
    }
    dot, criticity, phase = alert_levels.get(new_level, alert_levels[0])
    criticity = sentence_case(criticity)
    phase = sentence_case(phase)
    date_text, time_text = split_data_ora(item.get("ora"))

    station = html_escape(item.get("nome_personalizzato") or item.get("nome", "Stazione"))
    region = html_escape(format_region_label(item.get("reg", "")))
    waterbody = html_escape(sentence_case(item.get("fiume", "Corpo idrico")))
    unit = html_escape(item.get("unit", "m"))
    value_text = f"{item['val']:.2f} {unit}"
    tendency_text = html_escape(tendency)
    flow_value = to_float(item.get("portata"))
    flow_line = (
        f"\n\n♒ <i>Portata:</i> <b>{flow_value:.1f} m³/s</b>"
        if flow_value is not None else ""
    )

    def threshold_value(value):
        return "N.D." if value is None else f"{value:.2f}"

    threshold_lines = {
        1: f"⚠️ <i>Prima soglia di guardia:</i> <b>{threshold_value(thresholds['s1'])}</b>\n",
        2: f"⚠️ <i>Seconda soglia di guardia:</i> <b>{threshold_value(thresholds['s2'])}</b>\n",
        3: f"⚠️ <i>Terza soglia di guardia:</i> <b>{threshold_value(thresholds['s3'])}</b>\n",
    }
    threshold_line = threshold_lines.get(new_level, "")
    flood_line = (
        "⚠️ <i>Possibile esondazione in corso</i>\n"
        if new_level >= 4 else ""
    )

    return (
        f"📍 <i>Stazione:</i>\n"
        f"<b>{station}</b>\n\n"
        f"🕗 <i>Rilevamento del</i> <b>{html_escape(date_text)} {html_escape(time_text)}</b>\n\n"
        f"🏛️ <i>Regione:</i> <b>{region}</b>\n\n"
        f"{dot} <i>Allertamento Criticità:</i> <b>{criticity}</b>\n\n"
        f"🚨 <i>Fase operativa:</i> <b>{phase}</b>\n\n"
        f"🌊 <i>Fiume:</i> <b>{waterbody}</b>\n\n"
        f"{threshold_line}"
        f"{flood_line}\n"
        f"❗ <i>Livello rilevato:</i> <b>{value_text}</b>\n\n"
        f"📉 <i>Tendenza rilevata:</i> <b>{tendency_text}</b>"
        f"{flow_line}"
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
    name_overrides = load_station_name_overrides()
    filters[:] = [resolve_station_name(value, name_overrides) for value in filters]
    normalized_custom = {}
    for key, value in custom.items():
        normalized_custom[resolve_station_name(key, name_overrides)] = value
    custom.clear()
    custom.update(normalized_custom)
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
                canonical = resolve_station_name(text, name_overrides)
                if canonical.casefold() not in [x.casefold() for x in filters]:
                    filters.append(canonical)
                    prefs["monitor_nessuna"] = False
                    send_telegram(
                        f"✅ Aggiunto <b>{html_escape(display_station_name(canonical, name_overrides))}</b> al monitoraggio."
                    )
                else:
                    send_telegram("ℹ️ La stazione è già presente nei filtri.")
                pending = ""

            elif pending == "rimuovi":
                canonical = resolve_station_name(text, name_overrides)
                new_filters = [x for x in filters if x.casefold() != canonical.casefold()]
                if len(new_filters) < len(filters):
                    filters = new_filters
                    send_telegram(f"🗑️ Rimosso <b>{html_escape(display_station_name(canonical, name_overrides))}</b>.")
                else:
                    send_telegram("⚠️ Stazione non presente nei filtri.")
                pending = ""

            elif pending == "soglia_nome":
                pending_station = resolve_station_name(text, name_overrides)
                pending = "soglia_valori"
                send_telegram(
                    f"📏 Per <b>{html_escape(display_station_name(pending_station, name_overrides))}</b> scrivi le soglie "
                    "nell'ordine <b>S1 S2 S3 S4 S0</b> (in metri), "
                    "esempio <code>1.20 1.80 2.30 2.80 0.90</code>. S0 deve essere inferiore a S1.\n"
                    "Usa <code>-</code> per lasciare invariata una soglia "
                    "e <code>default</code> per rimuovere la personalizzazione."
                )

            elif pending == "soglia_valori":
                values = parse_threshold_input(text)
                if values is None:
                    send_telegram(
                        "⚠️ Formato non valido. Scrivi S1 S2 S3 S4 e, facoltativamente, S0 "
                        "(inferiore a S1), es. <code>1.20 1.80 2.30 2.80 0.90</code>. Usa /annulla per uscire."
                    )
                else:
                    set_station_overrides(custom, pending_station, values)
                    send_telegram(
                        f"✅ Soglie aggiornate per <b>{html_escape(display_station_name(pending_station, name_overrides))}</b>."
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
                "/soglia — personalizza guardia, arancione, rossa ed esondazione\n"
                "/lista — mostra filtri e soglie personalizzate\n"
                "/aggiungitutte — monitora tutte le stazioni\n"
                "/rimuovitutte — disattiva tutte le stazioni\n"
                "/stato — riepilogo delle stazioni\n"
                "/annulla — annulla un'operazione in corso\n\n"
                "<i>Fonti:</i> <a href=\"https://www.arpa.veneto.it/dati-ambientali/open-data/dati-arpav-in-formato-xml\">ARPAV Veneto</a> "
                "e <a href=\"https://monitor.protezionecivile.fvg.it/api/apidocs/index.html\">Protezione Civile FVG</a>; "
                "dati riutilizzati secondo CC BY 4.0 e rielaborati da un bot indipendente.\n"
                "<a href=\"https://creativecommons.org/licenses/by/4.0/\">Licenza CC BY 4.0</a>. "
                "Il bot non è un servizio ufficiale di allerta."
            )

        elif command == "/aggiungi":
            pending_station = ""
            if argument:
                canonical = resolve_station_name(argument, name_overrides)
                if canonical.casefold() not in [x.casefold() for x in filters]:
                    filters.append(canonical)
                    prefs["monitor_nessuna"] = False
                    send_telegram(f"✅ Aggiunto <b>{html_escape(display_station_name(canonical, name_overrides))}</b>.")
                else:
                    send_telegram("ℹ️ Stazione già presente.")
                pending = ""
            else:
                pending = "aggiungi"
                send_telegram("Scrivi il nome del fiume, lago, invaso, marea o stazione da aggiungere.")

        elif command == "/rimuovi":
            pending_station = ""
            if argument:
                canonical = resolve_station_name(argument, name_overrides)
                new_filters = [x for x in filters if x.casefold() != canonical.casefold()]
                if len(new_filters) < len(filters):
                    filters = new_filters
                    send_telegram(f"🗑️ Rimosso <b>{html_escape(display_station_name(canonical, name_overrides))}</b>.")
                else:
                    send_telegram("⚠️ Filtro non trovato.")
                pending = ""
            else:
                pending = "rimuovi"
                send_telegram("Scrivi il filtro da rimuovere.")

        elif command == "/soglia":
            if argument:
                # /soglia Nome stazione S1 S2 S3 S4 [S0]
                tokens = argument.split()
                if len(tokens) >= 5:
                    count = 5
                    values = parse_threshold_input(" ".join(tokens[-5:])) if len(tokens) >= 6 else None
                    if values is None:
                        count = 4
                        values = parse_threshold_input(" ".join(tokens[-4:]))
                    station = resolve_station_name(" ".join(tokens[:-count]), name_overrides)
                    if values is None:
                        send_telegram(
                            "⚠️ Usa: <code>/soglia Nome stazione S1 S2 S3 S4 [S0]</code>"
                        )
                    else:
                        set_station_overrides(custom, station, values)
                        pending = ""
                        pending_station = ""
                        send_telegram(f"✅ Soglie aggiornate per <b>{html_escape(display_station_name(station, name_overrides))}</b>.")
                else:
                    pending_station = resolve_station_name(argument, name_overrides)
                    pending = "soglia_valori"
                    send_telegram(
                        f"📏 Per <b>{html_escape(display_station_name(pending_station, name_overrides))}</b> scrivi "
                        "<b>S1 S2 S3 S4 S0</b> in metri, es. "
                        "<code>1.20 1.80 2.30 2.80 0.90</code>. S0 deve essere inferiore a S1. Usa '-' per non modificare "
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
            if prefs.get("monitor_nessuna") is True:
                lines.append("<b>Monitoraggio:</b> disattivato per tutte le stazioni.")
            elif filters:
                lines.append("<b>Filtri attivi:</b>\n" + "\n".join(
                    f"• {html_escape(display_station_name(value, name_overrides))}" for value in filters
                ))
            else:
                lines.append("<b>Filtri:</b> nessuno (tutte le stazioni).")
            if custom:
                lines.append(
                    "<b>Soglie personalizzate:</b>\n" + "\n".join(
                        f"• {html_escape(display_station_name(key, name_overrides))}: " +
                        (
                            ", ".join(
                                ("Possibile esondazione in corso" if name == "s4" and to_float(value) is not None else f"{name} {threshold_text(to_float(value))}")
                                for name, value in raw.items()
                            ) if isinstance(raw, dict)
                            else f"guardia {threshold_text(to_float(raw))}"
                        )
                        for key, raw in custom.items()
                    )
                )
            send_telegram("\n\n".join(lines))

        elif command in ("/aggiungitutte", "/tutte"):
            filters = []
            prefs["monitor_nessuna"] = False
            pending = ""
            pending_station = ""
            send_telegram("🌍 Monitoraggio attivato per tutte le stazioni Veneto e Friuli Venezia Giulia.")

        elif command == "/rimuovitutte":
            filters = []
            prefs["monitor_nessuna"] = True
            pending = ""
            pending_station = ""
            send_telegram("⏸️ Monitoraggio disattivato per tutte le stazioni. Lo storico e le soglie personalizzate restano conservati.")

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
        response = ARPAV_SESSION.get(station_url, timeout=ARPAV_TIMEOUT)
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
            sensor.findtext("SOGLIA4") or sensor.attrib.get("SOGLIA4") or station_info.get("s4"),
            sensor.findtext("SOGLIA0") or sensor.attrib.get("SOGLIA0") or station_info.get("s0"),
        )
        if thresholds is None:
            thresholds = (None, None, None, None, None)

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
            "s1": thresholds[0], "s2": thresholds[1], "s3": thresholds[2], "s4": thresholds[3], "s0": thresholds[4],
            "unit": "m",
        })
    return output


def _xml_tag(node):
    """Nome XML normalizzato, senza namespace e differenze maiuscole/minuscole."""
    return str(node.tag).split("}")[-1].replace("-", "_").upper()


def _xml_first_text(node, names):
    wanted = {str(name).upper() for name in names}
    # Preferisce i figli diretti, per evitare di prendere ad esempio l'ID del sensore.
    for child in list(node):
        if _xml_tag(child) in wanted and clean_text(child.text):
            return clean_text(child.text)
    for child in node.iter():
        if child is node:
            continue
        if _xml_tag(child) in wanted and clean_text(child.text):
            return clean_text(child.text)
    return ""


def _xml_sensor_text(sensor):
    parts = [str(sensor.tag)]
    parts.extend(str(value) for value in sensor.attrib.values())
    parts.extend(clean_text(value) for value in sensor.itertext() if clean_text(value))
    return " ".join(parts)


def _parse_arpav_sensor(sensor, station_info):
    sensor_tag = _xml_tag(sensor)
    sensor_text = _xml_sensor_text(sensor)
    # LIVIDRO è il nodo esplicito usato dal formato idrometrico ARPAV.
    if sensor_tag not in {"LIVIDRO", "LIVELLO_IDROMETRICO", "IDROMETRIA"} and not is_water_level_sensor(sensor_text):
        return None

    # Prima si scelgono i contenitori-riga (DATI/DATO/MISURA), così il
    # valore VM/VALORE al loro interno non viene contato una seconda volta.
    row_tags = {"DATI", "DATO", "MISURA"}
    rows = [node for node in sensor.iter() if node is not sensor and _xml_tag(node) in row_tags]
    if not rows:
        rows = [node for node in sensor.iter() if node is not sensor and _xml_tag(node) in {"VALORE", "VM", "VALUE"}]
    if not rows:
        rows = [sensor]

    parsed = []
    seen = set()
    for row in rows:
        signature = ET.tostring(row, encoding="unicode")
        if signature in seen:
            continue
        seen.add(signature)
        value = extract_arpav_value(row)
        if value is not None:
            parsed.append((row, value))
    if not parsed:
        return None

    # I file ARPAV presentano le righe in ordine temporale; manteniamo
    # l'ordine originale perché alcuni XML usano date italiane non ordinabili
    # lessicograficamente.
    def row_timestamp(row):
        return clean_text(
            row.attrib.get("ISTANTE") or row.attrib.get("DATA") or row.attrib.get("DT")
            or _xml_first_text(row, ("ISTANTE", "DATA", "ORA", "DATETIME", "DT"))
        )

    last, value = parsed[-1]
    previous = parsed[-2][1] if len(parsed) >= 2 else None
    timestamp = row_timestamp(last) or _xml_first_text(sensor, ("ISTANTE", "DATA", "ORA", "DATETIME", "DT")) or "N.D."
    if len(timestamp) == 12 and timestamp.isdigit():
        timestamp = f"{timestamp[6:8]}/{timestamp[4:6]}/{timestamp[2:4]} {timestamp[8:10]}:{timestamp[10:12]}"

    thresholds = normalize_thresholds(
        _xml_first_text(sensor, ("SOGLIA1",)) or station_info.get("s1"),
        _xml_first_text(sensor, ("SOGLIA2",)) or station_info.get("s2"),
        _xml_first_text(sensor, ("SOGLIA3",)) or station_info.get("s3"),
        _xml_first_text(sensor, ("SOGLIA4",)) or station_info.get("s4"),
        _xml_first_text(sensor, ("SOGLIA0",)) or station_info.get("s0"),
    )
    if thresholds is None:
        thresholds = (None, None, None, None, None)

    station_id = station_info.get("id") or station_info.get("nome")
    sensor_name = (
        _xml_first_text(sensor, ("NOME", "PARAMNM", "PARAMETRO", "TYPE"))
        or sensor_tag or "Livello idrico"
    )
    return {
        "reg": "PROTEZIONE CIVILE REGIONE DEL VENETO",
        "fonte": "ARPAV Veneto",
        "key": f"VEN_{station_id}",
        "nome": clean_text(station_info.get("nome")),
        "fiume": clean_text(station_info.get("fiume") or station_info.get("bacino") or "Corpo idrico Veneto"),
        "sensore": clean_text(sensor_name),
        "val": value,
        "prev": previous,
        "ora": timestamp,
        "s1": thresholds[0], "s2": thresholds[1], "s3": thresholds[2], "s4": thresholds[3], "s0": thresholds[4],
        "unit": "m",
    }


def parse_arpav_aggregate(root):
    """Parser tollerante per il file ARPAV aggregato pubblicato negli Open Data."""
    station_tags = {"STAZIONE", "STATION", "STAZIONE_IDRO"}
    station_nodes = [node for node in root.iter() if _xml_tag(node) in station_tags]
    if not station_nodes:
        return [], 0

    results = []
    valid_station_count = 0
    for station in station_nodes:
        def field(*names):
            return _xml_first_text(station, names)

        station_type = field("TIPOSTAZ", "TIPO", "TYPE").upper()
        if station_type and station_type not in ("IDRO", "IDROM", "IDROMETRICA", "IDROMETRICO"):
            continue

        name = field("NOME", "DENOMINAZIONE", "NOME_STAZIONE", "STAZIONE")
        station_id = field("ID", "IDSTAZ", "CODICE", "CODICE_STAZIONE", "CODICESTAZIONE") or name
        if not name or not station_id:
            continue

        station_info = {
            "id": station_id,
            "nome": name,
            "bacino": field("BACINO", "CORPO_IDRICO", "CORSO_ACQUA", "FIUME"),
            "fiume": field("CORPO_IDRICO", "CORSO_ACQUA", "FIUME", "BACINO"),
            "s1": to_float(field("SOGLIA1")),
            "s2": to_float(field("SOGLIA2")),
            "s3": to_float(field("SOGLIA3")),
            "s0": to_float(field("SOGLIA0")),
        }
        valid_station_count += 1

        sensor_tags = {"SENSORE", "LIVIDRO", "LIVELLO_IDROMETRICO", "IDROMETRIA"}
        sensors = [node for node in station.iter() if node is not station and _xml_tag(node) in sensor_tags]
        # Se il nodo SENSORE contiene un sotto-nodo LIVIDRO, usa il nodo più specifico.
        sensors = [node for node in sensors if not (
            _xml_tag(node) == "SENSORE" and any(
                child is not node and _xml_tag(child) in {"LIVIDRO", "LIVELLO_IDROMETRICO", "IDROMETRIA"}
                for child in node.iter()
            )
        )]
        for sensor in sensors:
            item = _parse_arpav_sensor(sensor, station_info)
            if item is not None:
                results.append(item)

    return results, valid_station_count


def _load_arpav_station_index(prefs):
    """L'indice delle stazioni è quasi statico: lo teniamo in preferenze per 24 ore."""
    now_ts = datetime.now(timezone.utc).timestamp()
    cached = prefs.get("_cache_arpav_stations")
    if isinstance(cached, dict):
        cached_rows = cached.get("stations")
        cached_at = to_float(cached.get("cached_at"))
        if isinstance(cached_rows, list) and cached_at and now_ts - cached_at < 86400:
            return cached_rows

    index_url = urljoin(ARPAV_BASE, "stazioni_idro.xml")
    response = ARPAV_SESSION.get(index_url, timeout=ARPAV_TIMEOUT)
    response.raise_for_status()
    root = ET.fromstring(response.content)

    station_list = []
    for station in root.iter():
        if _xml_tag(station) != "STAZIONE":
            continue

        def first_text(*tags):
            return _xml_first_text(station, tags)

        station_type = first_text("TIPOSTAZ", "TIPO", "TYPE").upper()
        if station_type and station_type not in ("IDRO", "IDROM", "IDROMETRICA", "IDROMETRICO"):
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
            "s0": to_float(first_text("SOGLIA0")),
        })

    if not station_list:
        raise ValueError(f"Indice ARPAV senza stazioni riconosciute (radice XML: {root.tag})")

    prefs["_cache_arpav_stations"] = {"cached_at": now_ts, "stations": station_list}
    return station_list


def _api_key(key):
    """Normalizza chiavi JSON italiane/tecniche per confronti robusti."""
    import unicodedata
    text = unicodedata.normalize("NFKD", str(key)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _api_scalar(mapping, candidates):
    if not isinstance(mapping, dict):
        return None
    wanted = {_api_key(item) for item in candidates}
    for key, value in mapping.items():
        if _api_key(key) in wanted and isinstance(value, (str, int, float)) and not isinstance(value, bool):
            if clean_text(value):
                return value
    return None


def parse_arpav_lividro_json(payload, measurement="level"):
    """Estrae record idrometrici da un indice JSON specifico per LIVIDRO.

    La risposta proviene da un endpoint già filtrato per sensore LIVIDRO:
    si accettano solo record con identificativo/nome stazione e campo valore
    esplicito, senza indovinare numeri arbitrari.
    """
    id_keys = (
        "codseqst", "idstaz", "station_id", "stationid", "codice_stazione",
        "codicestazione", "codstaz", "id",
    )
    name_keys = (
        "nome_stazione", "station_name", "namestazione", "nome", "name", "stazione",
    )
    value_keys = (
        ("portata", "discharge", "flow", "flow_rate", "valore", "value", "val", "vm",
         "misura", "last_value", "lastvalue", "ultimo_valore", "ultimovalore")
        if measurement == "portata" else
        ("valore", "value", "val", "vm", "lividro", "livello_idrometrico",
         "lividrometrico", "livello", "misura", "last_value", "lastvalue",
         "ultimo_valore", "ultimovalore")
    )
    time_keys = ("dataora", "data_ora", "timestamp", "datetime", "date", "dt", "data", "ora", "istante")
    body_keys = ("corso_acqua", "corsoacqua", "fiume", "bacino", "corpo_idrico", "reservoir", "lago")
    unit_keys = ("unita_misura", "unit", "unita", "um", "unit_name")
    threshold_sets = {
        "s1": ("soglia1", "threshold1", "warningthreshold"),
        "s2": ("soglia2", "threshold2", "prealarmthreshold"),
        "s3": ("soglia3", "threshold3", "alarmthreshold"),
        "s4": ("soglia4", "threshold4", "floodthreshold", "esondazione"),
        "s0": ("soglia0", "threshold0", "recoverythreshold", "segnalazione0"),
    }

    output = []

    def visit(node, inherited=None):
        if isinstance(node, list):
            for child in node:
                visit(child, inherited)
            return
        if not isinstance(node, dict):
            return

        context = dict(inherited or {})
        for field in id_keys + name_keys + body_keys + unit_keys + time_keys:
            value = _api_scalar(node, (field,))
            if value is not None:
                context[field] = value
        for key, candidates in threshold_sets.items():
            value = _api_scalar(node, candidates)
            if value is not None:
                context[key] = value

        raw_value = _api_scalar(node, value_keys)
        if raw_value is not None:
            station_id = _api_scalar(context, id_keys)
            station_name = _api_scalar(context, name_keys)
            value = to_float(raw_value)
            if station_id is not None and station_name and value is not None:
                unit_raw = clean_text(_api_scalar(context, unit_keys) or "").casefold().replace(" ", "")
                if measurement == "portata":
                    unit_raw = unit_raw.replace("³", "3").replace("⁄", "/")
                    if unit_raw in ("l/s", "ls-1", "litri/s", "litri/sec", "liters/s"):
                        value /= 1000.0
                    elif unit_raw not in ("m3/s", "mc/s", "m^3/s", "m3sec", "m3s-1", "m³/s", ""):
                        LOG.warning("ARPAV PORTATA: unità non riconosciuta per %s: %s", station_name, unit_raw)
                        return
                else:
                    if unit_raw in ("cm", "centimetri", "centimeter", "centimeters"):
                        value /= 100.0
                    elif unit_raw not in ("m", "mt", "metro", "metri", "meter", "meters", ""):
                        LOG.warning("ARPAV LIVIDRO: unità non riconosciuta per %s: %s", station_name, unit_raw)
                        return
                timestamp = clean_text(_api_scalar(context, time_keys) or "N.D.")
                body = clean_text(_api_scalar(context, body_keys) or "Corpo idrico Veneto")
                thresholds = normalize_thresholds(
                    context.get("s1"), context.get("s2"), context.get("s3"), context.get("s4"), context.get("s0")
                ) or (None, None, None, None, None)
                output.append({
                    "reg": "PROTEZIONE CIVILE REGIONE DEL VENETO",
                    "fonte": "ARPAV Veneto",
                    "key": f"VEN_{station_id}",
                    "nome": clean_text(station_name),
                    "fiume": body,
                    "sensore": "Portata" if measurement == "portata" else "Livello idrometrico",
                    "val": value if measurement != "portata" else None,
                    "portata": value if measurement == "portata" else None,
                    "prev": None,
                    "ora": timestamp,
                    "s1": thresholds[0], "s2": thresholds[1], "s3": thresholds[2], "s4": thresholds[3], "s0": thresholds[4],
                    "unit": "m",
                })

        for child in node.values():
            if isinstance(child, (dict, list)):
                visit(child, context)

    visit(payload)

    # Un record per stazione: se la risposta contiene più nodi per lo stesso ID,
    # conserva l'ultimo incontrato nell'ordine del documento.
    by_station = {}
    for item in output:
        by_station[item["key"]] = item
    return list(by_station.values())


def _json_shape_preview(payload):
    """Riepilogo minimo e non sensibile della struttura restituita dall'API."""
    if isinstance(payload, list):
        first = payload[0] if payload else None
        return f"root=list count={len(payload)} first_keys={list(first)[:30] if isinstance(first, dict) else type(first).__name__}"
    if isinstance(payload, dict):
        return f"root=dict keys={list(payload)[:40]}"
    return f"root={type(payload).__name__}"


def _attach_arpav_flow_rates(results):
    """Associa le portate ARPAV agli idrometri usando lo stesso codice stazione."""
    if not results:
        return results
    try:
        response = ARPAV_SESSION.get(ARPAV_PORTATA_INDEX_URL, timeout=ARPAV_TIMEOUT)
        response.raise_for_status()
        flow_rows = parse_arpav_lividro_json(response.json(), measurement="portata")
    except (requests.RequestException, ValueError) as exc:
        LOG.warning("Indice ARPAV PORTATA non disponibile: %s", exc)
        return results

    by_station = {
        row["key"]: row.get("portata")
        for row in flow_rows
        if row.get("key") and to_float(row.get("portata")) is not None
    }
    for item in results:
        flow = by_station.get(item.get("key"))
        if flow is not None:
            item["portata"] = flow
    return results


def get_arpav_all(prefs):
    # Primo tentativo: indice JSON dedicato ai sensori LIVIDRO su dati.ambienteveneto.it.
    # Il portale dichiara aggiornamento ogni 10 minuti e offre un indice separato
    # con l'ultimo valore per ogni stazione/sensore. È un host diverso da quelli
    # che hanno restituito ConnectTimeout su GitHub Actions.
    try:
        response = ARPAV_SESSION.get(ARPAV_LIVIDRO_INDEX_URL, timeout=ARPAV_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        results = parse_arpav_lividro_json(payload)
        if results:
            results = _attach_arpav_flow_rates(results)
            with_thresholds = sum(
                1 for item in results
                if any(item.get(key) is not None for key in ("s1", "s2", "s3", "s4", "s0"))
            )
            return results, (
                f"ARPAV: {len(results)} sensori da indice JSON LIVIDRO "
                f"(dati.ambienteveneto.it; {with_thresholds} con soglie)"
            )
        # Se il server risponde ma cambia schema, non tentiamo decine di file:
        # il log espone solo tipo e nomi dei campi per correggere il parser.
        LOG.warning("ARPAV indice LIVIDRO raggiunto ma schema non riconosciuto: %s", _json_shape_preview(payload))
        return [], "ARPAV: endpoint LIVIDRO raggiunto ma schema JSON da adattare"
    except (requests.RequestException, ValueError) as exc:
        LOG.warning("ARPAV indice JSON LIVIDRO non raggiungibile: %s; provo XML ufficiale", exc)

    # Secondo tentativo: file aggregato pubblicato nella pagina Open Data ARPAV.
    # Se il formato XML cambia o non è leggibile, si conserva il ripiego a indice
    # + file singoli, con concorrenza ridotta.
    try:
        response = ARPAV_SESSION.get(ARPAV_AGGREGATE_URL, timeout=ARPAV_TIMEOUT)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        results, station_count = parse_arpav_aggregate(root)
        if results:
            results = _attach_arpav_flow_rates(results)
            with_thresholds = sum(
                1 for item in results
                if any(item.get(key) is not None for key in ("s1", "s2", "s3", "s4", "s0"))
            )
            return results, (
                f"ARPAV: {len(results)} sensori da XML aggregato "
                f"({station_count} stazioni riconosciute; {with_thresholds} con soglie)"
            )
        LOG.warning(
            "ARPAV XML aggregato raggiunto ma schema non riconosciuto (radice=%s, stazioni=%s); uso ripiego",
            root.tag, station_count,
        )
    except (requests.RequestException, ET.ParseError) as exc:
        LOG.warning("ARPAV XML aggregato non disponibile/leggibile: %s; uso ripiego", exc)

    try:
        station_list = _load_arpav_station_index(prefs)
    except (requests.RequestException, ET.ParseError, ValueError) as exc:
        LOG.error("Indice idrometrico ARPAV non disponibile: %s", exc)
        return [], f"ARPAV: errore indice ({type(exc).__name__})"

    results = []
    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(fetch_arpav_station, station) for station in station_list]
        for future in as_completed(futures):
            try:
                results.extend(future.result())
            except Exception:
                LOG.exception("Errore imprevisto durante lettura ARPAV")

    results = _attach_arpav_flow_rates(results)
    with_thresholds = sum(
        1 for item in results
        if any(item.get(key) is not None for key in ("s1", "s2", "s3", "s4", "s0"))
    )
    return results, (
        f"ARPAV: {len(results)} sensori da {len(station_list)} file stazione "
        f"({with_thresholds} con soglie; ripiego attivo)"
    )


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
        "quantity", "code",
    )
    return " ".join(str(sensor.get(field) or "") for field in fields)


def _fvg_api_collection(payload, collection_key, endpoint_label):
    if not isinstance(payload, dict):
        raise ValueError(f"Risposta FVG non valida per {endpoint_label}: atteso oggetto JSON")
    result_flag = payload.get("result")
    if result_flag not in (None, "OK"):
        raise ValueError(f"API FVG ha restituito result={result_flag!r} per {endpoint_label}")
    values = payload.get(collection_key)
    if not isinstance(values, list):
        raise ValueError(f"Campo {collection_key!r} assente o non è una lista in {endpoint_label}")
    return values


def _get_fvg_metadata(prefs):
    """Scarica stazioni e definizioni sensori al massimo una volta ogni 24 ore."""
    now_ts = datetime.now(timezone.utc).timestamp()
    cached = prefs.get("_cache_fvg_metadata")
    cache_valid = (
        isinstance(cached, dict)
        and isinstance(cached.get("stations"), list)
        and isinstance(cached.get("sensors"), list)
        and to_float(cached.get("cached_at")) is not None
    )
    if cache_valid and now_ts - float(cached["cached_at"]) < 86400:
        return cached["stations"], cached["sensors"], "cache 24h"

    old_cache = cached if cache_valid else None
    try:
        stations_response = SESSION.get(f"{FVG_BASE}/stations", timeout=(8, 25))
        stations_response.raise_for_status()
        stations_payload = stations_response.json()
        stations = _fvg_api_collection(stations_payload, "stations", "/stations")

        sensors_response = SESSION.get(f"{FVG_BASE}/sensors", timeout=(8, 25))
        sensors_response.raise_for_status()
        sensors_payload = sensors_response.json()
        sensors = _fvg_api_collection(sensors_payload, "sensors", "/sensors")

        if not stations or not sensors:
            raise ValueError("API FVG ha restituito un elenco stazioni o sensori vuoto")

        prefs["_cache_fvg_metadata"] = {
            "cached_at": now_ts,
            "stations": stations,
            "sensors": sensors,
        }
        return stations, sensors, "aggiornati"
    except (requests.RequestException, ValueError) as exc:
        # Se i metadati remoti sono temporaneamente irraggiungibili, usa la
        # copia già salvata (fino a 7 giorni) e non moltiplica le richieste.
        if old_cache and now_ts - float(old_cache["cached_at"]) < 7 * 86400:
            LOG.warning("Aggiornamento metadati FVG non riuscito; uso cache precedente: %s", exc)
            return old_cache["stations"], old_cache["sensors"], "cache precedente"
        raise


def _fvg_timestamp_local(value):
    raw = clean_text(value)
    if not raw:
        return "N.D."
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(TIMEZONE).strftime("%d/%m/%y %H:%M")
    except ValueError:
        return raw


def _fvg_unit_factor(unit_value):
    unit = clean_text(unit_value).casefold().replace(" ", "")
    unit = unit.replace("metri", "m").replace("metro", "m").replace("meters", "m").replace("meter", "m")
    unit = unit.replace("centimetri", "cm").replace("centimetro", "cm").replace("centimeters", "cm").replace("centimeter", "cm")
    unit = unit.replace("millimetri", "mm").replace("millimetro", "mm").replace("millimeters", "mm").replace("millimeter", "mm")
    if unit in {"m", "mt"}:
        return 1.0
    if unit == "cm":
        return 0.01
    if unit == "mm":
        return 0.001
    return None


def _fvg_flow_factor(unit_value):
    """Restituisce il fattore per convertire una portata in m³/s."""
    unit = clean_text(unit_value).casefold()
    unit = (
        unit.replace(" ", "")
        .replace("³", "3")
        .replace("⁄", "/")
        .replace("−", "-")
        .replace("²", "2")
    )
    if unit in {
        "m3/s", "mc/s", "m^3/s", "m3/sec", "mc/sec",
        "m3s-1", "m^3s-1", "m3s^-1", "m^3s^-1", "mcs-1",
    }:
        return 1.0
    if unit in {
        "l/s", "lt/s", "ls-1", "ls^-1", "l/sec",
        "litri/s", "litri/sec", "liters/s", "liters/sec",
    }:
        return 0.001
    return None


def _is_fvg_flow_sensor(sensor):
    """Riconosce la portata dalla grandezza dichiarata o dalla sua unità fisica."""
    description = sensor_description(sensor).casefold()
    if any(term in description for term in (
        "portata", "discharge", "flow rate", "flow_rate", "deflusso",
    )):
        return True
    # In alcune anagrafiche la grandezza è codificata (es. Q): l'unità m³/s
    # è una discriminante fisica sufficiente e non confonde livelli o piogge.
    return _fvg_flow_factor(sensor.get("unit")) is not None


def get_fvg_all(prefs):
    try:
        stations, sensors, cache_status = _get_fvg_metadata(prefs)
        measures_response = SESSION.get(f"{FVG_BASE}/measures/latest", timeout=(8, 35))
        measures_response.raise_for_status()
        measures_payload = measures_response.json()
        measures = _fvg_api_collection(measures_payload, "measures", "/measures/latest")
    except (requests.RequestException, ValueError) as exc:
        LOG.error("Recupero dati aggregati FVG non riuscito: %s", exc)
        return [], f"FVG: errore API aggregata ({type(exc).__name__})"

    station_by_id = {
        str(item.get("id")): item
        for item in stations
        if isinstance(item, dict) and item.get("id") is not None
    }
    sensor_by_id = {
        str(item.get("id")): item
        for item in sensors
        if isinstance(item, dict) and item.get("id") is not None
    }

    # /measures/latest restituisce una riga per l'ultima misura disponibile;
    # teniamo comunque la più recente in caso di righe duplicate.
    latest_by_pair = {}
    for measure in measures:
        if not isinstance(measure, dict):
            continue
        station_id = measure.get("station_id")
        sensor_id = measure.get("sensor_id")
        if station_id is None or sensor_id is None:
            continue
        pair = (str(station_id), str(sensor_id))
        current = latest_by_pair.get(pair)
        if current is None or str(measure.get("dt") or "") > str(current.get("dt") or ""):
            latest_by_pair[pair] = measure

    # Le portate sono associate alla stazione (non al livello) e non entrano
    # in alcuna soglia: vengono usate esclusivamente come dato informativo.
    flow_by_station = {}
    for (station_id, sensor_id), measure in latest_by_pair.items():
        sensor = sensor_by_id.get(sensor_id)
        if sensor is None:
            continue
        if not _is_fvg_flow_sensor(sensor):
            continue
        factor = _fvg_flow_factor(sensor.get("unit"))
        value = to_float(measure.get("value"))
        if factor is None or value is None:
            continue
        current = flow_by_station.get(str(station_id))
        timestamp = str(measure.get("dt") or "")
        if current is None or timestamp > current[0]:
            flow_by_station[str(station_id)] = (timestamp, value * factor)

    output = []
    skipped_unknown_unit = 0
    skipped_unmatched = 0
    for (station_id, sensor_id), measure in latest_by_pair.items():
        station = station_by_id.get(station_id)
        sensor = sensor_by_id.get(sensor_id)
        if station is None or sensor is None:
            skipped_unmatched += 1
            continue

        description = sensor_description(sensor)
        if not is_water_level_sensor(description):
            continue

        value = to_float(measure.get("value"))
        if value is None:
            continue
        factor = _fvg_unit_factor(sensor.get("unit"))
        if factor is None:
            skipped_unknown_unit += 1
            LOG.warning(
                "FVG: sensore di possibile livello ignorato per unità non riconosciuta "
                "(stazione=%s, sensore=%s, unità=%r)",
                station_id, sensor_id, sensor.get("unit"),
            )
            continue
        value *= factor

        station_name = clean_text(station.get("name") or station.get("code") or f"Stazione {station_id}")
        waterbody = clean_text(
            station.get("water_body") or station.get("waterBody") or station.get("river")
            or station.get("lake") or station.get("basin") or station_name
        )
        sensor_name = clean_text(sensor.get("name") or sensor.get("quantity") or "Livello idrico")
        timestamp = _fvg_timestamp_local(measure.get("dt"))

        output.append({
            "reg": "PROTEZIONE CIVILE REGIONE AUTONOMA FRIULI VENEZIA GIULIA",
            "fonte": "Protezione Civile della Regione Friuli Venezia Giulia",
            "key": f"FVG_{station_id}_{sensor_id}",
            "nome": station_name,
            "fiume": waterbody,
            "sensore": sensor_name,
            "val": value,
            "prev": None,
            "ora": timestamp,
            # La specifica API documenta name/quantity/unit per i sensori,
            # ma non pubblica soglie ufficiali nel modello Sensor.
            "s1": None, "s2": None, "s3": None, "s4": None, "s0": None,
            "unit": "m",
            "portata": flow_by_station.get(str(station_id), (None, None))[1],
        })

    with_thresholds = sum(
        1 for item in output
        if any(item.get(key) is not None for key in ("s1", "s2", "s3", "s4", "s0"))
    )
    return output, (
        f"FVG: {len(output)} sensori di livello da /measures/latest "
        f"(metadati {cache_status}; {with_thresholds} con soglie; "
        f"misure non abbinate {skipped_unmatched}; unità non riconosciute {skipped_unknown_unit})"
    )


# ============================================================
# ESECUZIONE
# ============================================================

def send_saved_status(stato, filters, monitor_none=False):
    """Risponde a /stato usando l'ultima acquisizione salvata, senza nuove richieste ai sensori."""
    if monitor_none:
        send_telegram("⏸️ Monitoraggio disattivato per tutte le stazioni.")
        return
    name_overrides = load_station_name_overrides()
    rows = []
    for record in stato.values():
        if not isinstance(record, dict):
            continue
        label = " ".join((
            str(record.get("nome", "")),
            str(record.get("corpo_idrico", "")),
            str(record.get("sensore", "")),
        ))
        if not match_filtri(label, filters):
            continue
        value = to_float(record.get("val"))
        if value is None:
            continue
        level = int(record.get("soglia", 0) or 0)
        dot, level_name = badge_criticita(level)
        date_text, time_text = split_data_ora(record.get("ora"))
        rows.append(
            f"• {dot} <b>{html_escape(record.get('nome_personalizzato') or name_overrides.get(clean_text(record.get('nome', '')).casefold()) or record.get('nome', 'Stazione'))}</b>: "
            f"<b>{value:.3f} m</b> — {level_name} "
            f"<i>(ultima misura: {html_escape(date_text)} {html_escape(time_text)})</i>"
        )

    if rows:
        send_telegram(
            "<b>📊 Stato monitoraggio</b>\n"
            "<i>Valori dell'ultima acquisizione salvata; non sono una lettura in tempo reale.</i>\n\n"
            + "\n".join(rows[:100])
            + (f"\n\n…altre {len(rows) - 100} stazioni." if len(rows) > 100 else "")
        )
    else:
        send_telegram("Non ci sono ancora misure salvate per i filtri attuali.")


def send_telegram_to(chat_id, message):
    """Invia un messaggio a una chat specifica (fan-out multiutente)."""
    url = f"{TG_BASE}{TOKEN}/sendMessage"
    for start in range(0, len(message), 3800):
        chunk = message[start:start + 3800]
        response = SESSION.post(
            url,
            json={
                "chat_id": str(chat_id),
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram ha rifiutato il messaggio per chat {chat_id}")


def cloudflare_internal_request(method, path, payload=None):
    """Chiama l'API privata del Worker Cloudflare con autenticazione."""
    if not CLOUDFLARE_ENABLED:
        raise RuntimeError("Cloudflare non configurato")
    response = SESSION.request(
        method,
        f"{CLOUDFLARE_WORKER_URL}{path}",
        headers={"Authorization": f"Bearer {CLOUDFLARE_SYNC_SECRET}"},
        json=payload,
        timeout=20,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok", False):
        raise RuntimeError(result.get("error") or f"Risposta non valida da Cloudflare: {path}")
    return result


def dispatch_multiuser_notifications(stations):
    """Carica utenti autorizzati e invia alert usando stati isolati in D1."""
    result = cloudflare_internal_request("GET", "/internal/users")
    users = result.get("users")
    if not isinstance(users, list):
        raise RuntimeError("Cloudflare non ha restituito una lista utenti valida")

    def load_user_state(user_id):
        response = cloudflare_internal_request(
            "GET", f"/internal/user-state?user_id={user_id}"
        )
        state = response.get("state", {})
        if not isinstance(state, dict):
            raise RuntimeError(f"Stato non valido per utente {user_id}")
        return state

    def save_user_state(user_id, state):
        cloudflare_internal_request(
            "POST", "/internal/user-state",
            {"user_id": user_id, "state": state},
        )

    summary = dispatch_user_alerts(
        stations,
        users,
        load_user_state,
        save_user_state,
        send_telegram_to,
        match_filters=match_filtri,
        apply_overrides=apply_threshold_overrides,
        calculate_level=calc_level,
        format_message=format_alert,
        to_number=to_float,
    )
    LOG.info(
        "Fan-out multiutente: %d utenti, %d avvisi, %d errori",
        summary["users"], summary["alerts"], summary["errors"],
    )
    if summary["errors"]:
        LOG.warning("Il ciclo multiutente ha registrato %d errori", summary["errors"])
    return summary


def load_cloudflare_preferences(local_prefs):
    """Legge le preferenze gestite dal webhook; importa il file locale al primo avvio."""
    result = cloudflare_internal_request("GET", "/internal/prefs")
    if not result.get("initialized"):
        cloudflare_internal_request("POST", "/internal/bootstrap", {"prefs": local_prefs})
        result = cloudflare_internal_request("GET", "/internal/prefs")
    remote = result.get("prefs")
    if not isinstance(remote, dict):
        raise RuntimeError("Cloudflare non ha restituito preferenze valide")
    merged = dict(local_prefs)
    merged.update(remote)
    return merged


def push_cloudflare_runtime(prefs):
    """Sincronizza solo i dati tecnici; non sovrascrive filtri/soglie modificati da Telegram."""
    if not CLOUDFLARE_ENABLED:
        return
    user_keys = {"filtri", "monitor_nessuna", "soglie_manuali", "pending_cmd", "pending_staz", "last_update_id"}
    runtime = {key: value for key, value in prefs.items() if key not in user_keys}
    try:
        cloudflare_internal_request("POST", "/internal/runtime", {"runtime": runtime})
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        LOG.warning("Sincronizzazione dati tecnici Cloudflare non riuscita: %s", exc)


def push_cloudflare_state(stato):
    """Pubblica su Cloudflare l'ultimo stato, per rispondere subito a /stato."""
    if not CLOUDFLARE_ENABLED:
        return
    try:
        cloudflare_internal_request("POST", "/internal/state", {"state": stato})
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        LOG.warning("Sincronizzazione dello stato su Cloudflare non riuscita: %s", exc)


def main():
    default_prefs = {
        "filtri": [],
        "monitor_nessuna": False,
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

    # Pulisce una sola volta un eventuale comando incompleto lasciato dalla
    # vecchia versione. Dopo questa migrazione, i passaggi interattivi
    # (/soglia, /aggiungi, /rimuovi) devono restare memorizzati tra un ciclo e l'altro.
    if not prefs.get("_legacy_pending_cleanup_done"):
        if prefs.get("pending_cmd") == "soglia_nome":
            prefs["pending_cmd"] = ""
            prefs["pending_staz"] = ""
        prefs["_legacy_pending_cleanup_done"] = True

    for key, value in default_prefs.items():
        prefs.setdefault(key, value)

    # Con Cloudflare attivo, Telegram invia i comandi direttamente al Worker.
    # getUpdates non deve essere chiamato mentre e configurato un webhook.
    if CLOUDFLARE_ENABLED:
        try:
            prefs = load_cloudflare_preferences(prefs)
            LOG.info("Comandi Telegram gestiti dal webhook Cloudflare")
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            LOG.error("Cloudflare non raggiungibile: uso le ultime preferenze locali; webhook resta attivo: %s", exc)
        ask_status = False
        push_cloudflare_state(stato)
    else:
        LOG.info("Cloudflare non configurato: uso il controllo Telegram tramite getUpdates")
        ask_status = process_telegram_commands(prefs)

    filters = prefs.get("filtri", [])
    monitor_none = prefs.get("monitor_nessuna") is True

    # Le misure idrometriche continuano a essere aggiornate ogni 15 minuti:
    # i cicli intermedi servono soltanto a rispondere ai comandi Telegram.
    sensor_interval_seconds = 15 * 60
    now_epoch = datetime.now(timezone.utc).timestamp()
    last_sensor_check = to_float(prefs.get("last_sensor_check_ts")) or 0.0
    elapsed = now_epoch - last_sensor_check

    if last_sensor_check > 0 and elapsed < sensor_interval_seconds:
        if ask_status:
            send_saved_status(stato, filters, monitor_none)
        remaining = max(0, int(sensor_interval_seconds - elapsed))
        LOG.info(
            "Comandi Telegram controllati; prossimo aggiornamento dei sensori tra circa %d minuti",
            (remaining + 59) // 60,
        )
        save_json(PREF_FILE, prefs)
        push_cloudflare_runtime(prefs)
        return

    # Memorizza l'ora del tentativo per non interrogare gli enti ogni 15 minuti.
    prefs["last_sensor_check_ts"] = now_epoch
    custom_thresholds = prefs.get("soglie_manuali", {})

    veneto, veneto_status = get_arpav_all(prefs)
    fvg, fvg_status = get_fvg_all(prefs)
    # DAO è una fonte supplementare e isolata: un errore DAO non deve
    # interrompere né modificare gli acquisitori ARPAV e Protezione Civile FVG.
    dao, dao_status = get_dao_all(prefs)
    LOG.info("%s | %s | %s", veneto_status, fvg_status, dao_status)
    all_stations = veneto + fvg + dao
    name_overrides = load_station_name_overrides()
    for item in all_stations:
        original_name = clean_text(item.get("nome", ""))
        item["nome_personalizzato"] = name_overrides.get(original_name.casefold(), "")
    LOG.info(
        "Acquisizione complessiva: %d sensori ARPAV + %d sensori FVG = %d",
        len(veneto), len(fvg), len(all_stations),
    )

    if not all_stations:
        send_telegram(
            "⚠️ Non è stato possibile recuperare alcuna misura idrica. "
            "Non aggiorno lo storico delle stazioni per evitare di registrare "
            "dati mancanti come valori reali."
        )
        save_json(PREF_FILE, prefs)
        push_cloudflare_runtime(prefs)
        return

    if MULTIUSER_ENABLED:
        # In modalità multiutente le notifiche sono calcolate separatamente
        # per ogni profilo; in caso di errore non si ripiega sull'invio singolo.
        try:
            dispatch_multiuser_notifications(all_stations)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            LOG.exception("Fan-out multiutente non riuscito: %s", exc)

    first_run = not bool(stato)
    status_rows = []
    archived = 0
    monitored = 0

    for item in all_stations:
        full_label = f"{item.get('nome', '')} {item.get('fiume', '')} {item.get('sensore', '')}"
        selected = (not monitor_none) and match_filtri(full_label, filters)

        value = to_float(item.get("val"))
        if value is None:
            continue

        # L'archivio comune conserva le soglie pubblicate dalla fonte.
        # Le soglie personali vengono applicate soltanto alle stazioni selezionate.
        if selected:
            thresholds = apply_threshold_overrides(item, custom_thresholds)
        else:
            official = normalize_thresholds(
                item.get("s1"), item.get("s2"), item.get("s3"), item.get("s4"), item.get("s0")
            )
            thresholds = (
                dict(zip(("s1", "s2", "s3", "s4", "s0"), official))
                if official is not None
                else {"s1": None, "s2": None, "s3": None, "s4": None, "s0": None}
            )

        has_threshold = any(
            thresholds[name] is not None for name in ("s1", "s2", "s3", "s4", "s0")
        )
        key = item["key"]
        old_record = stato.get(key, {})
        old_level = int(
            old_record.get("livello_monitorato", old_record.get("soglia", 0)) or 0
        )
        new_level = calc_level(
            value,
            thresholds["s1"],
            thresholds["s2"],
            thresholds["s3"],
            thresholds["s4"],
        ) if has_threshold else 0
        # S0 è una soglia di rientro: il livello resta S1 finché il valore
        # non scende fino a S0. La notifica avviene solo nel passaggio 1 -> 0.
        if old_level >= 1 and new_level == 0 and thresholds.get("s0") is not None and value > thresholds["s0"]:
            new_level = 1

        previous = to_float(item.get("prev"))
        if previous is None:
            previous = to_float(old_record.get("val"))
        if previous is None:
            tendency = "N.D."
        else:
            difference = value - previous
            tendency = f"{'+' if difference >= 0 else '-'} {abs(difference) * 10:.2f} m"

        # Gli avvisi riguardano esclusivamente i filtri personali.
        # Per una stazione appena aggiunta al monitoraggio si inizializza
        # il livello senza inviare un falso avviso di attraversamento.
        was_monitored = bool(old_record.get("monitorata", key in stato))
        if selected and was_monitored and new_level != old_level and has_threshold and not MULTIUSER_ENABLED:
            send_telegram(
                format_alert(item, thresholds, old_level, new_level, tendency)
            )

        if selected and ask_status:
            level_dot, level_name = badge_criticita(new_level)
            display_name = item.get("nome_personalizzato") or item.get("nome", "Stazione")
            status_rows.append(
                f"• {level_dot} <b>{html_escape(display_name)}</b>: "
                f"<b>{value:.3f} m</b> — {level_name}"
            )

        stato[key] = {
            "nome": item.get("nome", ""),
            "corpo_idrico": item.get("fiume", ""),
            "sensore": item.get("sensore", ""),
            # "soglia" resta compatibile con il formato storico del bot.
            "soglia": new_level if selected else int(old_record.get("soglia", 0) or 0),
            "livello_monitorato": new_level if selected else old_record.get(
                "livello_monitorato", old_record.get("soglia", 0)
            ),
            "monitorata": selected,
            "val": value,
            "ora": item.get("ora", ""),
            "s1": thresholds["s1"],
            "s2": thresholds["s2"],
            "s3": thresholds["s3"],
            "s4": thresholds["s4"],
            "s0": thresholds["s0"],
        }
        archived += 1
        if selected:
            monitored += 1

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
    push_cloudflare_runtime(prefs)
    push_cloudflare_state(stato)
    LOG.info("Archivio aggiornato: %d sensori; monitoraggio personale: %d sensori", archived, monitored)

    if first_run:
        send_telegram(
            "🤖 <b>Diagnostica monitoraggio idrico</b>\n"
            f"• {html_escape(veneto_status)}\n"
            f"• {html_escape(fvg_status)}\n"
            f"• {html_escape(dao_status)}\n"
            f"• Sensori archiviati: <b>{archived}</b>\n"
            "• Tipi di corpo idrico: fiumi, torrenti, laghi, invasi, "
            "lagune e maree, se pubblicati dalle fonti.\n"
            "• Fonti: ARPAV Veneto e Protezione Civile FVG (CC BY 4.0); "
            "dati rielaborati automaticamente, servizio indipendente non ufficiale."
        )


if __name__ == "__main__":
    main()
