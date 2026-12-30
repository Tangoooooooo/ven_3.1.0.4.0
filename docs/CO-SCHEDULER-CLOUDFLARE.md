# Scheduler Cloudflare per idrometri e segnalazioni CO

Questo Worker sostituisce il piccolo Worker di automazione che attualmente invia
un `workflow_dispatch` generico a `controllo.yml`. Non sostituisce
`monitor-idrico-comandi` e non modifica il Worker Telegram.

## Configurazione Cloudflare

1. Attendere il merge della PR che introduce questo file e il nuovo input
   `target` in `.github/workflows/controllo.yml`.
2. Aprire il Worker Cloudflare che oggi avvia il workflow degli idrometri.
3. Sostituire il suo codice con il contenuto di `worker/scheduler.js`.
4. Lasciare il secret `GITHUB_TOKEN` già configurato. Deve essere un fine-grained
   Personal Access Token limitato al repository `Tangoooooooo/ven_3.1.0.4.0`
   con permesso repository **Actions: Read and write**. Non inserirlo nel codice.
5. In **Settings → Triggers → Cron Triggers**, mantenere il trigger esistente
   ogni 15 minuti e aggiungere un secondo trigger con espressione:
   `*/10 * * * *`.
6. Salvare e distribuire il Worker.

## Instradamento

- `*/15 * * * *` invia `workflow_dispatch` con `target=idrometri`.
- `*/10 * * * *` invia `workflow_dispatch` con `target=co`.
- Il workflow GitHub esegue un solo job per ciascun dispatch.
- Le due esecuzioni hanno gruppi di concorrenza distinti.
- Le esecuzioni manuali dalla pagina GitHub mantengono `idrometri` come scelta
  predefinita.
- Le chiamate HTTP al Worker non avviano workflow: il metodo `fetch` restituisce
  404, evitando che un endpoint pubblico possa avviare esecuzioni.

## Verifica dopo il deploy

Controllare in GitHub Actions che gli avvii Cloudflare risultino come
`workflow_dispatch` e che, negli input del run, `target` corrisponda al
processo previsto. Verificare un run CO completato prima di considerare
operativo l'invio automatico.

Il Worker Cloudflare non legge né riceve credenziali del portale CO: queste
restano nei GitHub Actions Secrets già usati dallo script Python.
