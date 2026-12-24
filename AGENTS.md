# homelab-telegram

Servizio che legge i canali Telegram di offerte con l'account di Luca e avvisa su Bark quando un post interessa.
Le regole comuni sono in `AGENTS.md` del hub (`../../AGENTS.md`): se non le hai lette, fallo ora.

## Cercare
- Valore attuale o file già noto: apri il codice.
- Tutto il resto: `wh cerca <2-4 parole chiave>`. Cerca qui, poi nella wiki globale, poi negli altri repo.
- Se `wh` manca: `docs/_index.md` per questo repo, `../../docs/_index.md` per la wiki globale.
- `<repo>:<percorso>` è un file di `../<repo>/`; con `wiki` è un file del hub, `../../`.
- Pagina sbagliata o mancante: `wh lacuna "<che cosa>"`. A fine task: skill `wiki-aggiorna`.

## Dove andare
| Se devi | Apri |
|---|---|
| cambiare stack, segreti o rete | `homelab-infra:stacks/telegram/stack.yml` |

## Regole di questo repo
- `notify.py` e `notify_bark.json` sono copie di quelli in `homelab-infra:automations/jobs/notify.py` e
  `homelab-infra:automations/jobs/notify_bark.json`: si cambiano là e si copiano con `homelab-infra:scripts/notifiche.py`
  (`sync-telegram`), mai a mano qui.
- Il servizio legge soltanto: niente messaggi, ingressi, uscite o «segna come letto» su Telegram.
- La sessione equivale alla password dell'account di Luca: non leggerla, non cercarla e non fare il login. Per provare il codice
  bastano i test, che usano un client finto; non avviare l'app.
- Unire una PR non rilascia nulla, salvo che cambi `VERSIONE`: in quel caso parte il rilascio.

## Verifica
Da Linux o WSL, dalla radice del repo (`app/tg_client.py` usa `fcntl`, che su Windows manca):
- `uv run --no-project --python 3.13 --with-requirements ci/requirements.txt python -m pytest -q`
