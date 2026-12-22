/**
 * Cloudflare Worker multiutente per il monitor idrico.
 * D1 binding: DB. Secrets: TELEGRAM_TOKEN, WEBHOOK_SECRET, SYNC_SECRET.
 * Vars: ADMIN_TELEGRAM_IDS (comma-separated; default iniziale documentato).
 * Riutilizza bot_data(key, value, updated_at); non modifica il webhook da solo.
 */
const INITIAL_ADMIN_ID = "947324755";
const USER_PREF_KEYS = new Set(["filtri", "soglie_manuali", "pending_cmd", "pending_staz", "last_update_id"]);
const DEFAULT_PREFS = { filtri: [], soglie_manuali: {}, pending_cmd: "", pending_staz: "", last_update_id: 0 };

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}
function asObject(value) { return value && typeof value === "object" && !Array.isArray(value) ? value : {}; }
function cleanText(value) { return String(value ?? "").replace(/\s+/g, " ").trim(); }
function htmlEscape(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
}
function adminIds(env) {
  const ids = new Set([INITIAL_ADMIN_ID]);
  for (const id of String(env.ADMIN_TELEGRAM_IDS || "").split(",")) if (/^\d+$/.test(id.trim())) ids.add(id.trim());
  return ids;
}
function validTelegramId(value) { return /^\d{5,15}$/.test(String(value ?? "")); }
function prefsKey(id) { return "user_prefs:" + id; }
function stateKey(id) { return "user_state:" + id; }
function authKey(id) { return "authorized_user:" + id; }

async function readRaw(env, key) {
  const row = await env.DB.prepare("SELECT value FROM bot_data WHERE key = ?1 LIMIT 1").bind(key).first();
  return row ? row.value : null;
}
async function writeRaw(env, key, value) {
  await env.DB.prepare("INSERT INTO bot_data (key, value, updated_at) VALUES (?1, ?2, datetime('now')) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')").bind(key, value).run();
}
async function readJson(env, key, fallback) {
  const raw = await readRaw(env, key);
  if (raw === null) return fallback;
  try { return JSON.parse(raw); } catch { return fallback; }
}
async function writeJson(env, key, value) { await writeRaw(env, key, JSON.stringify(value)); }
async function getPrefs(env, id) {
  return { ...DEFAULT_PREFS, ...asObject(await readJson(env, prefsKey(id), DEFAULT_PREFS)) };
}
async function savePrefs(env, id, prefs) {
  const safe = {
    filtri: Array.isArray(prefs.filtri) ? prefs.filtri.map(cleanText).filter(Boolean).slice(0, 200) : [],
    soglie_manuali: asObject(prefs.soglie_manuali),
    pending_cmd: String(prefs.pending_cmd || "").slice(0, 40),
    pending_staz: String(prefs.pending_staz || "").slice(0, 200),
    last_update_id: Math.max(0, Number(prefs.last_update_id) || 0),
  };
  await writeJson(env, prefsKey(id), safe);
}
async function isAuthorized(env, id) {
  if (adminIds(env).has(String(id))) return true;
  return (await readRaw(env, authKey(id))) === "1";
}
async function authorize(env, id) { await writeRaw(env, authKey(id), "1"); }
async function revoke(env, id) {
  if (adminIds(env).has(String(id))) return false;
  await writeRaw(env, authKey(id), "0");
  return true;
}
async function listUsers(env) {
  const result = await env.DB.prepare("SELECT key, value FROM bot_data WHERE key LIKE 'authorized_user:%' ORDER BY key").bind().all();
  const ids = new Set(adminIds(env));
  for (const row of result.results || []) {
    const id = String(row.key).slice("authorized_user:".length);
    if (row.value === "1" && validTelegramId(id)) ids.add(id);
  }
  return [...ids].sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
}
async function sendTelegram(env, chatId, text, replyMarkup = null) {
  const source = String(text || " ");
  for (let i = 0; i < source.length; i += 3700) {
    const response = await fetch("https://api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/sendMessage", {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ chat_id: String(chatId), text: source.slice(i, i + 3700), parse_mode: "HTML", disable_web_page_preview: true, ...(i === 0 && replyMarkup ? { reply_markup: replyMarkup } : {}) }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.ok) throw new Error("Telegram sendMessage failed: " + (result.description || response.status));
  }
}
async function answerCallback(env, callbackId, text = "") {
  if (!callbackId) return;
  await fetch("https://api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/answerCallbackQuery", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ callback_query_id: callbackId, text: text || undefined }),
  });
}
function parseThresholds(text) {
  const parts = cleanText(text).split(" ");
  if (parts.length !== 3) return null;
  const values = parts.map((part) => {
    if (part === "-" || part.toLowerCase() === "default") return part.toLowerCase();
    if (!/^[+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)$/.test(part)) return null;
    const n = Number(part.replace(",", "."));
    return Number.isFinite(n) ? n : null;
  });
  if (values.some((v) => v === null)) return null;
  const numeric = values.filter((v) => typeof v === "number");
  for (let i = 1; i < numeric.length; i++) if (numeric[i - 1] >= numeric[i]) return null;
  return values;
}
function setOverrides(custom, station, values) {
  const current = custom[station] && typeof custom[station] === "object" ? { ...custom[station] } : (custom[station] !== undefined ? { s1: custom[station] } : {});
  ["s1", "s2", "s3"].forEach((key, i) => {
    if (values[i] === "default") delete current[key];
    else if (values[i] !== "-") current[key] = values[i];
  });
  if (Object.keys(current).length) custom[station] = current;
  else delete custom[station];
}
function thresholdText(value) {
  const n = Number(value);
  return value === undefined || value === null || value === "" || !Number.isFinite(n) ? "N.D." : n.toFixed(2) + " m";
}
function helpText() {
  return "<b>Comandi disponibili</b>\n/aggiungi nome — aggiunge un filtro\n/rimuovi nome — rimuove un filtro\n/soglia Nome stazione 1.20 1.80 2.30 — personalizza le soglie\n/lista — mostra filtri e soglie\n/tutte — monitora tutte le stazioni\n/stato — riepilogo dell'archivio condiviso\n/annulla — annulla l'operazione in corso\n\nIl bot è indipendente e non sostituisce le allerte ufficiali.";
}

