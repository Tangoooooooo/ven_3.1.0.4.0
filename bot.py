const USER_PREF_KEYS = new Set([
  "filtri", "soglie_manuali", "pending_cmd", "pending_staz", "last_update_id"
]);

const DEFAULT_PREFS = {
  filtri: [],
  soglie_manuali: {},
  pending_cmd: "",
  pending_staz: "",
  last_update_id: 0,
};

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function htmlEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[ch]);
}

function cleanText(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim();
}

// La vista Veneto include anche le stazioni del Friuli che appartengono
// ai bacini transfrontalieri richiesti dall'utente (in particolare PN,
// Meduna e Tagliamento). Restano disponibili anche nella vista FVG.
function isVenetoCrossBorderStation(record) {
  const name = cleanText(record?.nome || "");
  const body = cleanText(record?.corpo_idrico || "");
  const combined = `${name} ${body}`;
  return /\(\s*PN\s*\)/i.test(combined)
    || /\bPordenone\b/i.test(combined)
    || /\bMeduna\b/i.test(combined)
    || /\bTagliamento\b/i.test(combined);
}

function belongsToRegionScope(stateKey, record, region) {
  if (!region) return true;
  if (stateKey.startsWith(`${region}_`)) return true;
  // Non filtrare via le stazioni FVG in provincia di Pordenone o sui
  // bacini Meduna/Tagliamento: devono comparire anche nella vista Veneto.
  return region === "VEN" && stateKey.startsWith("FVG_") && isVenetoCrossBorderStation(record);
}

function asObject(value) {
  return value && typeof value === "object" && !Array.isArray(value) ? value : {};
}

async function readRaw(env, key) {
  const row = await env.DB.prepare("SELECT value FROM bot_data WHERE key = ?1 LIMIT 1").bind(key).first();
  return row ? row.value : null;
}

async function writeRawIfChanged(env, key, value) {
  const current = await readRaw(env, key);
  if (current === value) return false;
  await env.DB.prepare(
    "INSERT INTO bot_data (key, value, updated_at) VALUES (?1, ?2, datetime('now')) " +
    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')"
  ).bind(key, value).run();
  return true;
}

async function readJson(env, key, fallback) {
  const raw = await readRaw(env, key);
  if (raw === null) return fallback;
  try { return JSON.parse(raw); } catch { return fallback; }
}

async function writeJsonIfChanged(env, key, value) {
  return writeRawIfChanged(env, key, JSON.stringify(value));
}

async function getUserPrefs(env) {
  const value = await readJson(env, "user_prefs", DEFAULT_PREFS);
  return { ...DEFAULT_PREFS, ...asObject(value) };
}

async function saveUserPrefs(env, prefs) {
  const safe = {
    filtri: Array.isArray(prefs.filtri) ? prefs.filtri : [],
    soglie_manuali: asObject(prefs.soglie_manuali),
    pending_cmd: String(prefs.pending_cmd || ""),
    pending_staz: String(prefs.pending_staz || ""),
    last_update_id: Number(prefs.last_update_id || 0),
  };
  await writeJsonIfChanged(env, "user_prefs", safe);
}

async function sendTelegram(env, text, replyMarkup = null) {
  const url = `https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/sendMessage`;
  const chunks = [];
  const source = String(text || " ");
  for (let i = 0; i < source.length; i += 3700) chunks.push(source.slice(i, i + 3700));
  for (let index = 0; index < chunks.length; index++) {
    const body = {
      chat_id: env.TELEGRAM_CHAT_ID,
      text: chunks[index],
      parse_mode: "HTML",
      disable_web_page_preview: true,
    };
    // La tastiera viene associata soltanto al primo messaggio.
    if (index === 0 && replyMarkup) body.reply_markup = replyMarkup;
    const response = await fetch(url, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok || !payload.ok) {
      throw new Error(`Invio Telegram non riuscito: ${payload.description || response.status}`);
    }
  }
}

