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

test("stato regionale DAO mostra tutte le stazioni DAO archiviate", async () => {
  const env = makeEnv();
  const telegramCalls = [];
  globalThis.fetch = async (url, init = {}) => {
    telegramCalls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : {} });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
  const state = {};
  for (let i = 1; i <= 30; i++) {
    state["DAO_" + i] = {
      nome: "Stazione DAO " + i,
      corpo_idrico: "Fiume " + i,
      val: i / 10,
      ora: "28/12/26 19:00",
      sensore: "Livello idrometrico"
    };
  }
  env.rows.set("state", JSON.stringify(state));

  await tgUpdate(env, privateMessage("947324755", "/stato", 70));
  const rootMenu = telegramCalls.filter(x => x.body.reply_markup).at(-1);
  assert.ok(rootMenu);
  assert.ok(rootMenu.body.reply_markup.inline_keyboard.some(
    row => row[0].callback_data === "reg:status:DAO"
  ));

  await tgUpdate(env, {
    update_id: 71,
    callback_query: {
      id: "cb-dao-status",
      from: { id: 947324755 },
      data: "reg:status:DAO",
      message: { chat: { id: 947324755, type: "private" } }
    }
  });
  const messages = telegramCalls.filter(x => x.url.includes("/sendMessage")).map(x => String(x.body.text || ""));
  const joined = messages.join("\n");
  assert.match(joined, /Stato idrometri — Autorità di Bacino/);
  for (let i = 1; i <= 30; i++) assert.ok(joined.includes("Stazione DAO " + i));
});
