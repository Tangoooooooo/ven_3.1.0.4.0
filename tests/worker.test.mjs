import test from "node:test";
import assert from "node:assert/strict";
import worker from "../worker/index.js";

function makeEnv() {
  const rows = new Map();
  const DB = {
    prepare(sql) {
      return {
        bind(...args) {
          return {
            async first() {
              if (sql.includes("SELECT value FROM bot_data")) {
                const value = rows.get(args[0]);
                return value === undefined ? null : { value };
              }
              return null;
            },
            async run() {
              if (sql.includes("INSERT INTO bot_data")) rows.set(args[0], args[1]);
              return { success: true };
            },
            async all() {
              if (sql.includes("SELECT key, value FROM bot_data")) {
                return { results: [...rows.entries()].filter(([key]) => key.startsWith("authorized_user:")).map(([key, value]) => ({ key, value })) };
              }
              return { results: [] };
            },
          };
        },
      };
    },
  };
  return { DB, TELEGRAM_TOKEN: "test-token", WEBHOOK_SECRET: "hook-secret", SYNC_SECRET: "sync-secret", rows };
}
function tgUpdate(env, update) {
  return worker.fetch(new Request("https://worker.test/telegram", {
    method: "POST",
    headers: { "content-type": "application/json", "x-telegram-bot-api-secret-token": env.WEBHOOK_SECRET },
    body: JSON.stringify(update),
  }), env);
}
function privateMessage(id, text, updateId, chatType = "private") {
  return { update_id: updateId, message: { from: { id: Number(id) }, chat: { id: Number(id), type: chatType }, text } };
}
function authRequest(env, path, method = "GET", body) {
  return new Request("https://worker.test" + path, {
    method,
    headers: { authorization: "Bearer " + env.SYNC_SECRET, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

test("admin authorizes users and preferences remain isolated", async () => {
  const env = makeEnv();
  globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  let response = await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  assert.equal(response.status, 200);
  response = await tgUpdate(env, privateMessage("123456789", "/start", 2));
  assert.equal(response.status, 200);
  await tgUpdate(env, privateMessage("123456789", "/aggiungi Piave", 3));
  await tgUpdate(env, privateMessage("947324755", "/autorizza 987654321", 4));
  await tgUpdate(env, privateMessage("987654321", "/start", 5));

  const first = JSON.parse(env.rows.get("user_prefs:123456789"));
  const second = JSON.parse(env.rows.get("user_prefs:987654321"));
  assert.deepEqual(first.filtri, ["Piave"]);
  assert.deepEqual(second.filtri, []);

  response = await worker.fetch(authRequest(env, "/internal/users"), env);
  const payload = await response.json();
  assert.equal(payload.ok, true);
  assert.deepEqual(payload.users.map((u) => u.telegram_id), ["123456789", "947324755", "987654321"]);
});

test("private chat restriction and per-user notification state", async () => {
  const env = makeEnv();
  globalThis.fetch = async () => new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  const groupUpdate = privateMessage("123456789", "/aggiungi Brenta", 2, "group");
  const ignored = await tgUpdate(env, groupUpdate);
  assert.equal((await ignored.json()).ignored, true);
  assert.equal(env.rows.has("user_prefs:123456789"), false);

  let response = await worker.fetch(authRequest(env, "/internal/user-state", "POST", { user_id: "947324755", state: { station: { livello: 2 } } }), env);
  assert.equal(response.status, 200);
  response = await worker.fetch(authRequest(env, "/internal/user-state?user_id=947324755"), env);
  assert.deepEqual((await response.json()).state, { station: { livello: 2 } });
  response = await worker.fetch(authRequest(env, "/internal/user-state?user_id=123456789"), env);
  assert.deepEqual((await response.json()).state, {});
});

test("legacy preferences are migrated once and retained", async () => {
  const env = makeEnv();
  env.rows.set("user_prefs", JSON.stringify({ filtri: ["Tagliamento"], soglie_manuali: {} }));
  const request = authRequest(env, "/internal/bootstrap", "POST", { prefs: { filtri: ["locale"], last_sensor_check_ts: 123 } });
  const response = await worker.fetch(request, env);
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse(env.rows.get("user_prefs:947324755")).filtri, ["Tagliamento"]);
  assert.equal(env.rows.has("user_prefs"), true);
  assert.deepEqual(JSON.parse(env.rows.get("runtime_prefs")), { last_sensor_check_ts: 123 });
});

test("menu regionali guida aggiunta stazione tramite callback", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  await tgUpdate(env, privateMessage("947324755", "/aggiungi", 30));
  const rootMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.ok(rootMenu);
  assert.equal(rootMenu.body.reply_markup.inline_keyboard[0][0].callback_data, "reg:add:VEN");

  await tgUpdate(env, {
    update_id: 31,
    callback_query: {
      id: "cb-region",
      from: { id: 947324755 },
      data: "reg:add:VEN",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  const categoryMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.equal(categoryMenu.body.reply_markup.inline_keyboard[0][0].callback_data, "cat:add:VEN:0:0");

  await tgUpdate(env, {
    update_id: 32,
    callback_query: {
      id: "cb-category",
      from: { id: 947324755 },
      data: "cat:add:VEN:0:0",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  const riverMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.equal(riverMenu.body.reply_markup.inline_keyboard[0][0].callback_data, "riv:add:VEN:0:0:0");

  await tgUpdate(env, {
    update_id: 33,
    callback_query: {
      id: "cb-river",
      from: { id: 947324755 },
      data: "riv:add:VEN:0:0:0",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  const stationMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.equal(stationMenu.body.reply_markup.inline_keyboard[0][0].callback_data, "addsel:VEN:0:0:0");

  await tgUpdate(env, {
    update_id: 34,
    callback_query: {
      id: "cb-station",
      from: { id: 947324755 },
      data: "addsel:VEN:0:0:0",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  const prefs = JSON.parse(env.rows.get("user_prefs:947324755"));
  assert.deepEqual(prefs.filtri, ["Adige a Albaredo"]);
});

test("comando admin /invia recapita testo libero letteralmente a tutti gli utenti", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  await tgUpdate(env, privateMessage("947324755", "/autorizza 987654321", 2));
  telegramCalls.length = 0;
  const message = "Avviso <b>importante</b> & aggiornamento\nSeconda riga 🙂";
  const response = await tgUpdate(env, privateMessage("947324755", "/invia " + message, 3));
  assert.equal(response.status, 200);
  const sent = telegramCalls.filter(x => x.url.includes("/sendMessage") && x.body.text === message);
  assert.deepEqual(sent.map(x => String(x.body.chat_id)).sort(), ["123456789", "947324755", "987654321"]);
  assert.ok(sent.every(x => !("parse_mode" in x.body)));
  assert.deepEqual(JSON.parse(env.rows.get("user_prefs:947324755")).filtri, []);
});

test("comando /invia non è disponibile agli utenti non amministratori", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  telegramCalls.length = 0;
  await tgUpdate(env, privateMessage("123456789", "/invia messaggio riservato", 2));
  const sent = telegramCalls.filter(x => x.url.includes("/sendMessage"));
  assert.equal(sent.length, 1);
  assert.equal(String(sent[0].body.chat_id), "123456789");
  assert.ok(!String(sent[0].body.text || "").includes("messaggio riservato"));
});

test("comando admin testallerta invia a tutti gli utenti senza alterare preferenze", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  await tgUpdate(env, privateMessage("947324755", "/autorizza 987654321", 2));
  telegramCalls.length = 0;

  const response = await tgUpdate(env, privateMessage("947324755", "/testallerta", 3));
  assert.equal(response.status, 200);
  const broadcasts = telegramCalls.filter(x => x.url.includes("/sendMessage"));
  const testMessages = broadcasts.filter(x => String(x.body.text || "").includes("MESSAGGIO DI TEST"));
  assert.deepEqual(testMessages.map(x => String(x.body.chat_id)).sort(), ["123456789", "947324755", "987654321"]);
  assert.ok(testMessages.every(x => x.body.text.includes("23.0 m³/s")));
  assert.ok(testMessages.every(x => x.body.text.includes("NON È UN'ALLERTA REALE")));
  assert.match(String(broadcasts.at(-1)?.body.text || ""), /3 messaggi inviati su 3 utenti autorizzati/);
  assert.deepEqual(JSON.parse(env.rows.get("user_prefs:947324755")).filtri, []);
});

test("comando testallerta non è disponibile agli utenti non amministratori", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  telegramCalls.length = 0;
  await tgUpdate(env, privateMessage("123456789", "/testallerta", 2));
  const sent = telegramCalls.filter(x => x.url.includes("/sendMessage"));
  assert.equal(sent.length, 1);
  assert.ok(!String(sent[0].body.text || "").includes("MESSAGGIO DI TEST"));
});

test("le stazioni DAO sono integrate nelle sezioni dei rispettivi corsi d'acqua", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  const stations = [
    ["DAO_417", "Fossalta di Portogruaro", "LUGUGNANA"], ["DAO_418", "Pramaggiore", "LONCON"],
    ["DAO_1154", "Brenta a Campo San Martino", "BRENTA"], ["DAO_1155", "Cismon a Fonzaso", "CISMON"],
    ["DAO_1156", "Piave a Cortellazzo", "PIAVE"], ["DAO_1159", "Piave a Ponte dei Granatieri", "PIAVE"],
    ["DAO_1161", "Tesina a Lupia", "TESINA"], ["DAO_1167", "Cismon a Cismon del Grappa", "CISMON"],
    ["DAO_1169", "Leogra a Schio-Liviera", "LEOGRA"], ["DAO_1171", "Orolo a Motta", "OROLO"],
    ["DAO_1173", "Valgadena a Valstagna", "VALGADENA"], ["DAO_1217", "Bacchiglione a Ponte 4 Martiri", "BACCHIGLIONE"],
    ["DAO_9241", "Cavrato", "CAVRATO"], ["DAO_9244", "Volta di Latisana", "TAGLIAMENTO"],
    ["DAO_10148", "Prognetto Lena a Pescantina", "PROGNETTO LENA"], ["DAO_10149", "Progno a Grezzana", "PROGNO DI VALPANTENA"],
    ["DAO_10150", "Progno a Mezzane di Sotto", "PROGNO DI MEZZANE"], ["DAO_10151", "Progno a Negrar di Verona", "PROGNO DI NEGRAR"],
    ["DAO_10153", "Tasso a Caprino Veronese", "TASSO"], ["DAO_10155", "Progno d'Illasi a Tregnago", "ILLASI"],
    ["DAO_10157", "Chiampo ad Arzignano", "CHIAMPO"], ["DAO_10159", "Tasso a Cavaion Veronese", "TASSO"],
    ["DAO_10162", "Alpone a Montecchia di Crosara", "ALPONE"], ["DAO_10172", "Fratta a Zimella", "FRATTA"],
    ["DAO_10174", "Collettore Zerpano a Veronella", "ZERPANO"], ["DAO_10222", "Canale SAVA a Ronco all'Adige", "SAVA"],
    ["DAO_10224", "Bacchiglione a Pontelongo", "BACCHIGLIONE"], ["DAO_10225", "Muson dei Sassi a Loreggia", "MUSON DEI SASSI"],
    ["DAO_10307", "Progno a San Pietro in Cariano", "PROGNO DI FUMANE"], ["DAO_10367", "Adige a Ponte S.Pancrazio", "ADIGE"]
  ];
  const state = {};
  for (const [id, nome] of stations) state[id] = { nome, val: 0.5, ora: "28/12/26 19:00", sensore: "Livello idrometrico" };
  env.rows.set("state", JSON.stringify(state));
  await tgUpdate(env, privateMessage("947324755", "/stato", 70));
  const rootMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.ok(rootMenu);
  assert.ok(!rootMenu.body.reply_markup.inline_keyboard.some(row => String(row[0].callback_data || "").endsWith(":DAO")));
  for (const [index, region] of ["VEN", "FVG"].entries()) {
    await tgUpdate(env, {
      update_id: 71 + index,
      callback_query: {
        id: "cb-" + region.toLowerCase() + "-status",
        from: { id: 947324755 },
        data: "reg:status:" + region,
        message: { chat: { id: 947324755, type: "private" } }
      }
    });
  }
  const joined = telegramCalls.filter(x => x.url.includes("/sendMessage")).map(x => String(x.body.text || "")).join("\n");
  for (const [id, name, river] of stations) {
    assert.ok(joined.includes(name), id + " non visualizzata");
    assert.ok(joined.includes("(" + river + ")"), id + " non associata a " + river);
  }
});


test("selezione bacini CO per utente e deduplicazione delle notifiche", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  await tgUpdate(env, privateMessage("947324755", "/bacini", 80));
  const menu = telegramCalls.filter((x) => x.body.reply_markup).at(-1);
  assert.ok(menu);
  assert.equal(menu.body.reply_markup.inline_keyboard.length, 7);
  await tgUpdate(env, {
    update_id: 81,
    callback_query: {
      id: "cb-basin-piave",
      from: { id: 947324755 },
      data: "pb:toggle:4",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  assert.deepEqual(JSON.parse(env.rows.get("user_prefs:947324755")).portal_bacini, [4]);
  // Isola le chiamate Telegram della notifica da quelle del menu /bacini.
  telegramCalls.length = 0;
  // Il primo ciclo stabilisce la baseline degli eventi già presenti; da qui testiamo una nuova segnalazione.
  await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [] }), env);

  const event = {
    event_id: "segnalazione:4:987", kind: "segnalazione", basin_id: 4,
    data: "2026-12-30", comune: "Comune test", categoria: "Livello acqua",
    livello: "alto", descrizione: "Segnalazione di prova",
    latitudine: 0, longitudine: 0,
    allegati: [{ url: "https://files.example.test/foto.jpg", name: "foto.jpg" }],
  };
  let response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [event] }), env);
  let result = await response.json();
  assert.equal(result.delivered, 1);
  assert.equal(result.duplicates, 0);
  assert.equal(telegramCalls.filter((x) => x.url.includes("/sendMessage")).length, 1);
  const sentText = telegramCalls.find((x) => x.url.includes("/sendMessage")).body.text;
  assert.match(sentText, /0[.]0000000, 0[.]0000000/);
  assert.match(sentText, /foto\.jpg/);
  assert.match(sentText, /google\.com\/maps/);

  response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [event] }), env);
  result = await response.json();
  assert.equal(result.delivered, 0);
  assert.equal(result.duplicates, 1);
  assert.equal(telegramCalls.filter((x) => x.url.includes("/sendMessage")).length, 1);
});




test("gli avvisi amministratore segnalano interruzione e ripristino del polling CO", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  let response = await worker.fetch(authRequest(env, "/internal/portal-poll-status", "POST", {
    status: "error", code: "HTTP 429", basin: "PIAVE", detail: "Limite richieste raggiunto",
  }), env);
  assert.equal((await response.json()).notified, true);
  response = await worker.fetch(authRequest(env, "/internal/portal-poll-status", "POST", {
    status: "error", code: "HTTP 429", basin: "PIAVE", detail: "Ancora in errore",
  }), env);
  assert.equal((await response.json()).notified, false);
  response = await worker.fetch(authRequest(env, "/internal/portal-poll-status", "POST", { status: "ok" }), env);
  assert.equal((await response.json()).recovered, true);
  const messages = telegramCalls.filter((x) => x.url.includes("/sendMessage"));
  assert.equal(messages.length, 2);
  assert.match(messages[0].body.text, /Polling Osservatorio CO interrotto/);
  assert.match(messages[1].body.text, /Polling Osservatorio CO ripristinato/);
});

test("il primo polling CO senza allarmi inizializza la baseline senza sopprimere allarmi futuri", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  let response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [] }), env);
  assert.equal((await response.json()).delivered, 0);
  assert.ok(env.rows.has("portal_alarm_baseline_v1"));

  await tgUpdate(env, privateMessage("947324755", "/bacini", 110));
  await tgUpdate(env, {
    update_id: 111,
    callback_query: {
      id: "cb-basin-piave-new-alert",
      from: { id: 947324755 },
      data: "pb:toggle:4",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  telegramCalls.length = 0;
  const alarm = {
    event_id: "allarme:4:alarm-new-after-empty-baseline",
    kind: "allarme", basin_id: 4, data: "2026-12-30T00:00:00Z",
    comune: "Comune test", note: "Nuovo allarme",
  };
  response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [alarm] }), env);
  const result = await response.json();
  assert.equal(result.delivered, 1);
  assert.match(telegramCalls.find((x) => x.url.includes("/sendMessage")).body.text, /ALLARME — PIAVE/);
});