async function answerTelegramCallback(env, callbackId, text = "") {
  if (!callbackId) return;
  const response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/answerCallbackQuery`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ callback_query_id: callbackId, text: text || undefined, show_alert: false }),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.ok) {
    console.warn("Risposta al pulsante Telegram non riuscita:", result.description || response.status);
  }
}

function thresholdStationCatalog(state, region) {
  const grouped = new Map();
  for (const [stateKey, raw] of Object.entries(asObject(state))) {
    if (!raw || typeof raw !== "object") continue;
    if (!belongsToRegionScope(stateKey, raw, region)) continue;
    const name = cleanText(raw.nome || "");
    const body = cleanText(raw.corpo_idrico || "");
    if (!name) continue;
    // La chiave salvata coincide con il testo cercato dal motore soglie Python:
    // "nome corpo_idrico". Stazioni con più sensori condividono la soglia di stazione.
    const overrideKey = cleanText(`${name} ${body}`);
    const groupKey = `${name.toLocaleLowerCase("it")}|${body.toLocaleLowerCase("it")}`;
    if (!grouped.has(groupKey)) {
      const label = body && body.toLocaleLowerCase("it") !== name.toLocaleLowerCase("it")
        ? `${name} — ${body}` : name;
      grouped.set(groupKey, { stateKey, overrideKey, label });
    }
  }
  return [...grouped.values()].sort((a, b) => a.label.localeCompare(b.label, "it"));
}

async function buildThresholdRegionMenu(env) {
  const state = await readJson(env, "state", {});
  const venetoCount = thresholdStationCatalog(state, "VEN").length;
  const fvgCount = thresholdStationCatalog(state, "FVG").length;
  if (!venetoCount && !fvgCount) {
    return { text: "Non trovo ancora stazioni salvate. Attendi il prossimo aggiornamento dei sensori e riprova con /soglia.", reply_markup: null };
  }
  return {
    text: "<b>📏 Seleziona la regione della stazione da personalizzare</b>\nScegli una voce qui sotto:",
    reply_markup: { inline_keyboard: [
      [{ text: "PROTEZIONE CIVILE\nREGIONE DEL VENETO", callback_data: "threg:VEN:0" }],
      [{ text: "PROTEZIONE CIVILE\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA", callback_data: "threg:FVG:0" }],
      [{ text: "✖️ Annulla", callback_data: "thcancel" }],
    ] },
  };
}

async function buildThresholdStationPage(env, region, page) {
  const state = await readJson(env, "state", {});
  const stations = thresholdStationCatalog(state, region);
  const perPage = 8;
  const pageCount = Math.max(1, Math.ceil(stations.length / perPage));
  const safePage = Math.min(Math.max(0, page), pageCount - 1);
  const start = safePage * perPage;
  const current = stations.slice(start, start + perPage);
  const regionName = region === "VEN"
    ? "PROTEZIONE CIVILE\nREGIONE DEL VENETO"
    : "PROTEZIONE CIVILE\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA";
  if (!stations.length) {
    return { text: `Non risultano stazioni ${regionName} nell'ultimo archivio sincronizzato.`, reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "thback" }]] } };
  }
  const rows = current.map((station) => [{
    text: station.label.length > 58 ? `${station.label.slice(0, 55)}…` : station.label,
    callback_data: `thsel:${station.stateKey}`,
  }]);
  const navigation = [];
  if (safePage > 0) navigation.push({ text: "◀️ Indietro", callback_data: `threg:${region}:${safePage - 1}` });
  if (safePage < pageCount - 1) navigation.push({ text: "Avanti ▶️", callback_data: `threg:${region}:${safePage + 1}` });
  if (navigation.length) rows.push(navigation);
  rows.push([{ text: "⬅️ Regioni", callback_data: "thback" }, { text: "✖️ Annulla", callback_data: "thcancel" }]);
  return {
    text: `<b>📍 ${regionName}</b>
Seleziona la stazione (${safePage + 1}/${pageCount}). Le stazioni con più sensori sono mostrate una sola volta.`,
    reply_markup: { inline_keyboard: rows },
  };
}

async function processMenuCallback(env, callbackData, prefs) {
  if (callbackData === "thcancel" || callbackData === "menucancel") {
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    return { text: "Operazione annullata.", reply_markup: null };
  }
  if (callbackData === "thback") return await buildThresholdRegionMenu(env);
  const thresholdPageMatch = /^threg:(VEN|FVG):(\d+)$/.exec(callbackData);
  if (thresholdPageMatch) return await buildThresholdStationPage(env, thresholdPageMatch[1], Number(thresholdPageMatch[2]));
  const thresholdSelectMatch = /^thsel:([A-Za-z0-9_-]{1,48})$/.exec(callbackData);
  if (thresholdSelectMatch) {
    const state = await readJson(env, "state", {});
    const record = asObject(state)[thresholdSelectMatch[1]];
    if (!record || typeof record !== "object") return { text: "La stazione selezionata non è più presente nell'archivio. Riprova con /soglia.", reply_markup: null };
    const station = cleanText(`${record.nome || ""} ${record.corpo_idrico || ""}`);
    if (!station) return { text: "Non riesco a identificare la stazione. Riprova con /soglia.", reply_markup: null };
    prefs.pending_cmd = "soglia_valori";
    prefs.pending_staz = station;
    const custom = asObject(prefs.soglie_manuali);
    const existing = custom[station] && typeof custom[station] === "object" ? custom[station] : {};
    return {
      text: `📏 Hai selezionato <b>${htmlEscape(record.nome || "Stazione")}</b>` +
        `${record.corpo_idrico ? ` — ${htmlEscape(record.corpo_idrico)}` : ""}.\n\n` +
        `Inserisci tre valori in metri nell'ordine <b>guardia arancione rossa</b>, ad esempio <code>1.20 1.80 2.30</code>.\n` +
        `Soglie personalizzate attuali: guardia ${thresholdText(existing.s1)}, arancione ${thresholdText(existing.s2)}, rossa ${thresholdText(existing.s3)}.\n` +
        `Usa <code>-</code> per lasciare invariata una soglia e <code>default</code> per rimuovere la personalizzazione.`,
      reply_markup: null,
    };
  }

  const commandMatch = /^cmd:(status|list|add|remove):(VEN|FVG)$/.exec(callbackData);
  if (commandMatch) {
    const [, command, region] = commandMatch;
    prefs.pending_cmd = "";
    prefs.pending_staz = "";
    if (command === "status") {
      return { text: await buildStatusMessage(env, prefs.filtri || [], prefs.soglie_manuali || {}, region), reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "menuback:status" }]] } };
    }
    if (command === "list") {
      return { text: await buildRegionListMessage(env, region, prefs.filtri || [], prefs.soglie_manuali || {}), reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "menuback:list" }]] } };
    }
    if (command === "add") return await buildAddStationPage(env, region, 0, prefs.filtri || []);
    if (command === "remove") return await buildRemoveFilterPage(env, region, 0, prefs.filtri || []);
  }

  const backMatch = /^menuback:(status|list|add|remove)$/.exec(callbackData);
  if (backMatch) return await buildCommandRegionMenu(env, backMatch[1]);

  const addPageMatch = /^addreg:(VEN|FVG):(\d+)$/.exec(callbackData);
  if (addPageMatch) return await buildAddStationPage(env, addPageMatch[1], Number(addPageMatch[2]), prefs.filtri || []);
  const addSelectMatch = /^addsel:([A-Za-z0-9_-]{1,48})$/.exec(callbackData);
  if (addSelectMatch) {
    const state = await readJson(env, "state", {});
    const record = asObject(state)[addSelectMatch[1]];
    if (!record || typeof record !== "object") return { text: "La stazione non è più presente nell'archivio. Riprova con /aggiungi.", reply_markup: null };
    const station = cleanText(`${record.nome || ""} ${record.corpo_idrico || ""}`);
    if (!station) return { text: "Non riesco a identificare la stazione selezionata.", reply_markup: null };
    if ((prefs.filtri || []).some((filter) => matchesFilters(record, [filter]))) {
      return { text: `ℹ️ <b>${htmlEscape(station)}</b> è già inclusa nel monitoraggio tramite un filtro attivo.`, reply_markup: null };
    }
    prefs.filtri = Array.isArray(prefs.filtri) ? prefs.filtri : [];
    prefs.filtri.push(station);
    return { text: `✅ Aggiunta al monitoraggio: <b>${htmlEscape(station)}</b>.`, reply_markup: null };
  }

  const removePageMatch = /^rmreg:(VEN|FVG):(\d+)$/.exec(callbackData);
  if (removePageMatch) return await buildRemoveFilterPage(env, removePageMatch[1], Number(removePageMatch[2]), prefs.filtri || []);
  const removeFilterMatch = /^rmfilter:(\d+)$/.exec(callbackData);
  if (removeFilterMatch) {
    const index = Number(removeFilterMatch[1]);
    prefs.filtri = Array.isArray(prefs.filtri) ? prefs.filtri : [];
    if (!Number.isInteger(index) || index < 0 || index >= prefs.filtri.length) return { text: "Il filtro selezionato non è più disponibile. Riprova con /rimuovi.", reply_markup: null };
    const [removed] = prefs.filtri.splice(index, 1);
    return { text: `🗑️ Filtro rimosso: <b>${htmlEscape(removed)}</b>.`, reply_markup: null };
  }
  return { text: "Selezione non riconosciuta. Usa /help e riprova.", reply_markup: null };
}

