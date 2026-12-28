# Integrazione DAO

La fonte DAO è opzionale e supplementare. ARPAV e Protezione Civile FVG
mantengono i propri acquisitori e i propri dati senza modifiche.

## Configurazione

Nel repository GitHub, aggiungere in **Settings → Secrets and variables → Actions**
i seguenti repository secrets:

- `DAO_USERNAME`: nome utente del portale DAO.
- `DAO_PASSWORD`: password del portale DAO.

Le credenziali non devono essere inserite nei file del repository. Se i secrets
non sono configurati, il bot salta DAO e continua con ARPAV/FVG.

## Criteri di inclusione

`dao_module.py` interroga la rete DAO (network 2), accetta soltanto le
associazioni con `idTipoDato=6` (livello idrometrico) e applica una allowlist
di stazioni verificate. Le richieste misure sono suddivise in gruppi di 10.
Per ogni stazione viene conservata l'ultima misura e la precedente; i valori
negativi sono mantenuti e le osservazioni sono ordinate per data.

La allowlist esclude i duplicati già identificati (Ponte di Piave 687,
Latisana T.SI.T.02 9243, Eraclea 1168) e le voci senza associazione idrometrica
confermata (Tramigna 10215 e Squaranto 10185). I punti distinti sullo stesso
corso d'acqua non sono deduplicati soltanto in base al nome del fiume.

## Limiti

- Le stazioni senza misure nell'intervallo interrogato non producono una riga
  nel ciclo corrente; ciò non prova che il sensore sia disattivato.
- DAO non fornisce qui soglie di allerta ufficiali: le soglie restano vuote.
- Se autenticazione o API falliscono, DAO restituisce una lista vuota e non
  interrompe il ciclo ARPAV/FVG.
- L'integrazione non modifica lo storico preesistente: le nuove chiavi hanno
  prefisso `DAO_`.
