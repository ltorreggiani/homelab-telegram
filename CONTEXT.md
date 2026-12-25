# radice: il servizio telegram

Contiene: il codice del servizio, il Dockerfile, la copia del modulo degli avvisi, i test e la documentazione.
Scheda: `docs/reference/app.md`
Legge: i canali Telegram scelti da Luca · Produce: avvisi Bark e l'immagine del servizio
Attenzione: `notify.py` e `notify_bark.json` sono copie di `homelab-infra`: non si modificano qui.
Attenzione: cambiare `VERSIONE` su `main` fa partire il rilascio.
Controllo: `uv run --no-project --python 3.13 --with-requirements ci/requirements.txt python -m pytest -q`