function parseThresholdInput(text) {
  const parts = cleanText(text).split(" ");
  if (parts.length !== 3) return null;
  const values = [];
  for (const part of parts) {
    if (part.toLowerCase() === "-" || part.toLowerCase() === "default") {
      values.push(part.toLowerCase());
      continue;
    }
    if (!/^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/.test(part)) return null;
    const number = Number(part.replace(",", "."));
    if (!Number.isFinite(number)) return null;
    values.push(number);
  }
  const numeric = values.filter((x) => typeof x === "number");
  for (let i = 0; i < numeric.length - 1; i++) {
    if (numeric[i] >= numeric[i + 1]) return null;
  }
  return values;
}

function setStationOverrides(custom, station, values) {
  const current = custom[station] && typeof custom[station] === "object"
    ? { ...custom[station] }
    : (custom[station] !== undefined ? { s1: custom[station] } : {});
  ["s1", "s2", "s3"].forEach((key, index) => {
    const value = values[index];
    if (value === "default") delete current[key];
    else if (value !== "-") current[key] = value;
  });
  if (Object.keys(current).length) custom[station] = current;
  else delete custom[station];
}

function thresholdText(value) {
  if (value === null || value === undefined || value === "") return "N.D.";
  const number = Number(value);
  return Number.isFinite(number) ? `${number.toFixed(2)} m` : "N.D.";
}

function matchesFilters(record, filters) {
  if (!filters.length) return true;
  const label = cleanText([
    record.nome || "", record.corpo_idrico || "", record.sensore || ""
  ].join(" ")).toLocaleLowerCase("it");
  return filters.some((filter) => label.includes(cleanText(filter).toLocaleLowerCase("it")));
}

function thresholdsForRecord(record, custom) {
  const thresholds = { s1: record.s1 ?? null, s2: record.s2 ?? null, s3: record.s3 ?? null };
  const wanted = cleanText(`${record.nome || ""} ${record.corpo_idrico || ""}`).toLocaleLowerCase("it");
  for (const [key, raw] of Object.entries(asObject(custom))) {
    const candidate = cleanText(key).toLocaleLowerCase("it");
    if (candidate === wanted || (candidate && wanted.includes(candidate))) {
      if (raw && typeof raw === "object") {
        for (const name of ["s1", "s2", "s3"]) {
          if (raw[name] !== undefined && raw[name] !== null) thresholds[name] = Number(raw[name]);
        }
      } else if (raw !== null && raw !== undefined) {
        thresholds.s1 = Number(raw);
      }
      break;
    }
  }
  return thresholds;
}

