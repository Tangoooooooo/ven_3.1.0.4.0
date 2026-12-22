# Piano di migrazione multiutente

## Stato e vincoli

Questa modifica è isolata nel branch `feature/multiutente-isolato`.
Non modifica `main`, non cambia il Worker attivo, non registra webhook e non avvia deploy.
È stato aggiunto `worker/index.js` come ricostruzione di staging. I menu inline regionali Veneto/FVG, la paginazione delle stazioni e le callback per aggiunta/rimozione filtri e soglie sono stati ripristinati. Il Worker resta esclusivamente di staging e non va ancora pubblicato.

La PR della quarta soglia resta separata. La migrazione multiutente dovrà essere verificata anche con quella modifica prima dell'attivazione, senza fare merge automatici.

## Architettura prevista

- Identità e autorizzazione: usare esclusivamente `message.from.id` / `callback_query.from.id`; accettare soltanto chat private.
- Amministratore iniziale: ID Telegram `947324755`, configurato tramite variabile/segreto Worker e non codificato nei sorgenti.
- Allowlist persistente in D1 tramite chiavi `authorized_user:<telegram_id>`; l'admin iniziale `947324755` è sempre amministratore. `ADMIN_TELEGRAM_IDS` aggiunge ulteriori amministratori.
- Preferenze per utente in chiavi D1 distinte: `user_prefs:<telegram_id>`.
- Deduplicazione update per utente dentro le rispettive preferenze, non con un contatore globale.
- Stato idrometrico condiviso in `state`; preferenze, filtri, soglie manuali e comandi pendenti non condivisi.
- Invio degli alert a ogni utente autorizzato, applicando filtri e soglie manuali individuali.
- Stato dei livelli notificati separato per utente (chiavi `user_state:<telegram_id>`), così l'attività di un utente non sopprime gli avvisi di un altro.
- Endpoint interni protetti da `SYNC_SECRET`; webhook protetto dal secret Telegram esistente.
- Comandi amministrativi previsti: `/autorizza <id>`, `/revoca <id>`, `/utenti`. Solo l'admin può usarli. Revoca immediata: gli utenti revocati non ricevono più notifiche e non possono usare i comandi.

## Compatibilità e migrazione

Il record storico `user_prefs` non deve essere cancellato né sovrascritto durante il passaggio.
Il Worker di staging copia le preferenze dal record storico `user_prefs` in `user_prefs:947324755` solo se la nuova chiave non esiste; conserva il record originale. La copia è eseguita una sola volta per chiave admin. Prima del deploy va verificato il contenuto D1 e fatto un backup.

Le chiavi tecniche condivise (`runtime_prefs`, `state`) restano distinte dalle preferenze utente. Gli endpoint di sincronizzazione Python dovranno pubblicare soltanto dati tecnici e stato comune, mai `preferenze.json` o preferenze personali.

## Adeguamenti Python richiesti

Il processo di acquisizione deve:
1. acquisire le misure una sola volta per ciclo;
2. pubblicare lo stato comune su D1;
3. ottenere dall'endpoint interno l'elenco degli utenti autorizzati e le loro preferenze;
4. calcolare livello e transizioni per ciascun utente, con soglie ufficiali più override personali;
5. confrontare il livello con lo storico notifiche dello stesso utente;
6. inviare solo a quell'utente gli avvisi pertinenti;
7. persistere lo storico per utente in D1.

Non è sicuro riutilizzare l'attuale campo condiviso `livello_monitorato` come deduplicazione multiutente: può far perdere notifiche o generare notifiche incoerenti quando due utenti hanno filtri/soglie diversi.

## Workflow GitHub Actions

Nel workflow multiutente:
- rimuovere il commit/push di `preferenze.json`;
- non salvare preferenze individuali nei file del repository;
- mantenere `stato.json` soltanto se serve come cache tecnica non sensibile, oppure usare D1 come archivio condiviso primario;
- mantenere concorrenza single-run per evitare due cicli di acquisizione simultanei;
- non stampare token, secret o contenuti di preferenze nei log.

## Condizioni obbligatorie prima del deploy

- Test unitari su autorizzazione, revoca, chat di gruppo, deduplica update, migrazione e isolamento preferenze.
- Test con due utenti aventi filtri e soglie differenti: ciascuno deve ricevere soltanto i propri alert.
- Test che dimostri che una revoca blocca sia comandi sia notifiche.
- Test di compatibilità con soglia 4 e con record storici s1-s3.
- Verifica dello schema D1 e backup del record `user_prefs`.
- Verifica che il webhook corrente e i segreti non vengano alterati.
- Attivazione solo dopo approvazione esplicita; nessuna chiamata a `setWebhook` durante i test.

## Stato e limiti della ricostruzione

`worker/index.js` è una ricostruzione JavaScript pulita del flusso multiutente e delle API richieste da `bot.py`. Gestisce chat private, `from.id`, allowlist, comandi admin, preferenze per utente, deduplica update per utente e storico notifiche per utente. I menu regionali sono stati reintegrati: `/aggiungi`, `/rimuovi`, `/soglia`, `/lista` e `/stato` aprono la selezione Veneto/FVG; le stazioni sono mostrate a pagine e i callback modificano solo le preferenze dell'utente che li ha selezionati. I test automatizzati simulano D1 e Telegram e coprono autorizzazione, chat private, isolamento delle preferenze e API dello stato. Prima di considerarlo pronto occorrono comunque prove end-to-end su un ambiente Cloudflare di staging, verifica dello schema D1 reale, verifica della migrazione dei dati e compatibilità con il Worker live.

La CI `test-multiutente.yml` esegue compilazione Python, `node --check worker/index.js`, test Python e test Worker simulati (`tests/worker.test.mjs`). Anche `multiuser-validation.yml` esegue la verifica sintattica e i test Python. `MULTIUSER_ENABLED` resta disattivato nel workflow operativo. Nessun deploy o cambio webhook è stato eseguito.
