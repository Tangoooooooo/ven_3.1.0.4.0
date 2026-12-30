import test from "node:test";
import assert from "node:assert/strict";
import scheduler from "../worker/scheduler.js";

test("Cron ogni 15 minuti avvia solo il workflow idrometri", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return new Response(null, { status: 204 });
  };
  try {
    await scheduler.scheduled({ cron: "*/15 * * * *" }, { GITHUB_TOKEN: "test-token" });
    assert.match(request.url, /actions\/workflows\/controllo\.yml\/dispatches$/);
    assert.deepEqual(JSON.parse(request.options.body), {
      ref: "main",
      inputs: { target: "idrometri" },
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("Cron ogni 10 minuti avvia solo il workflow CO", async () => {
  const originalFetch = globalThis.fetch;
  let request;
  globalThis.fetch = async (url, options) => {
    request = { url, options };
    return new Response(null, { status: 204 });
  };
  try {
    await scheduler.scheduled({ cron: "*/10 * * * *" }, { GITHUB_TOKEN: "test-token" });
    assert.deepEqual(JSON.parse(request.options.body), {
      ref: "main",
      inputs: { target: "co" },
    });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("Cron sconosciuto non invia richieste a GitHub", async () => {
  await assert.rejects(
    scheduler.scheduled({ cron: "0 * * * *" }, { GITHUB_TOKEN: "test-token" }),
    /non riconosciuto/,
  );
});

test("Il trigger HTTP pubblico non avvia workflow", async () => {
  const response = await scheduler.fetch();
  assert.equal(response.status, 404);
});

test("Errore GitHub viene riportato al Cron Trigger", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("Bad credentials", { status: 401 });
  try {
    await assert.rejects(
      scheduler.scheduled({ cron: "*/10 * * * *" }, { GITHUB_TOKEN: "test-token" }),
      /401.*Bad credentials/,
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});