function parseMeasurementTimestamp(raw) {
  const text = cleanText(raw || "");
  if (!text) return null;

  // ISO 8601 (es. 2026-12-22T10:00:00+01:00)
  const iso = Date.parse(text);
  if (Number.isFinite(iso)) return iso;

  // Formato italiano (es. 21/12/26 22:00 o 21/12/2026 22:00:00)
  const match = /^(\d{1,2})[\/.-](\d{1,2})[\/.-](\d{2,4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$/.exec(text);
  if (!match) return null;
  const day = Number(match[1]);
  const month = Number(match[2]) - 1;
  let year = Number(match[3]);
  if (year < 100) year += year >= 70 ? 1900 : 2000;
  const hour = Number(match[4] || 0);
  const minute = Number(match[5] || 0);
  const second = Number(match[6] || 0);
  // I timestamp senza fuso delle fonti italiane sono interpretati in Europe/Rome,
  // non come UTC (l'ambiente Workers usa UTC).
  const wallClockUtc = Date.UTC(year, month, day, hour, minute, second);
  let offsetMinutes = 60;
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: "Europe/Rome",
      timeZoneName: "shortOffset",
    }).formatToParts(new Date(wallClockUtc));
    const zone = parts.find((part) => part.type === "timeZoneName")?.value || "GMT+1";
    const offsetMatch = /^GMT([+-])(\d{1,2})(?::(\d{2}))?$/.exec(zone);
    if (offsetMatch) {
      const sign = offsetMatch[1] === "-" ? -1 : 1;
      offsetMinutes = sign * (Number(offsetMatch[2]) * 60 + Number(offsetMatch[3] || 0));
    }
  } catch (_) {
    // Fallback prudenziale per l'Italia nel periodo invernale.
  }
  const parsed = wallClockUtc - offsetMinutes * 60 * 1000;
  return Number.isFinite(parsed) ? parsed : null;
}

function formatMeasurementTimestamp(timestampMs, rawValue) {
  if (timestampMs === null || timestampMs === undefined || !Number.isFinite(timestampMs)) {
    return rawValue ? cleanText(rawValue) : "orario non disponibile";
  }
  const parts = new Intl.DateTimeFormat("it-IT", {
    timeZone: "Europe/Rome",
    day: "2-digit",
    month: "2-digit",
    year: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(timestampMs));
  const part = (type) => parts.find((item) => item.type === type)?.value || "00";
  return `${part("day")}/${part("month")}/${part("year")} ore ${part("hour")}:${part("minute")}:${part("second")}`;
}

async function buildStatusMessage(env, filters, custom, region = null) {
  const state = await readJson(env, "state", {});
  const latestByStation = new Map();

  for (const [stateKey, record] of Object.entries(asObject(state))) {
    if (!belongsToRegionScope(stateKey, record, region)) continue;
    if (!record || typeof record !== "object" || !matchesFilters(record, filters)) continue;
    const value = Number(record.val);
    if (!Number.isFinite(value)) continue;

    const name = cleanText(record.nome || "Stazione");
    const body = cleanText(record.corpo_idrico || "");
    const stationKey = `${name.toLocaleLowerCase("it")} | ${body.toLocaleLowerCase("it")}`;
    const timestampMs = parseMeasurementTimestamp(record.ora);
    const candidate = { stateKey, record, value, timestampMs };
    const previous = latestByStation.get(stationKey);

    // Conserva una sola riga per stazione/corso idrico, scegliendo il timestamp più recente.
    if (!previous ||
        (timestampMs !== null && (previous.timestampMs === null || timestampMs > previous.timestampMs)) ||
        (timestampMs === null && previous.timestampMs === null && stateKey > previous.stateKey)) {
      latestByStation.set(stationKey, candidate);
    }
  }

  const sorted = [...latestByStation.values()].sort((a, b) =>
    clean_text_for_sort(a.record.nome).localeCompare(clean_text_for_sort(b.record.nome), "it")
  );
  const rows = sorted.map(({ record, value, timestampMs }) => {
    const timestamp = formatMeasurementTimestamp(timestampMs, record.ora);
    // Il pallino verde è solo un marcatore grafico uniforme dell'elenco:
    // non certifica un livello idrometrico sicuro né sostituisce le soglie/allerta.
    return `• 🟢 <b>${htmlEscape(record.nome || "Stazione")}</b>: — ultimo valore <b>${value.toFixed(2)} m</b> <i>rilevato ${htmlEscape(timestamp)}</i>`;
  });

  const title = region
    ? `<b>📊 Stato monitoraggio — ${htmlEscape(regionFullName(region))}</b>`
    : "<b>📊 Stato monitoraggio</b>";
  if (!rows.length) return `${title}\n\nNon ci sono misure salvate per questa regione e i filtri attuali.`;

  return title + "\n" +
    "<i>Valori dell'ultima acquisizione salvata; non sono una lettura in tempo reale. 🟢 è solo un marcatore grafico e non indica un livello di sicurezza.</i>\n\n" +
    rows.slice(0, 100).join("\n\n") +
    (rows.length > 100 ? `\n\n…altre ${rows.length - 100} stazioni.` : "");
}

function clean_text_for_sort(value) {
  return cleanText(value || "");
}

function regionFullName(region) {
  return region === "VEN"
    ? "PROTEZIONE CIVILE\nREGIONE DEL VENETO"
    : "PROTEZIONE CIVILE\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA";
}

async function buildCommandRegionMenu(env, command) {
  const state = await readJson(env, "state", {});
  const venetoCount = thresholdStationCatalog(state, "VEN").length;
  const fvgCount = thresholdStationCatalog(state, "FVG").length;
  if (!venetoCount && !fvgCount) {
    return { text: "Non trovo ancora stazioni nell'archivio sincronizzato. Attendi il prossimo aggiornamento dei sensori e riprova.", reply_markup: null };
  }
  const titles = {
    status: "📊 Seleziona la regione per il riepilogo dello stato",
    list: "📋 Seleziona la regione per consultare filtri e soglie",
    add: "➕ Seleziona la regione per aggiungere una stazione al monitoraggio",
    remove: "➖ Seleziona la regione per rimuovere un filtro",
  };
  return {
    text: `<b>${titles[command] || "Seleziona la regione"}</b>`,
    reply_markup: { inline_keyboard: [
      [{ text: `PROTEZIONE CIVILE\nREGIONE DEL VENETO`, callback_data: `cmd:${command}:VEN` }],
      [{ text: `PROTEZIONE CIVILE\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA`, callback_data: `cmd:${command}:FVG` }],
      [{ text: "✖️ Annulla", callback_data: "menucancel" }],
    ] },
  };
}

async function buildAddStationPage(env, region, page, filters) {
  const state = await readJson(env, "state", {});
  const stations = thresholdStationCatalog(state, region);
  const perPage = 8;
  const pageCount = Math.max(1, Math.ceil(stations.length / perPage));
  const safePage = Math.min(Math.max(0, page), pageCount - 1);
  const current = stations.slice(safePage * perPage, safePage * perPage + perPage);
  if (!stations.length) {
    return { text: `Non risultano stazioni per ${regionFullName(region)}.`, reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "menuback:add" }]] } };
  }
  const rows = current.map((station) => {
    const related = Object.entries(asObject(state))
      .filter(([key, record]) => belongsToRegionScope(key, record, region) &&
        cleanText(record?.nome || "").toLocaleLowerCase("it") === cleanText(station.label.split(" — ")[0]).toLocaleLowerCase("it"));
    const already = related.some(([, record]) => matchesFilters(record, filters));
    const label = `${already ? "✅ " : ""}${station.label}`;
    return [{ text: label.length > 58 ? `${label.slice(0, 55)}…` : label, callback_data: `addsel:${station.stateKey}` }];
  });
  const nav = [];
  if (safePage > 0) nav.push({ text: "◀️ Indietro", callback_data: `addreg:${region}:${safePage - 1}` });
  if (safePage < pageCount - 1) nav.push({ text: "Avanti ▶️", callback_data: `addreg:${region}:${safePage + 1}` });
  if (nav.length) rows.push(nav);
  rows.push([{ text: "⬅️ Regioni", callback_data: "menuback:add" }, { text: "✖️ Annulla", callback_data: "menucancel" }]);
  return { text: `<b>➕ ${regionFullName(region)}</b>\nScegli la stazione da aggiungere (${safePage + 1}/${pageCount}). ✅ indica una stazione già inclusa nei filtri.`, reply_markup: { inline_keyboard: rows } };
}

