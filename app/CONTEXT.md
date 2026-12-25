# app: i moduli del servizio

Contiene: il servizio, l'adattatore di Telegram e il comando `tgctl`.
Scheda: `docs/reference/app.md`
Legge: variabili d'ambiente, canali Telegram, database in `/data` · Produce: avvisi, heartbeat, righe di prova nel log
Attenzione: ogni file messo qui finisce nell'immagine, salvo ciò che `.dockerignore` esclude.
Attenzione: solo `tg_client.py` importa Telethon e nessun modulo deve scrivere su Telegram. `tests/test_invarianti.py` blocca le chiamate di
scrittura più comuni, non tutte.
Controllo: `uv run --no-project --python 3.13 --with-requirements ci/requirements.txt python -m pytest -q`
