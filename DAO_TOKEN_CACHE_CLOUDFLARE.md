# Attivazione cache token DAO nel Cloudflare Worker

Il modulo Python ora cerca il token in `GET /internal/dao-token` e lo salva con
`POST /internal/dao-token`. Entrambe le rotte devono stare dentro la funzione
`internal(request, env, url)`, subito dopo il controllo `requireSyncAuth` e
la dichiarazione di `path`.

Aggiungere questo blocco senza sostituire le altre rotte:

```js
  if (request.method === "GET" && path === "/internal/dao-token") {
    const token = await readRaw(env, "dao_api_token");
    return jsonResponse({ ok: true, token });
  }
  if (request.method === "POST" && path === "/internal/dao-token") {
    const body = asObject(await request.json());
    const token = typeof body.token === "string" ? body.token.trim() : "";
    if (!token || token.length > 8192 || /[\r\n]/.test(token)) {
      return jsonResponse({ ok: false, error: "Token DAO non valido" }, 400);
    }
    await writeRaw(env, "dao_api_token", token);
    return jsonResponse({ ok: true });
  }
```

Le rotte sono protette dal controllo di autenticazione già eseguito all'inizio
della funzione: richiedono quindi l'header `Authorization: Bearer <SYNC_SECRET>`.
Il token non viene restituito nei log e non è esposto alle rotte Telegram.

## Pubblicazione

1. In Cloudflare aprire Workers & Pages → `monitor-idrico-comandi` → Edit code.
2. Inserire il blocco sopra nel punto indicato, lasciando intatto tutto il resto.
3. Salvare e distribuire il Worker.
4. Avviare una singola esecuzione manuale di GitHub Actions e controllare i log:
   la prima esecuzione effettua il login e salva il token; le successive indicano
   che il token è stato riutilizzato, se DAO lo considera ancora valido.

La cache è fail-soft: se la rotta non è ancora pubblicata o Cloudflare non è
raggiungibile, il modulo continua a fare il login DAO normale. ARPAV e FVG non
dipendono da questa funzione.