async function buildRemoveFilterPage(env, region, page, filters) {
  const state = await readJson(env, "state", {});
  const regionRecords = Object.entries(asObject(state))
    .filter(([key, record]) => belongsToRegionScope(key, record, region) && record && typeof record === "object")
    .map(([, record]) => record);
  const entries = filters.map((value, index) => ({ value: String(value), index }))
    .filter(({ value }) => regionRecords.some((record) => matchesFilters(record, [value])));
  const perPage = 8;
  const pageCount = Math.max(1, Math.ceil(entries.length / perPage));
  const safePage = Math.min(Math.max(0, page), pageCount - 1);
  const current = entries.slice(safePage * perPage, safePage * perPage + perPage);
  if (!entries.length) {
    return { text: `Non risultano filtri attivi associati a stazioni di ${regionFullName(region)}.`, reply_markup: { inline_keyboard: [[{ text: "⬅️ Regioni", callback_data: "menuback:remove" }]] } };
  }
  const rows = current.map(({ value, index }) => [{
    text: value.length > 58 ? `${value.slice(0, 55)}…` : value,
    callback_data: `rmfilter:${index}`,
  }]);
  const nav = [];
  if (safePage > 0) nav.push({ text: "◀️ Indietro", callback_data: `rmreg:${region}:${safePage - 1}` });
  if (safePage < pageCount - 1) nav.push({ text: "Avanti ▶️", callback_data: `rmreg:${region}:${safePage + 1}` });
  if (nav.length) rows.push(nav);
  rows.push([{ text: "⬅️ Regioni", callback_data: "menuback:remove" }, { text: "✖️ Annulla", callback_data: "menucancel" }]);
  return { text: `<b>➖ Filtri attivi — ${regionFullName(region)}</b>\nSeleziona il filtro da rimuovere (${safePage + 1}/${pageCount}). La rimozione elimina il filtro anche se viene usato per più stazioni.`, reply_markup: { inline_keyboard: rows } };
}