function regionLabel(r) { return r === "VEN" ? "PROTEZIONE CIVILE\\nREGIONE DEL VENETO" : "PROTEZIONE CIVILE\\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA"; }
function regionMatch(k,r,region) { if (!region) return true; if (k.startsWith(region+"_")) return true; const x=cleanText((r?.nome||"")+" "+(r?.corpo_idrico||"")); return region==="VEN" && k.startsWith("FVG_") && (/\\(\\s*PN\\s*\\)|\\bPordenone\\b|\\bMeduna\\b|\\bTagliamento\\b/i.test(x)); }
function stationCatalog(state,region) { const m=new Map(); for(const [k,r] of Object.entries(asObject(state))) { if(!r||typeof r!=="object"||!regionMatch(k,r,region)) continue; const n=cleanText(r.nome||""),b=cleanText(r.corpo_idrico||""); if(!n) continue; const id=n.toLocaleLowerCase("it")+"|"+b.toLocaleLowerCase("it"); if(!m.has(id)) m.set(id,{stateKey:k,station:cleanText(n+" "+b),label:b&&b.toLocaleLowerCase("it")!==n.toLocaleLowerCase("it")?n+" — "+b:n}); } return [...m.values()].sort((a,b)=>a.label.localeCompare(b.label,"it")); }
async function regionalMenu(env,mode) { const state=await readJson(env,"state",{}); if(!stationCatalog(state,"VEN").length&&!stationCatalog(state,"FVG").length) return {text:"Archivio stazioni non ancora disponibile.",reply_markup:null}; const titles={status:"📊 Seleziona la regione per lo stato",list:"📋 Seleziona la regione per filtri e soglie",add:"➕ Seleziona la regione per aggiungere stazioni",remove:"➖ Seleziona la regione per rimuovere filtri",threshold:"📏 Seleziona la regione per personalizzare le soglie"}; return {text:"<b>"+titles[mode]+"</b>",reply_markup:{inline_keyboard:[[{text:"PROTEZIONE CIVILE\\nREGIONE DEL VENETO",callback_data:"cmd:"+mode+":VEN"}],[{text:"PROTEZIONE CIVILE\\nREGIONE AUTONOMA FRIULI VENEZIA GIULIA",callback_data:"cmd:"+mode+":FVG"}],[{text:"✖️ Annulla",callback_data:"menucancel"}]]}}; }
async function stationMenu(env,prefs,mode,region,page) { const state=await readJson(env,"state",{}),all=stationCatalog(state,region),size=8,pages=Math.max(1,Math.ceil(all.length/size)),p=Math.min(Math.max(0,page),pages-1),items=all.slice(p*size,(p+1)*size); if(!all.length)return{text:"Nessuna stazione disponibile per "+regionLabel(region)+".",reply_markup:{inline_keyboard:[[{text:"⬅️ Regioni",callback_data:"menuback:"+mode}]]}}; const rows=items.map(x=>[{text:x.label.slice(0,58),callback_data:(mode==="threshold"?"thsel:":"addsel:")+x.stateKey}]); const nav=[]; if(p)nav.push({text:"◀️ Indietro",callback_data:"stationpage:"+mode+":"+region+":"+(p-1)}); if(p<pages-1)nav.push({text:"Avanti ▶️",callback_data:"stationpage:"+mode+":"+region+":"+(p+1)}); if(nav.length)rows.push(nav); rows.push([{text:"⬅️ Regioni",callback_data:"menuback:"+mode},{text:"✖️ Annulla",callback_data:"menucancel"}]); return {text:"<b>"+(mode==="threshold"?"📏 Soglie personalizzate — ":"➕ Aggiungi stazione — ")+regionLabel(region)+"</b>\\nSeleziona la stazione ("+(p+1)+"/"+pages+").",reply_markup:{inline_keyboard:rows}}; }
async function menuCallback(env,data,prefs) { if(data==="menucancel"){prefs.pending_cmd="";prefs.pending_staz="";return{text:"Operazione annullata.",reply_markup:null};} const c=/^cmd:(status|list|add|remove|threshold):(VEN|FVG)$/.exec(data); if(c){const [,mode,region]=c;if(mode==="status")return{text:await regionalStatus(env,prefs,region),reply_markup:null};if(mode==="list")return{text:await regionalList(env,prefs,region),reply_markup:null};if(mode==="remove")return await removeMenu(env,prefs,region,0);return await stationMenu(env,prefs,mode,region,0);} const b=/^menuback:(status|list|add|remove|threshold)$/.exec(data);if(b)return regionalMenu(env,b[1]);const p=/^stationpage:(add|threshold):(VEN|FVG):(\\d+)$/.exec(data);if(p)return stationMenu(env,prefs,p[1],p[2],Number(p[3]));const a=/^addsel:([A-Za-z0-9_-]{1,48})$/.exec(data);if(a){const r=asObject(await readJson(env,"state",{}))[a[1]];if(!r)return{text:"Stazione non più presente.",reply_markup:null};const name=cleanText((r.nome||"")+" "+(r.corpo_idrico||""));prefs.filtri=Array.isArray(prefs.filtri)?prefs.filtri:[];if(!prefs.filtri.some(x=>cleanText(x).toLocaleLowerCase("it")===name.toLocaleLowerCase("it")))prefs.filtri.push(name);return{text:"✅ Aggiunta al monitoraggio: <b>"+htmlEscape(name)+"</b>.",reply_markup:null};}const rp=/^removepage:(VEN|FVG):(\d+)$/.exec(data);if(rp)return removeMenu(env,prefs,rp[1],Number(rp[2]));const rm=/^rmfilter:(\d+)$/.exec(data);if(rm){const i=Number(rm[1]);if(!Number.isInteger(i)||i<0||i>=(prefs.filtri||[]).length)return{text:"Filtro non più disponibile.",reply_markup:null};const gone=prefs.filtri.splice(i,1)[0];return{text:"🗑️ Filtro rimosso: <b>"+htmlEscape(gone)+"</b>.",reply_markup:null};}const t=/^thsel:([A-Za-z0-9_-]{1,48})$/.exec(data);if(t){const r=asObject(await readJson(env,"state",{}))[t[1]];if(!r)return{text:"Stazione non più presente.",reply_markup:null};prefs.pending_cmd="soglia_valori";prefs.pending_staz=cleanText((r.nome||"")+" "+(r.corpo_idrico||""));return{text:"📏 <b>"+htmlEscape(prefs.pending_staz)+"</b>\\nInserisci guardia, arancione e rossa (es. <code>1.20 1.80 2.30</code>). Usa - per lasciare invariata una soglia e default per ripristinarla.",reply_markup:null};}return{text:"Selezione non riconosciuta. Usa /help.",reply_markup:null}; }