test("il primo polling CO registra le segnalazioni esistenti senza inviarle e notifica quelle nuove", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  await tgUpdate(env, privateMessage("947324755", "/bacini", 120));
  await tgUpdate(env, {
    update_id: 121,
    callback_query: {
      id: "cb-basin-piave-signal-baseline",
      from: { id: 947324755 },
      data: "pb:toggle:4",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  telegramCalls.length = 0;

  const oldSignal = {
    event_id: "segnalazione:4:signal-existing",
    kind: "segnalazione", basin_id: 4, data: "2026-12-29",
    comune: "Comune test", note: "Segnalazione preesistente",
  };
  let response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [oldSignal] }), env);
  let result = await response.json();
  assert.equal(result.baseline_suppressed, 1);
  assert.equal(result.delivered, 0);
  assert.ok(env.rows.has("portal_signal_baseline_v1"));

  const newSignal = {
    event_id: "segnalazione:4:signal-new",
    kind: "segnalazione", basin_id: 4, data: "2026-12-30",
    comune: "Comune test", note: "Nuova segnalazione",
  };
  response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [newSignal] }), env);
  result = await response.json();
  assert.equal(result.delivered, 1);
  assert.match(telegramCalls.find((x) => x.url.includes("/sendMessage")).body.text, /Nuova segnalazione/);
});

