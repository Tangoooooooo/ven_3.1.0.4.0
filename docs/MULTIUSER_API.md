# Contratto API interno multiutente

Questa specifica accompagna `multiuser.py`. Il modulo è una parte isolata e testabile del dispatcher: non viene attivato automaticamente dal bot finché il Worker non implementa tutte le API qui descritte.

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
- L'admin iniziale è configurato da secret/env, non da una costante nel codice.
- La migrazione di `user_prefs` storico in `user_prefs:947324755` deve essere idempotente e non cancellare la chiave originale.
- Le preferenze personali non devono essere salvate nel repository.
- Non chiamare `setWebhook` durante test o migrazione.

## Stato implementazione

`multiuser.py` implementa il calcolo/fan-out con stato separato ed è integrato nel ciclo `bot.py` dietro `MULTIUSER_ENABLED=false` (disattivato nel workflow). I test unitari e la verifica di sintassi sono eseguiti da una CI dedicata. Il Worker Cloudflare non è ancora implementato: il sorgente originale non è presente nel repository e il testo copiato in chat era alterato dalla formattazione. Non attivare `MULTIUSER_ENABLED` finché Worker, endpoint, autorizzazioni e test end-to-end non sono verificati.
