---
tipo: scheda
descrizione: servizio che legge i canali Telegram di offerte con l'account di Luca, filtra con le schede di ricerca e avvisa su Bark
alias: [telegram, homelab-telegram, userbot, telethon, offerte, canali, tgctl, scheda di ricerca, prezzo massimo, prova a vuoto, MODALITA_PROVA, FloodWait, sessione non valida, login, telegram.db, notify.py, notify_bark.json, VERSIONE, rilascio, Dockerfile, .dockerignore]
tag: [servizio, notifiche, prezzi, sicurezza]
stato: verificata
uso: attivo
verificata: 2026-12-29@2963d4b#c37321e7
fonti:
  - app/main.py
  - app/service.py
  - app/pipeline.py
  - app/scheda.py
  - app/post.py
  - app/prezzo.py
  - app/store.py
  - app/tg_client.py
  - app/tgctl.py
  - app/health.py
  - app/config.py
  - Dockerfile
  - .forgejo/workflows/rilascio.yml
tocca:
  - homelab-infra:stacks/telegram/compose.yml
  - homelab-infra:stacks/telegram/stack.yml
  - homelab-infra:stacks/telegram/config/tgctl
  - homelab-infra:claude/skills/telegram/SKILL.md
  - homelab-infra:automations/jobs/notify.py
  - homelab-infra:automations/jobs/notify_bark.json
---
# App telegram

Un userbot (client Telethon con l'account principale di Luca) che **legge soltanto**: guarda i post dei canali scelti, li confronta
con le «schede» di ricerca e manda un avviso Bark quando uno interessa. È separato dal bot dei prezzi. Qui c'è l'app; container,
rete e segreti sono in `homelab-infra:stacks/telegram/stack.yml` e `homelab-infra:stacks/telegram/compose.yml`.

## Com'è fatta
| Modulo in `app/` | Che cosa fa |
|---|---|
| `main.py` | comandi `serve` e `login`; tiene vivi i cicli del servizio |
| `service.py` | post in arrivo, controllo attivo dei canali, richieste di `tgctl` |
| `pipeline.py` | decide se avvisare e compone l'avviso |
| `scheda.py`, `post.py`, `prezzo.py` | scheda e confronto dei termini; post, link e chiave di deduplica; importi in euro |
| `store.py` | database SQLite `telegram.db`: schede, canali, avvisi già mandati, richieste |
| `tg_client.py`, `ports.py` | l'unico modulo che importa Telethon, e l'interfaccia che il resto conosce |
| `tgctl.py` | comando per schede e canali, eseguito nel container |
| `health.py`, `config.py` | heartbeat a Gatus e avvisi di guasto; variabili d'ambiente e valori predefiniti |

- **Post in tempo reale:** si valutano subito. Quelli recuperati dopo un fermo si raccolgono e si avvisano insieme.
- **Controllo attivo:** a intervalli rilegge gli ultimi post di ogni canale, per ciò che gli aggiornamenti non hanno consegnato.
- **Scheda:** nome, prezzo massimo, gruppi di termini richiesti, esclusioni, canali. Vale solo per i post pubblicati dopo la sua
  creazione. Un post senza prezzo leggibile passa comunque: il filtro è largo per scelta.
- **Avvisi:** la stessa offerta si riconosce da ASIN, URL o prima riga e si riavvisa solo con un ribasso sufficiente. Oltre una
  soglia di post nello stesso giro parte un solo riepilogo, senza link. Un'offerta conta come avvisata solo se l'invio è riuscito.
- **Suonano anche in silenzioso** (livello `critical`, un suono solo): `homelab-infra:ADR-0059`. Su iOS Bark deve avere il permesso
  per gli avvisi critici.
- **Prova a vuoto** (`MODALITA_PROVA`): scrive nel log righe `PROVA` e non manda avvisi di offerta; quelli di guasto partono lo stesso.
- Soglie degli avvisi e intervallo del controllo attivo sono in `app/config.py`; heartbeat e controllo del silenzio in `app/main.py`; le
  pause tra avvisi in `app/health.py` e `app/service.py`, con l'età e l'attesa dei post recuperati; l'attesa di `tgctl` in `app/tgctl.py`.

## Perché è fatta così
Secondo l'ADR un bot normale non legge i canali di cui non è amministratore: serve un account membro. La scelta dell'account principale, i rischi
accettati e l'assenza di LLM sono in [0036](../decisions/0036-telegram-userbot-main-account.md). L'ADR parla di immagine
costruita sul server: oggi la costruisce la CI di questo repo e il server la scarica dal registro di Forgejo.

## Nuova versione
Il rilascio parte solo quando su `main` cambia `VERSIONE` (`.forgejo/workflows/rilascio.yml`): il workflow comune costruisce e pubblica
l'immagine e apre la PR di versione su `homelab-infra`, che cambia l'immagine in `homelab-infra:stacks/telegram/stack.yml`. Il
container cambia solo quando quella PR è unita e applicata. Il servizio di deploy chiede sempre Face ID, sia per questo repo sia per
lo stack `telegram` (`homelab-deploy:servizio/classi.py`).

## Se lo cambi
- **Tocca:** comandi di `tgctl` e campi della scheda sono descritti anche in `homelab-infra:claude/skills/telegram/SKILL.md`.
- **Tocca:** `/app/tgctl.py` e il nome del container sono scritti in `homelab-infra:stacks/telegram/config/tgctl`.
- **Tocca:** una variabile d'ambiente nuova va anche in `homelab-infra:stacks/telegram/compose.yml`: il container riceve solo quelle elencate là.
- **Tocca:** `CHIAVE_GATUS` in `app/health.py` corrisponde all'endpoint in `homelab-infra:ansible/roles/monitoring/templates/gatus.yaml.j2`.
- **Tocca:** gli avvisi usano le sorgenti `offerte` e `telegram-salute` del catalogo `notify_bark.json`, che si cambia in `homelab-infra`.
- **Non tocca:** unire una PR senza cambiare `VERSIONE` non pubblica immagini e non riavvia il container.
- **Non tocca:** il bot dei prezzi, che ha codice e dati propri in `homelab-infra`.

## Trappole
- **Una sola connessione per sessione.** `serve` e `login` prendono lo stesso lock; `tgctl` non si collega mai a Telegram e lascia le
  richieste nel database. A container fermo non funziona nessun comando; `canali` (senza `--salva`) e `prova` vogliono anche il servizio
  collegato, non in attesa per sessione o credenziali.
- **Sessione non valida o credenziali mancanti:** il processo avvisa e resta fermo di proposito, senza uscire. Il container risulta acceso
  ma non manda heartbeat. Il login lo fa solo Luca, a servizio fermo: i passi sono in testa a `homelab-infra:stacks/telegram/compose.yml`.
- **FloodWait:** il servizio aspetta e riprova, anche alla connessione. Uscire farebbe ripartire subito il container e peggiorerebbe il limite.
  Una richiesta di `tgctl` colpita dal limite invece fallisce e va rilanciata.
- **Telethon** ha la versione scritta due volte, in `Dockerfile` e in `ci/requirements.txt`: se divergono, i test provano un'altra versione.
- **`VERSIONE`** è ripetuta in `tests/test_notify_catalogo.py`: cambiarla senza il test fa fallire la CI.
- **Database senza migrazioni:** le tabelle si creano solo se mancano. Una colonna nuova non compare nei database esistenti.
- **`notify.py`** sa mandare anche email con un modulo `mailer` che in questo repo non c'è: qui funziona solo Bark.
- **`test_invarianti.py`** cerca le parole vietate nel testo di `app/*.py`, commenti compresi.
