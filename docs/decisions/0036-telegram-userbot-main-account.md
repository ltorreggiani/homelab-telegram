---
tipo: decisione
descrizione: un userbot in sola lettura sull'account principale di Luca legge i canali Telegram di offerte e avvisa su Bark
alias: [userbot, telethon, telegram, account principale, ban, limitazione dell'account, bot api, canali privati, offerte, senza LLM, RSSHub, userbot-telegram-account-principale]
tag: [notifiche, sicurezza, prezzi]
stato: sostituita in parte
data: 2026-12-13
sostituita_da: [homelab-infra:ADR-0055]
---
# 0036 — Avvisi dai canali Telegram con un userbot sull'account principale

Data: 2026-12-13. Codice in `repos/homelab-infra@e5861f2` (merge di `telegram-offerte` in `main`, **non ancora deployato né collaudato con un account reale**). Design: `repos/homelab-infra/docs/superpowers/specs/2026-12-13-telegram-offerte-design.md`; piano: `.../plans/2026-12-13-telegram-offerte.md`; lista di collaudo: `repos/homelab-infra/stacks/telegram/COLLAUDO.md`. Ricerca di partenza: `repos/claude-home/ricerche/reports/Notifiche filtrate canali Telegram offerte.md@2188f8d`.

## Contesto
Luca segue meno di 10 canali Telegram di offerte, in parte pubblici e in parte privati (a invito), e voleva un avviso **in tempo reale** solo quando un post riguarda un oggetto che gli interessa (di solito 1-5 oggetti seguiti, 10-15 nuovi in un anno), senza scorrere i canali. Le notifiche del server arrivano già sull'iPhone con Bark (`wiki:wikis/homelab/services/notifiche.md`) (0031, `wiki:wikis/homelab/decisions/0031-notifiche-bark.md`); gli avvisi di prezzo dei siti li dà il bot prezzi (`wiki:wikis/homelab/services/prezzi.md`) (0028 (`wiki:wikis/homelab/decisions/0028-bot-prezzi-anti-bot.md`)–0030 (`wiki:wikis/homelab/decisions/0030-amazon-fuori-keepa-a-mano.md`)), che non legge i canali.

Dalla ricerca: un bot Telegram normale (Bot API) riceve i post di un canale solo se ne è amministratore, quindi non può sorvegliare canali altrui; per i canali privati l'unica strada tecnica è un account **membro**, cioè un client MTProto con sessione utente (userbot).

## Decisione
- **Servizio a sé `telegram`**, separato dal bot prezzi (scelta di Luca: «deve essere un servizio a sé»): container Docker costruito sul server, database SQLite e file di ambiente propri, comando `tgctl` e skill `telegram`. Riusa solo `automations/jobs/notify.py` per parlare con Bark (gruppo `offerte`).
- **Userbot Telethon `1.46.0` sull'account principale di Luca**, in **sola lettura**: nessun invio, nessun ingresso o uscita dai canali, nessun «segna come letto»; **una sola connessione** per sessione (lock su file, `tgctl` non apre mai Telegram ma passa da una tabella di richieste che il servizio esegue). L'account principale (e non un secondario con SIM dedicata, come raccomandava la ricerca) è una **scelta di Luca**, presa dopo che gli sono stati spiegati i rischi; la sua motivazione non è stata registrata.
- **Cosa si segue**: «schede» in SQLite (nome, prezzo massimo, gruppi di termini da richiedere, esclusioni, canali), create a voce con Claude (`tgctl prova` → `tgctl nuova`), nessun deploy per cambiarle. Filtro largo (meglio un avviso di troppo che un'offerta persa), prezzo estratto dal testo, deduplica per ASIN / URL / titolo, un avviso per offerta, riepilogo oltre 5. Nessun LLM nel servizio.
- **Primo deploy in «prova a vuoto»** (`telegram_modalita_prova: true` in `vars.yml`): il servizio scrive nel log cosa avviserebbe e non manda avvisi di offerte, per tarare filtri e soglie su post reali; si spegne dopo il collaudo.
- **Guasti segnalati, non nascosti**: sessione non valida → avviso `critical` e il servizio si ferma (niente riavvii a ripetizione); FloodWait → si aspetta il tempo indicato; controllo attivo ogni 15 minuti per canale; avviso se nessun canale pubblica per 24 ore; heartbeat a Gatus (endpoint `telegram`, gruppo `servizi`).
- **Sessione**: equivale alla password dell'account. Sta solo in `/srv/appdata/telegram/session` (cartella 0700, utente di Luca), **fuori dai backup** restic, mai in Git, nell'immagine, nei log o negli avvisi.

## Conseguenze
- **Rischio accettato da Luca: limitazione o ban dell'account principale.** Telegram dichiara che gli account su client non ufficiali sono «sotto osservazione»; non esiste una regola che vieti la sola lettura né un tasso di ban misurato, solo segnalazioni aneddotiche (es. un logout da tutti i dispositivi con blocco del login di 24 ore per uno script di sola lettura). Un blocco o un logout colpirebbe anche l'app sul telefono e tutto ciò che c'è nell'account (chat, contatti, accessi con Telegram). Mitigazioni: sola lettura, una connessione, richieste poche (controllo attivo ogni 15 minuti, `--limit` di `tgctl prova` al massimo 500, minimo 5 minuti per la riconciliazione), nessun nuovo tentativo durante un FloodWait.
- **Zona grigia dei termini di Telegram**: le API Terms non autorizzano né vietano un uso personale in sola lettura; la policy «Content Licensing and AI Scraping» vieta l'uso dei dati per modelli AI, quindi il filtro resta a parole chiave, regex e prezzo, senza LLM.
- La sessione si **rifà a mano** (login con codice e 2FA sul server, con il servizio fermo) se viene revocata; Claude non deve mai fare il login né leggere la sessione.
- Costo di esercizio 0 €. Lavoro in più: collaudo con l'account vero (login, `catch_up`, canali privati e con contenuto protetto, riconnessione dopo un FloodWait, heartbeat da Gatus), elencato nel COLLAUDO.
- Rete: una regola UFW apre la porta di Gatus (8082/tcp) alla sottorete fissa dello stack `172.30.20.0/24`, perché il container raggiunga Gatus tramite `host.docker.internal`.
- Prima del login, al primo deploy, arrivano l'avviso `critical` «sessione non valida» e quello di Gatus «nessun segnale dal servizio Telegram»: previsti.
- Tre test già rossi sul commit di partenza (`stacks/gatus/tests::test_vars_reali` e `::test_alerting_con_chiave`, `stacks/hub/tests::test_vars_reali`) non sono stati toccati.

## Alternative scartate
- **Bot Telegram normale (Bot API)**: non legge i post di canali di cui non si è amministratori.
- **Userbot su un account secondario con SIM dedicata**: era la raccomandazione della ricerca (limita il danno di un ban); scartata da Luca, che ha scelto l'account principale.
- **Soluzioni già pronte** (Telescope, TelegramScout, keyword_alert_bot, telemirror): avvisano dentro Telegram, nessuna filtra per prezzo, e per i canali privati richiedono comunque una sessione utente affidata a codice altrui.
- **n8n con nodi MTProto della community**: nodi piccoli, un solo maintainer e sessione dentro codice di terzi; i trigger Telegram nativi di n8n, IFTTT, Make e Zapier usano un bot e non leggono canali altrui.
- **RSSHub / `t.me/s/<canale>` con filtro RSS**: solo canali pubblici e 5-15 minuti di ritardo; resta il **piano B** se l'account venisse limitato (da attivare senza `TELEGRAM_SESSION`).
- **Servizi commerciali di monitoraggio** (Brand24, Mentionlytics, TGStat e simili): costo sproporzionato e nessuna copertura dei canali privati.
- **Alert di prezzo** (Keepa, Trovaprezzi): utili per oggetti già noti (0030, `wiki:wikis/homelab/decisions/0030-amazon-fuori-keepa-a-mano.md`), non per scoprire offerte o errori di prezzo che esistono solo nel canale.
- **Integrare nel bot prezzi**: scartato da Luca, che vuole un servizio separato.
- **Servizio systemd sull'host** (invece del container) e **regole in un YAML nel repo** (un deploy per ogni oggetto): scartati in favore del container con regole in SQLite gestite a voce.
