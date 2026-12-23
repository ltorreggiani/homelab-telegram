# tests: la suite del servizio

Contiene: i test, con un client Telegram finto: nessuna rete e nessun account.
Attenzione: `test_notify_catalogo.py` contiene il valore atteso di `VERSIONE`: a ogni rilascio si aggiorna anche lì.
Controllo: `uv run --no-project --python 3.13 --with-requirements ci/requirements.txt python -m pytest -q`