async function removeMenu(env,prefs,region,page){const state=await readJson(env,"state",{}),records=Object.entries(asObject(state)).filter(([k,r])=>regionMatch(k,r,region)).map(([,r])=>r),entries=(prefs.filtri||[]).map((v,i)=>({v:String(v),i})).filter(x=>records.some(r=>cleanText([r.nome||"",r.corpo_idrico||"",r.sensore||""].join(" ")).toLocaleLowerCase("it").includes(cleanText(x.v).toLocaleLowerCase("it")))),size=8,pages=Math.max(1,Math.ceil(entries.length/size)),p=Math.min(Math.max(0,page),pages-1),items=entries.slice(p*size,(p+1)*size);if(!entries.length)return{text:"Nessun filtro attivo per "+regionLabel(region)+".",reply_markup:{inline_keyboard:[[{text:"⬅️ Regioni",callback_data:"menuback:remove"}]]}};const rows=items.map(x=>[{text:x.v.slice(0,58),callback_data:"rmfilter:"+x.i}]),nav=[];if(p)nav.push({text:"◀️ Indietro",callback_data:"removepage:"+region+":"+(p-1)});if(p<pages-1)nav.push({text:"Avanti ▶️",callback_data:"removepage:"+region+":"+(p+1)});if(nav.length)rows.push(nav);rows.push([{text:"⬅️ Regioni",callback_data:"menuback:remove"},{text:"✖️ Annulla",callback_data:"menucancel"}]);return{text:"<b>➖ Filtri attivi — "+regionLabel(region)+"</b>\\nScegli il filtro da rimuovere ("+(p+1)+"/"+pages+").",reply_markup:{inline_keyboard:rows}};}