async function buildRegionListMessage(env, region, filters, custom) {
  const state = await readJson(env, "state", {});
  const stations = thresholdStationCatalog(state, region);
  const regionRecords = Object.entries(asObject(state))
    .filter(([key, record]) => belongsToRegionScope(key, record, region) && record && typeof record === "object")
    .map(([, record]) => record);
  const matchingFilters = filters.filter((filter) => regionRecords.some((record) => matchesFilters(record, [filter])));
  const monitoredCount = filters.length
    ? stations.filter((station) => regionRecords.some((record) =>
        cleanText(record.nome || "").toLocaleLowerCase("it") === cleanText(station.label.split(" — ")[0]).toLocaleLowerCase("it") &&
        matchesFilters(record, filters))).length
    : stations.length;
  const lines = [
    `<b>📋 Elenco — ${htmlEscape(regionFullName(region))}</b>`,
    `Stazioni disponibili: <b>${stations.length}</b>`,
    `Stazioni raggiunte dai filtri attuali: <b>${monitoredCount}</b>`,
  ];
  if (!filters.length) lines.push("<b>Filtri:</b> nessuno (tutte le stazioni della regione sono incluse).");
  else if (matchingFilters.length) lines.push("<b>Filtri attivi in questa regione:</b>\n" + matchingFilters.map((x) => `• ${htmlEscape(x)}`).join("\n"));
  else lines.push("<b>Filtri:</b> nessun filtro attivo corrisponde alle stazioni di questa regione.");

  const catalogKeys = stations.map((station) => cleanText(station.overrideKey).toLocaleLowerCase("it"));
  const customEntries = Object.entries(custom).filter(([key]) => {
    const candidate = cleanText(key).toLocaleLowerCase("it");
    return catalogKeys.some((stationKey) => stationKey === candidate || stationKey.includes(candidate) || candidate.includes(stationKey));
  });
  if (customEntries.length) {
    lines.push("<b>Soglie personalizzate in questa regione:</b>\n" + customEntries.map(([key, raw]) => {
      if (raw && typeof raw === "object") {
        return `• ${htmlEscape(key)}: guardia ${thresholdText(raw.s1)}, arancione ${thresholdText(raw.s2)}, rossa ${thresholdText(raw.s3)}`;
      }
      return `• ${htmlEscape(key)}: guardia ${thresholdText(raw)}`;
    }).join("\n"));
  } else {
    lines.push("<b>Soglie personalizzate:</b> nessuna per questa regione.");
  }
  return lines.join("\n\n");
}


async function processText(env, text, prefs) {
  const replies = [];
  const filters = Array.isArray(prefs.filtri) ? prefs.filtri : (prefs.filtri = []);
  const custom = asObject(prefs.soglie_manuali);
  prefs.soglie_manuali = custom;
  let pending = prefs.pending_cmd || "";
  let pendingStation = prefs.pending_staz || "";

  if (text === "/annulla") {
    pending = "";
    pendingStation = "";
    prefs.pending_cmd = pending;
    prefs.pending_staz = pendingStation;
    return ["Operazione annullata."];
  }

  if (!text.startsWith("/") && pending) {
    if (pending === "aggiungi") {
      if (!filters.some((x) => String(x).toLocaleLowerCase("it") === text.toLocaleLowerCase("it"))) {
        filters.push(text);
        replies.push(`✅ Aggiunto <b>${htmlEscape(text)}</b> al monitoraggio.`);
      } else replies.push("ℹ️ Il filtro è già presente.");
      pending = "";
    } else if (pending === "rimuovi") {
      const remaining = filters.filter((x) => String(x).toLocaleLowerCase("it") !== text.toLocaleLowerCase("it"));
      if (remaining.length < filters.length) {
        prefs.filtri = remaining;
        replies.push(`🗑️ Rimosso <b>${htmlEscape(text)}</b>.`);
      } else replies.push("⚠️ Filtro non trovato.");
      pending = "";
    } else if (pending === "soglia_nome") {
      pendingStation = text;
      pending = "soglia_valori";
      replies.push(`📏 Per <b>${htmlEscape(text)}</b> scrivi tre soglie, nell'ordine <b>guardia arancione rossa</b> (in metri), esempio <code>1.20 1.80 2.30</code>. Usa <code>-</code> per lasciare invariata una soglia e <code>default</code> per rimuovere la personalizzazione.`);
    } else if (pending === "soglia_valori") {
      const values = parseThresholdInput(text);
      if (!values) {
        replies.push("⚠️ Formato non valido. Scrivi tre valori crescenti, es. <code>1.20 1.80 2.30</code>. Usa /annulla per uscire.");
      } else {
        setStationOverrides(custom, pendingStation, values);
        replies.push(`✅ Soglie aggiornate per <b>${htmlEscape(pendingStation)}</b>.`);
        pending = "";
        pendingStation = "";
      }
    }
    prefs.pending_cmd = pending;
    prefs.pending_staz = pendingStation;
    return replies;
  }

  if (!text.startsWith("/")) return replies;
  const firstSpace = text.search(/\s/);
  const commandToken = firstSpace < 0 ? text : text.slice(0, firstSpace);
  const command = commandToken.toLowerCase().split("@")[0];
  const argument = firstSpace < 0 ? "" : text.slice(firstSpace).trim();
  const clearPending = () => { pending = ""; pendingStation = ""; };

  if (command === "/start" || command === "/help") {
    clearPending();
    replies.push(
      "<b>Comandi disponibili</b>\n" +
      "/aggiungi — aggiunge una stazione dai menu regionali\n" +
      "/rimuovi — rimuove un filtro dai menu regionali\n" +
      "/soglia — personalizza guardia, arancione e rossa\n" +
      "/lista — mostra filtri e soglie per regione\n" +
      "/tutte — azzera tutti i filtri globalmente\n" +
      "/stato — riepilogo delle stazioni per regione\n" +
      "/annulla — annulla un'operazione in corso\n\n" +
      "<i>Fonti:</i> <a href=\"https://www.arpa.veneto.it/dati-ambientali/open-data/dati-arpav-in-formato-xml\">ARPAV Veneto</a> " +
      "e <a href=\"https://monitor.protezionecivile.fvg.it/api/apidocs/index.html\">Protezione Civile FVG</a>; " +
      "dati riutilizzati secondo CC BY 4.0 e rielaborati da un bot indipendente. " +
      "<a href=\"https://creativecommons.org/licenses/by/4.0/\">Licenza CC BY 4.0</a>. " +
      "Il bot non è un servizio ufficiale di allerta."
    );
  } else if (command === "/aggiungi") {
    clearPending();
    if (argument) {
      if (!filters.some((x) => String(x).toLocaleLowerCase("it") === argument.toLocaleLowerCase("it"))) {
        filters.push(argument);
        replies.push(`✅ Aggiunto <b>${htmlEscape(argument)}</b>.`);
      } else replies.push("ℹ️ Filtro già presente.");
    } else replies.push(await buildCommandRegionMenu(env, "add"));
  } else if (command === "/rimuovi") {
    clearPending();
    if (argument) {
      const remaining = filters.filter((x) => String(x).toLocaleLowerCase("it") !== argument.toLocaleLowerCase("it"));
      if (remaining.length < filters.length) {
        prefs.filtri = remaining;
        replies.push(`🗑️ Rimosso <b>${htmlEscape(argument)}</b>.`);
      } else replies.push("⚠️ Filtro non trovato.");
    } else replies.push(await buildCommandRegionMenu(env, "remove"));
  } else if (command === "/soglia") {
    if (argument) {
      const tokens = argument.split(/\s+/);
      if (tokens.length >= 4) {
        const station = tokens.slice(0, -3).join(" ");
        const values = parseThresholdInput(tokens.slice(-3).join(" "));
        if (!values) replies.push("⚠️ Usa: <code>/soglia Nome stazione 1.20 1.80 2.30</code>");
        else {
          setStationOverrides(custom, station, values);
          clearPending();
          replies.push(`✅ Soglie aggiornate per <b>${htmlEscape(station)}</b>.`);
        }
      } else {
        pendingStation = argument;
        pending = "soglia_valori";
        replies.push(`📏 Per <b>${htmlEscape(argument)}</b> scrivi <b>guardia arancione rossa</b> in metri, es. <code>1.20 1.80 2.30</code>. Usa '-' per non modificare una soglia e 'default' per rimuovere il valore personalizzato.`);
      }
    } else {
      clearPending();
      replies.push(await buildThresholdRegionMenu(env));
    }
  } else if (command === "/lista") {
    clearPending();
    if (argument) replies.push("Per consultare l'elenco, usa /lista e scegli la regione dal menu.");
    else replies.push(await buildCommandRegionMenu(env, "list"));
  } else if (command === "/tutte") {
    prefs.filtri = [];
    clearPending();
    replies.push("🌍 Filtri azzerati: monitoraggio di tutte le stazioni idriche disponibili in entrambe le regioni.");
  } else if (command === "/stato") {
    clearPending();
    if (argument) replies.push("Per consultare lo stato, usa /stato e scegli la regione dal menu.");
    else replies.push(await buildCommandRegionMenu(env, "status"));
  } else {
    replies.push("Comando non riconosciuto. Usa /help per vedere i comandi disponibili.");
  }

  prefs.filtri = Array.isArray(prefs.filtri) ? prefs.filtri : filters;
  prefs.soglie_manuali = custom;
  prefs.pending_cmd = pending;
  prefs.pending_staz = pendingStation;
  return replies;
}