test("gli allarmi CO vengono inviati agli utenti che hanno selezionato il bacino", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };

  await tgUpdate(env, privateMessage("947324755", "/bacini", 90));
  await tgUpdate(env, {
    update_id: 91,
    callback_query: {
      id: "cb-basin-piave-alert",
      from: { id: 947324755 },
      data: "pb:toggle:4",
      message: { chat: { id: 947324755, type: "private" } },
    },
  });
  telegramCalls.length = 0;

  const oldAlarm = {
    event_id: "allarme:4:alarm-old",
    kind: "allarme",
    basin_id: 4,
    data: "2026-12-29T00:00:00Z",
    comune: "Comune test",
    note: "Allarme preesistente",
  };
  // Il primo ciclo registra gli allarmi già presenti senza notificarli.
  let response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [oldAlarm] }), env);
  let result = await response.json();
  assert.equal(result.baseline_suppressed, 1);
  assert.equal(result.delivered, 0);

  const alarm = {
    event_id: "allarme:4:alarm-123",
    kind: "allarme",
    basin_id: 4,
    data: "2026-12-30T00:00:00Z",
    comune: "Comune test",
    note: "Allarme idraulico di prova",
  };
  response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [alarm] }), env);
  result = await response.json();
  assert.equal(result.delivered, 1);
  assert.equal(result.duplicates, 0);
  const sent = telegramCalls.filter((x) => x.url.includes("/sendMessage"));
  assert.equal(sent.length, 1);
  assert.match(sent[0].body.text, /ALLARME — PIAVE/);
  assert.match(sent[0].body.text, /Comune test/);
  assert.match(sent[0].body.text, /Allarme idraulico di prova/);

  response = await worker.fetch(authRequest(env, "/internal/portal-notifications", "POST", { events: [alarm] }), env);
  result = await response.json();
  assert.equal(result.delivered, 0);
  assert.equal(result.duplicates, 1);
  assert.equal(telegramCalls.filter((x) => x.url.includes("/sendMessage")).length, 1);
});


