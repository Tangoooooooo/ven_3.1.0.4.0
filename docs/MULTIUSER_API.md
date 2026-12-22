# Contratto API interno multiutente

Questa specifica accompagna `multiuser.py` e `worker/index.js`. Il dispatcher Python è integrato in `bot.py` ma resta disattivato finché non vengono completati i test end-to-end e verificato il Worker in un ambiente Cloudflare di staging.

Tutte le rotte sono protette da `Authorization: Bearer <SYNC_SECRET>`. Non esporre queste rotte pubblicamente senza autenticazione.

## Elenco utenti

`GET /internal/users`

Risposta:
```json
{
  "ok": true,
  "users": [
    {
      "telegram_id": "947324755",
      "prefs": {
        "filtri": [],
        "soglie_manuali": {},
        "pending_cmd": "",
        "pending_staz": "",
        "last_update_id": 0
      }
    }
  ]
}
```

Restituire esclusivamente utenti autorizzati e preferenze associate a ciascun ID. Non includere token o dati sensibili.

## Stato notifiche individuale

`GET /internal/user-state?user_id=<telegram_id>`

Risposta: `{"ok":true,"state":{...}}`.

`POST /internal/user-state`

Body: `{"user_id":"<telegram_id>","state":{...}}`.

La chiave D1 persistente deve essere namespaced per ID (ad esempio `user_state:<telegram_id>`). Validare l'ID numerico e imporre un limite alla dimensione del JSON. Lo stato comune `state` resta esclusivamente l'archivio condiviso delle misure: non usarlo per deduplicare avvisi personalizzati.

## Sicurezza e comportamento

- Il Worker deve identificare l'utente con `from.id`, accettare soltanto chat private e verificare l'allowlist prima di elaborare messaggi o callback.
- L'elenco utenti deve essere ordinato in modo deterministico e non deve includere utenti revocati.
- La revoca deve bloccare subito comandi e notifiche.
- L'admin iniziale è l'ID `947324755`; `ADMIN_TELEGRAM_IDS` consente di aggiungere altri amministratori. L'ID iniziale resta sempre amministratore.
- La migrazione di `user_prefs` storico in `user_prefs:947324755` deve essere idempotente e non cancellare la chiave originale.
- Le preferenze personali non devono essere salvate nel repository.
- Non chiamare `setWebhook` durante test o migrazione.

## Stato implementazione

`worker/index.js` implementa allowlist D1 (`authorized_user:<id>`), preferenze per utente (`user_prefs:<id>`), stato notifiche isolato (`user_state:<id>`), webhook Telegram con controllo di `from.id` e chat privata, comandi admin e le API `/internal/users`, `/internal/user-state`, `/internal/prefs`, `/internal/bootstrap`, `/internal/runtime` e `/internal/state`. La migrazione usa il vecchio record `user_prefs` solo se la nuova chiave admin non esiste e conserva il record legacy.

Il Worker ricostruito offre al momento comandi testuali: i vecchi menu inline regionali e la selezione a pagine delle stazioni non sono ancora stati ripristinati; i callback preesistenti ricevono una risposta di fallback. È quindi una base di staging, non ancora equivalente al Worker originale. `MULTIUSER_ENABLED` resta `false`. La CI dedicata verifica `node --check worker/index.js` e i test Python; restano necessari test D1/Telegram simulati, test end-to-end e verifica con la soglia 4 prima dell'attivazione.