function measurementTimestamp(raw){const value=cleanText(raw||"");if(!value)return null;const iso=Date.parse(value);if(Number.isFinite(iso))return iso;const m=/^(\\d{1,2})[\\/.-](\\d{1,2})[\\/.-](\\d{2,4})(?:\\s+(\\d{1,2}):(\\d{2})(?::(\\d{2}))?)?$/.exec(value);if(!m)return null;const day=Number(m[1]),month=Number(m[2])-1;let year=Number(m[3]);if(year<100)year+=year>=70?1900:2000;const hour=Number(m[4]||0),minute=Number(m[5]||0),second=Number(m[6]||0),wall=Date.UTC(year,month,day,hour,minute,second);const parts=new Intl.DateTimeFormat("en-US",{timeZone:"Europe/Rome",timeZoneName:"shortOffset"}).formatToParts(new Date(wall));const zone=parts.find(x=>x.type==="timeZoneName")?.value||"GMT+1",off=/^GMT([+-])(\\d{1,2})(?::(\\d{2}))?$/.exec(zone);const offset=off?(off[1]==="-"?-1:1)*(Number(off[2])*60+Number(off[3]||0)):60;return wall-offset*60000;}
async function regionalStatus(env,prefs,region){const state=await readJson(env,"state",{}),latest=new Map();for(const [k,r] of Object.entries(asObject(state))){if(!r||typeof r!=="object"||!regionMatch(k,r,region))continue;const label=cleanText((r.nome||"")+"|"+(r.corpo_idrico||"")).toLocaleLowerCase("it"),hay=cleanText([r.nome||"",r.corpo_idrico||"",r.sensore||""].join(" ")).toLocaleLowerCase("it");if((prefs.filtri||[]).length&&!prefs.filtri.some(x=>hay.includes(cleanText(x).toLocaleLowerCase("it"))))continue;const t=measurementTimestamp(r.ora),old=latest.get(label);if(!old||(Number.isFinite(t)&&(!Number.isFinite(old.t)||t>old.t)))latest.set(label,{r,t});}const rows=[...latest.values()].sort((a,b)=>cleanText(a.r.nome).localeCompare(cleanText(b.r.nome),"it")).slice(0,100).map(({r})=>"• 🟢 <b>"+htmlEscape(r.nome||"Stazione")+"</b>: <b>"+htmlEscape(r.val??"N.D.")+" m</b> — "+htmlEscape(r.ora||"orario non disponibile"));return"<b>📊 Stato monitoraggio — "+regionLabel(region)+"</b>\\n<i>Ultime misure archiviate, non in tempo reale; il simbolo non indica sicurezza.</i>\\n\\n"+(rows.join("\\n")||"Nessuna misura corrisponde ai filtri.");}
async function regionalList(env,prefs,region){const state=await readJson(env,"state",{}),stations=stationCatalog(state,region),filters=prefs.filtri||[],custom=asObject(prefs.soglie_manuali),lines=["<b>📋 Elenco — "+regionLabel(region)+"</b>","Stazioni disponibili: <b>"+stations.length+"</b>","Filtri attivi: "+(filters.length?filters.map(htmlEscape).join(", "):"nessuno (tutte le stazioni)")];const keys=stations.map(x=>x.station.toLocaleLowerCase("it")),overrides=Object.entries(custom).filter(([k])=>keys.some(x=>x===cleanText(k).toLocaleLowerCase("it")||x.includes(cleanText(k).toLocaleLowerCase("it"))));lines.push(overrides.length?"<b>Soglie personalizzate:</b>\\n"+overrides.map(([k,v])=>"• "+htmlEscape(k)+": guardia "+thresholdText(v?.s1??v)+", arancione "+thresholdText(v?.s2)+", rossa "+thresholdText(v?.s3)).join("\\n"):"Soglie personalizzate: nessuna.");return lines.join("\\n\\n");}