test("comando admin /testsegnalazione accoda un test reale e lo invia a tutti senza deduplicare", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    if (String(url).startsWith("https://nominatim.openstreetmap.org/reverse")) {
      return new Response(JSON.stringify({ address: {
        road: "Via di prova", house_number: "7", postcode: "30020", village: "Località di prova",
      } }), { status: 200 });
    }
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  await tgUpdate(env, privateMessage("947324755", "/autorizza 987654321", 2));
  telegramCalls.length = 0;
  await tgUpdate(env, privateMessage("123456789", "/testsegnalazione", 3));
  assert.equal(telegramCalls.filter(x => x.url.includes("/sendMessage")).length, 1);
  await tgUpdate(env, privateMessage("947324755", "/testsegnalazione", 4));
  const pending = JSON.parse(env.rows.get("portal_signal_test_request"));
  assert.ok(pending.request_id);
  const event = {
    event_id: "segnalazione:4:real-123", kind: "segnalazione", basin_id: 4,
    data: "2026-12-30T10:00:00Z", comune: "Comune reale", categoria: "Idraulica",
    titolo: "Livello acqua", note: "Dato reale", indirizzo: "",
    latitudine: 45.1, longitudine: 11.2,
    allegati: [{ url: "https://files.example.test/foto.jpg", name: "foto.jpg" }],
  };
  const response = await worker.fetch(authRequest(env, "/internal/portal-test-result", "POST", {
    request_id: pending.request_id, event,
  }), env);
  const result = await response.json();
  assert.equal(result.delivered, 3);
  assert.equal(result.failed, 0);
  const sent = telegramCalls.filter(x => x.url.includes("/sendMessage") && String(x.body.text).includes("TEST SEGNALAZIONE REALE"));
  assert.deepEqual(sent.map(x => String(x.body.chat_id)).sort(), ["123456789", "947324755", "987654321"]);
  const message = sent[0].body.text;
  assert.ok(sent.every(x => x.body.text.includes("foto.jpg")));
  assert.ok(message.includes("🕗 <i>Segnalazione</i>"));
  assert.ok(message.includes("👤 <i>Segnalante:</i> <b>Cittadino</b>"));
  assert.ok(!message.includes("Richiedente") && !message.includes("Comune reale"));
  assert.ok(message.includes("📝 <i>Note:</i> Dato reale"));
  assert.ok(!message.includes("📝 <i>Note:</i> <b>"));
  assert.ok(message.includes("📍 <i>Indirizzo indicativo (mappa):</i>\\n<a href=\\"https://www.google.com/maps/search/?api=1&query="));
  assert.ok(message.includes("Via di prova 7, 30020, Località di prova"));
  assert.ok(message.includes("© OpenStreetMap contributors"));
  assert.ok(message.includes("🧭 <i>Coordinate GPS WGS84 decimali:</i>\n<a href=\"https://www.google.com/maps?q="));
  assert.ok(message.includes("\n\n🌐"));
  assert.ok(message.includes("\n\n👤"));
  assert.equal(env.rows.has("portal_notified:947324755"), false);
  assert.equal(env.rows.has("portal_signal_baseline_v1"), false);
  assert.equal(JSON.parse(env.rows.get("portal_signal_test_request")), null);
});

test("testsegnalazione senza eventi reali comunica l'assenza senza inventare dati e conta gli invii", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  telegramCalls.length = 0;
  env.rows.set("portal_signal_test_request", JSON.stringify({ request_id: "no-signal", created_at: Date.now() }));
  const response = await worker.fetch(authRequest(env, "/internal/portal-test-result", "POST", {
    request_id: "no-signal", event: null,
  }), env);
  const result = await response.json();
  const sent = telegramCalls.filter(x => x.url.includes("/sendMessage"));
  assert.equal(result.users, 2);
  assert.equal(result.delivered, 2);
  assert.equal(result.failed, 0);
  assert.equal(sent.length, 2);
  assert.ok(sent.every(x => x.body.text.includes("Nessuna segnalazione reale validata")));
  assert.ok(sent.every(x => !x.body.text.includes("Comune reale")));
  assert.equal(env.rows.has("portal_signal_baseline_v1"), false);
});

test("comando /testsegnalazione non è disponibile agli utenti non amministratori", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  await tgUpdate(env, privateMessage("947324755", "/autorizza 123456789", 1));
  telegramCalls.length = 0;
  await tgUpdate(env, privateMessage("123456789", "/testsegnalazione", 2));
  assert.equal(env.rows.has("portal_signal_test_request"), false);
  assert.equal(telegramCalls.filter(x => x.url.includes("/sendMessage")).length, 1);
});
