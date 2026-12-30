/**
 * Scheduler Cloudflare per i workflow GitHub del monitor idrico.
 *
 * Cron Trigger richiesti:
 *   */15 * * * *  -> idrometri (ogni 15 minuti)
 *   */10 * * * *  -> CO (ogni 10 minuti)
 *
 * Secret Cloudflare: GITHUB_TOKEN (fine-grained PAT con Actions: Read and write
 * limitato al repository Tangoooooooo/ven_3.1.0.4.0).
 *
 * L'endpoint HTTP è disabilitato: gli avvii sono consentiti solo dai Cron Trigger.
 */
const OWNER = "Tangoooooooo";
const REPOSITORY = "ven_3.1.0.4.0";
const WORKFLOW = "controllo.yml";
const TARGET_BY_CRON = {
  "*/15 * * * *": "idrometri",
  "*/10 * * * *": "co",
};

export default {
  async scheduled(event, env) {
    const target = TARGET_BY_CRON[event.cron];
    if (!target) {
      throw new Error(`Cron Trigger non riconosciuto: ${event.cron}`);
    }
    await avviaWorkflow(env, target);
  },

  async fetch() {
    return new Response("Not found", { status: 404 });
  },
};

async function avviaWorkflow(env, target) {
  if (!env.GITHUB_TOKEN) {
    throw new Error("Secret GITHUB_TOKEN mancante nel Worker Cloudflare");
  }

  const url = `https://api.github.com/repos/${OWNER}/${REPOSITORY}/actions/workflows/${WORKFLOW}/dispatches`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "monitor-idrico-cloudflare-scheduler",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: { target },
    }),
  });

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`GitHub workflow dispatch fallito (${response.status}): ${detail}`);
  }
}