async function processText(env, text, prefs) {
  const replies = [];
  const filters = Array.isArray(prefs.filtri) ? prefs.filtri : (prefs.filtri = []);
  const custom = asObject(prefs.soglie_manuali);
  prefs.soglie_manuali = custom;
  let pending = prefs.pending_cmd || "";
  let pendingStation = prefs.pending_staz || "";
  if (text === "/annulla") {
    prefs.pending_cmd = ""; prefs.pending_staz = "";
    return ["Operazione annullata."];
  }
  if (!text.startsWith("/") && pending === "aggiungi") {
    if (!filters.some((x) => x.toLocaleLowerCase("it") === text.toLocaleLowerCase("it"))) { filters.push(text); replies.push("Filtro aggiunto: <b>" + htmlEscape(text) + "</b>."); }
    else replies.push("Filtro già presente.");
    pending = "";
    prefs.pending_cmd = pending;
    return replies;
  }
  if (!text.startsWith("/") && pending === "rimuovi") {
    const next = filters.filter((x) => x.toLocaleLowerCase("it") !== text.toLocaleLowerCase("it"));
    if (next.length < filters.length) { prefs.filtri = next; replies.push("Filtro rimosso: <b>" + htmlEscape(text) + "</b>."); }
    else replies.push("Filtro non trovato.");
    pending = "";
    prefs.pending_cmd = pending;
    return replies;
  }
  if (!text.startsWith("/") && pending === "soglia_valori") {
    const values = parseThresholds(text);
    if (!values) replies.push("Formato non valido. Inserisci tre soglie crescenti, ad es. 1.20 1.80 2.30.");
    else { setOverrides(custom, pendingStation, values); pending = ""; pendingStation = ""; replies.push("Soglie aggiornate."); }
    prefs.pending_cmd = pending; prefs.pending_staz = pendingStation;
    return replies;
  }
  if (!text.startsWith("/")) return replies;
  const parts = text.split(/\s+/);
  const command = parts.shift().toLowerCase().split("@")[0];
  const argument = parts.join(" ").trim();
  if (command === "/start" || command === "/help") {
    prefs.pending_cmd = ""; prefs.pending_staz = ""; replies.push(helpText());
  } else if (command === "/aggiungi") {
    if (!argument) { pending = ""; replies.push(await regionalMenu(env, "add")); }
    else if (filters.some((x) => x.toLocaleLowerCase("it") === argument.toLocaleLowerCase("it"))) replies.push("Filtro già presente.");
    else { filters.push(argument); replies.push("Aggiunto: <b>" + htmlEscape(argument) + "</b>."); }
  } else if (command === "/rimuovi") {
    const next = filters.filter((x) => x.toLocaleLowerCase("it") !== argument.toLocaleLowerCase("it"));
    if (!argument) { pending = ""; replies.push(await regionalMenu(env, "remove")); }
    else if (next.length === filters.length) replies.push("Filtro non trovato.");
    else { prefs.filtri = next; replies.push("Rimosso: <b>" + htmlEscape(argument) + "</b>."); }
  } else if (command === "/tutte") {
    prefs.filtri = []; replies.push("Filtri azzerati: monitoraggio di tutte le stazioni.");
  } else if (command === "/soglia") {
    const tokens = argument.split(/\s+/).filter(Boolean);
    if (tokens.length >= 4) {
      const station = tokens.slice(0, -3).join(" ");
      const values = parseThresholds(tokens.slice(-3).join(" "));
      if (!values) replies.push("Uso: /soglia Nome stazione 1.20 1.80 2.30");
      else { setOverrides(custom, station, values); replies.push("Soglie aggiornate per <b>" + htmlEscape(station) + "</b>."); }
    } else if (argument) {
      pending = "soglia_valori"; pendingStation = argument;
      replies.push("Per <b>" + htmlEscape(argument) + "</b> inserisci guardia, arancione e rossa, ad es. 1.20 1.80 2.30.");
    } else { pending = ""; replies.push(await regionalMenu(env, "threshold")); }
  } else if (command === "/lista") {
    replies.push(await regionalMenu(env, "list"));
  } else if (command === "/stato") {
    replies.push(await regionalMenu(env, "status"));
  } else replies.push("Comando non riconosciuto. Usa /help.");
  prefs.pending_cmd = pending; prefs.pending_staz = pendingStation;
  return replies;
}
async function processAdminCommand(env, text) {
  const parts = text.split(/\s+/), command = parts[0], target = parts[1] || "";
  if (command === "/utenti") {
    const users = await listUsers(env);
    return "Utenti autorizzati (" + users.length + "):\n" + users.map((x) => "• <code>" + x + "</code>" + (adminIds(env).has(x) ? " (admin)" : "")).join("\n");
  }
  if (command === "/autorizza" && validTelegramId(target)) {
    await authorize(env, target); return "Utente <code>" + target + "</code> autorizzato.";
  }
  if (command === "/revoca" && validTelegramId(target)) {
    if (!await revoke(env, target)) return "L'amministratore iniziale non può essere revocato.";
    return "Accesso revocato per <code>" + target + "</code>.";
  }
  return "Comandi admin: /autorizza ID, /revoca ID, /utenti.";
}
async function handleTelegram(request, env) {
  const supplied = request.headers.get("x-telegram-bot-api-secret-token") || "";
  if (!env.WEBHOOK_SECRET || supplied !== env.WEBHOOK_SECRET) return jsonResponse({ ok: false, error: "Webhook non autorizzato" }, 403);
  const update = await request.json(), message = update.message, callback = update.callback_query;
  const from = message?.from || callback?.from, chat = message?.chat || callback?.message?.chat;
  const id = String(from?.id ?? "");
  if (!validTelegramId(id) || chat?.type !== "private" || String(chat.id) !== id) {
    if (callback?.id) await answerCallback(env, callback.id, "Sono ammesse solo chat private.");
    return jsonResponse({ ok: true, ignored: true });
  }
  if (!await isAuthorized(env, id)) {
    if (callback?.id) await answerCallback(env, callback.id, "Utente non autorizzato");
    else if (message?.text?.startsWith("/start")) await sendTelegram(env, chat.id, "Accesso non autorizzato. Contatta l'amministratore per richiedere l'abilitazione.");
    return jsonResponse({ ok: true, unauthorized: true });
  }
  const prefs = await getPrefs(env, id), updateId = Number(update.update_id || 0);
  if (updateId && updateId <= Number(prefs.last_update_id || 0)) {
    if (callback?.id) await answerCallback(env, callback.id);
    return jsonResponse({ ok: true, duplicate: true });
  }
  if (callback) {
    const reply = await menuCallback(env, cleanText(callback.data || ""), prefs);
    if (updateId) prefs.last_update_id = updateId;
    await savePrefs(env, id, prefs);
    await answerCallback(env, callback.id);
    await sendTelegram(env, chat.id, reply.text, reply.reply_markup);
    return jsonResponse({ ok: true });
  }
  const text = cleanText(message?.text);
  if (!text) return jsonResponse({ ok: true, ignored: true });
  const replies = adminIds(env).has(id) && /^\/(autorizza|revoca|utenti)(?:\s|$)/i.test(text)
    ? [await processAdminCommand(env, text)] : await processText(env, text, prefs);
  if (updateId) prefs.last_update_id = updateId;
  await savePrefs(env, id, prefs);
  for (const reply of replies) { if (typeof reply === "string") await sendTelegram(env, chat.id, reply); else if (reply && typeof reply === "object") await sendTelegram(env, chat.id, reply.text, reply.reply_markup || null); }
  return jsonResponse({ ok: true });
}
async function requireSyncAuth(request, env) {
  return Boolean(env.SYNC_SECRET) && (request.headers.get("authorization") || "") === "Bearer " + env.SYNC_SECRET;
}
async function registerWebhook(request, env) {
  if (!await requireSyncAuth(request, env)) return jsonResponse({ ok: false, error: "Non autorizzato" }, 401);
  if (!env.TELEGRAM_TOKEN || !env.WEBHOOK_SECRET) return jsonResponse({ ok: false, error: "Segreti Telegram mancanti" }, 500);
  const webhookUrl = new URL(request.url).origin + "/telegram";
  const response = await fetch("https://api.telegram.org/bot" + env.TELEGRAM_TOKEN + "/setWebhook", {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ url: webhookUrl, secret_token: env.WEBHOOK_SECRET, allowed_updates: ["message", "callback_query"], drop_pending_updates: false }),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !result.ok) return jsonResponse({ ok: false, telegram: result }, 502);
  return jsonResponse({ ok: true, webhook_url: webhookUrl });
}
async function internal(request, env, url) {
  if (!await requireSyncAuth(request, env)) return jsonResponse({ ok: false, error: "Non autorizzato" }, 401);
  const path = url.pathname;
  if (request.method === "GET" && path === "/internal/users") {
    const ids = await listUsers(env), users = [];
    for (const id of ids) users.push({ telegram_id: id, prefs: await getPrefs(env, id) });
    return jsonResponse({ ok: true, users });
  }
  if (path === "/internal/user-state" && request.method === "GET") {
    const id = url.searchParams.get("user_id") || "";
    if (!validTelegramId(id) || !await isAuthorized(env, id)) return jsonResponse({ ok: false, error: "Utente non valido" }, 400);
    return jsonResponse({ ok: true, state: await readJson(env, stateKey(id), {}) });
  }
  if (path === "/internal/user-state" && request.method === "POST") {
    const body = asObject(await request.json()), id = String(body.user_id || ""), state = asObject(body.state);
    if (!validTelegramId(id) || !await isAuthorized(env, id)) return jsonResponse({ ok: false, error: "Utente non valido" }, 400);
    const encoded = JSON.stringify(state);
    if (encoded.length > 500000) return jsonResponse({ ok: false, error: "Stato utente troppo grande" }, 413);
    await writeRaw(env, stateKey(id), encoded);
    return jsonResponse({ ok: true });
  }
  if (request.method === "GET" && path === "/internal/prefs") {
    const id = [...adminIds(env)][0], raw = await readRaw(env, prefsKey(id));
    const runtime = await readJson(env, "runtime_prefs", {});
    return jsonResponse({ ok: true, initialized: raw !== null, prefs: { ...asObject(runtime), ...await getPrefs(env, id) } });
  }
  if (request.method === "POST" && path === "/internal/bootstrap") {
    const body = asObject(await request.json()), id = [...adminIds(env)][0];
    if (await readRaw(env, prefsKey(id)) !== null) return jsonResponse({ ok: true, initialized: true, already_initialized: true });
    const incoming = asObject(body.prefs), legacy = asObject(await readJson(env, "user_prefs", {}));
    const prefs = { ...DEFAULT_PREFS }, runtime = {};
    // Priorità al record storico del Worker; il payload locale completa solo i campi assenti.
    for (const [key, value] of Object.entries(incoming)) if (USER_PREF_KEYS.has(key)) prefs[key] = value;
    for (const [key, value] of Object.entries(legacy)) if (USER_PREF_KEYS.has(key)) prefs[key] = value;
    for (const [key, value] of Object.entries(incoming)) if (!USER_PREF_KEYS.has(key)) runtime[key] = value;
    await savePrefs(env, id, prefs);
    await writeJson(env, "runtime_prefs", runtime);
    // La vecchia chiave user_prefs resta intatta per rollback e audit.
    return jsonResponse({ ok: true, initialized: true, bootstrapped: true, admin_id: id });
  }
  if (request.method === "POST" && path === "/internal/runtime") {
    const body = asObject(await request.json()), runtime = {};
    for (const [key, value] of Object.entries(asObject(body.runtime))) if (!USER_PREF_KEYS.has(key)) runtime[key] = value;
    await writeJson(env, "runtime_prefs", { ...asObject(await readJson(env, "runtime_prefs", {})), ...runtime });
    return jsonResponse({ ok: true });
  }
  if (request.method === "POST" && path === "/internal/state") {
    const body = asObject(await request.json()), state = asObject(body.state), encoded = JSON.stringify(state);
    if (encoded.length > 1900000) return jsonResponse({ ok: false, error: "Archivio stato troppo grande" }, 413);
    await writeRaw(env, "state", encoded);
    return jsonResponse({ ok: true });
  }
  return jsonResponse({ ok: false, error: "Endpoint interno non trovato" }, 404);
}
export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      if (request.method === "GET" && url.pathname === "/health") return jsonResponse({ ok: true, service: "monitor-idrico-telegram", multiuser: true });
      if (request.method === "POST" && url.pathname === "/telegram") return await handleTelegram(request, env);
      if (url.pathname.startsWith("/internal/")) return await internal(request, env, url);
      if (request.method === "POST" && url.pathname === "/admin/register") return await registerWebhook(request, env);
      if (request.method === "GET" && url.pathname === "/") return new Response("Monitor idrico Telegram Worker. Health: /health", { headers: { "content-type": "text/plain; charset=utf-8" } });
      return jsonResponse({ ok: false, error: "Not found" }, 404);
    } catch (error) {
      console.error("Worker error:", error?.stack || error);
      return jsonResponse({ ok: false, error: "Errore interno del Worker" }, 500);
    }
  },
};