async function requireSyncAuth(request, env) {
  const header = request.headers.get("authorization") || "";
  return header === `Bearer ${env.SYNC_SECRET}`;
}

const setupPage = `<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Attiva webhook Telegram</title><style>
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:620px;margin:40px auto;padding:0 18px;line-height:1.5;color:#18212f}
main{border:1px solid #d5dbe5;border-radius:14px;padding:24px}input{width:100%;padding:12px;border:1px solid #aeb8c7;border-radius:8px;box-sizing:border-box;font-size:16px;margin:8px 0 16px}button{padding:12px 18px;border:0;border-radius:8px;background:#1f6feb;color:#fff;font-size:16px;cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f8;padding:12px;border-radius:8px}
</style></head><body><main><h1>Attiva il bot Telegram</h1>
<p>Questa operazione collega Telegram a questo Worker. Incolla la chiave di configurazione che hai salvato come segreto <code>SYNC_SECRET</code> su Cloudflare.</p>
<label for="key">Chiave di configurazione</label><input id="key" type="password" autocomplete="off" placeholder="SYNC_SECRET">
<button id="go">Attiva webhook Telegram</button><p id="status"></p><pre id="result" hidden></pre>
<script>
document.getElementById('go').addEventListener('click',async()=>{const key=document.getElementById('key').value;const status=document.getElementById('status');const out=document.getElementById('result');status.textContent='Collegamento in corso…';out.hidden=true;try{const r=await fetch('/admin/register',{method:'POST',headers:{'Authorization':'Bearer '+key}});const j=await r.json();status.textContent=r.ok?'Operazione completata.':'Non è riuscito.';out.textContent=JSON.stringify(j,null,2);out.hidden=false;}catch(e){status.textContent='Errore di rete: '+e.message;}});
</script></main></body></html>`;

