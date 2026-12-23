# ci: dipendenze dei controlli

Contiene: le versioni dei pacchetti Python, con impronta, che la CI installa per i test.
Attenzione: la versione di Telethon è ripetuta nel `Dockerfile`: si cambiano insieme.
Controllo: `uv run --no-project --python 3.13 --with-requirements ci/requirements.txt python -m pytest -q`