async function registerWebhook(request, env) {
  if (!(await requireSyncAuth(request, env))) return jsonResponse({ ok: false, error: "Chiave non valida" }, 401);
  if (!env.TELEGRAM_TOKEN || !env.WEBHOOK_SECRET) return jsonResponse({ ok: false, error: "Mancano TELEGRAM_TOKEN o WEBHOOK_SECRET nei segreti del Worker" }, 500);
  const origin = new URL(request.url).origin;
  const webhookUrl = `${origin}/telegram`;
  const tgResponse = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN}/setWebhook`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      url: webhookUrl,
      secret_token: env.WEBHOOK_SECRET,
      allowed_updates: ["message", "callback_query"],
      drop_pending_updates: false,
    }),
  });
  const result = await tgResponse.json().catch(() => ({}));
  if (!tgResponse.ok || !result.ok) return jsonResponse({ ok: false, telegram: result }, 502);
  return jsonResponse({ ok: true, description: result.description || "Webhook registrato", webhook_url: webhookUrl });
}

async function handleTelegram(request, env) {
  const suppliedSecret = request.headers.get("x-telegram-bot-api-secret-token") || "";
  if (!env.WEBHOOK_SECRET || suppliedSecret !== env.WEBHOOK_SECRET) {
    return jsonResponse({ ok: false, error: "Webhook non autorizzato" }, 403);
  }
  const update = await request.json();
  const message = update.message;
  const callback = update.callback_query;
  const chatId = message?.chat?.id ?? callback?.message?.chat?.id;
  if (chatId === undefined || String(chatId) !== String(env.TELEGRAM_CHAT_ID)) {
    if (callback?.id) await answerTelegramCallback(env, callback.id, "Chat non autorizzata");
    return jsonResponse({ ok: true, ignored: true });
  }

  const prefs = await getUserPrefs(env);
  const updateId = Number(update.update_id || 0);
  if (updateId && updateId <= Number(prefs.last_update_id || 0)) {
    if (callback?.id) await answerTelegramCallback(env, callback.id);
    return jsonResponse({ ok: true, duplicate: true });
  }

  if (callback) {
    const data = cleanText(callback.data || "");
    const reply = await processMenuCallback(env, data, prefs);
    if (updateId) prefs.last_update_id = updateId;
    await saveUserPrefs(env, prefs);
    await answerTelegramCallback(env, callback.id);
    await sendTelegram(env, reply.text, reply.reply_markup);
    return jsonResponse({ ok: true });
  }

  const text = cleanText(message?.text);
  if (!text) return jsonResponse({ ok: true, ignored: true });
  const replies = await processText(env, text, prefs);
  if (updateId) prefs.last_update_id = updateId;
  await saveUserPrefs(env, prefs);
  for (const reply of replies) {
    if (typeof reply === "string") await sendTelegram(env, reply);
    else if (reply && typeof reply === "object") await sendTelegram(env, reply.text, reply.reply_markup || null);
  }
  return jsonResponse({ ok: true });
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      const path = url.pathname;
      if (request.method === "GET" && (path === "/" || path === "/setup")) {
        return new Response(setupPage, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });
      }
      if (request.method === "GET" && path === "/health") return jsonResponse({ ok: true, service: "monitor-idrico-telegram" });
      if (request.method === "POST" && path === "/admin/register") return await registerWebhook(request, env);
      if (request.method === "POST" && path === "/telegram") return await handleTelegram(request, env);

      if (path.startsWith("/internal/")) {
        if (!(await requireSyncAuth(request, env))) return jsonResponse({ ok: false, error: "Non autorizzato" }, 401);
        if (request.method === "GET" && path === "/internal/prefs") {
          const userRaw = await readRaw(env, "user_prefs");
          const runtime = await readJson(env, "runtime_prefs", {});
          const user = await getUserPrefs(env);
          return jsonResponse({ ok: true, initialized: userRaw !== null, prefs: { ...asObject(runtime), ...user } });
        }
        if (request.method === "POST" && path === "/internal/bootstrap") {
          const body = await request.json();
          const existing = await readRaw(env, "user_prefs");
          if (existing !== null) return jsonResponse({ ok: true, initialized: true, already_initialized: true });
          const incoming = asObject(body.prefs);
          const user = { ...DEFAULT_PREFS };
          const runtime = {};
          for (const [key, value] of Object.entries(incoming)) {
            if (USER_PREF_KEYS.has(key)) user[key] = value;
            else runtime[key] = value;
          }
          await saveUserPrefs(env, user);
          await writeJsonIfChanged(env, "runtime_prefs", runtime);
          return jsonResponse({ ok: true, initialized: true, bootstrapped: true });
        }
        if (request.method === "POST" && path === "/internal/runtime") {
          const body = asObject(await request.json());
          const runtime = {};
          for (const [key, value] of Object.entries(asObject(body.runtime))) {
            if (!USER_PREF_KEYS.has(key)) runtime[key] = value;
          }
          const current = await readJson(env, "runtime_prefs", {});
          const merged = { ...asObject(current), ...runtime };
          const changed = await writeJsonIfChanged(env, "runtime_prefs", merged);
          return jsonResponse({ ok: true, changed });
        }
        if (request.method === "POST" && path === "/internal/state") {
          const body = asObject(await request.json());
          const state = asObject(body.state);
          const encoded = JSON.stringify(state);
          if (encoded.length > 1_900_000) return jsonResponse({ ok: false, error: "Archivio stato troppo grande" }, 413);
          const changed = await writeRawIfChanged(env, "state", encoded);
          return jsonResponse({ ok: true, changed });
        }
        return jsonResponse({ ok: false, error: "Endpoint interno non trovato" }, 404);
      }
      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (error) {
      console.error("Worker error:", error && error.stack ? error.stack : error);
      return jsonResponse({ ok: false, error: "Errore interno del Worker" }, 500);
    }
  },
};
