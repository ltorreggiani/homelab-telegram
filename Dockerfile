# Servizio telegram (offerte dai canali): app/ sono i moduli del servizio, notify.py gli avvisi Bark.
# L'immagine non contiene test, sessioni né segreti: la sessione sta nel volume /data, i segreti arrivano dal .env.
# Base fissata per digest (python 3.13 slim, Debian trixie).
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534

# Telethon pinnato: tra versioni minori cambia i nomi dei tipi
RUN pip install --no-cache-dir telethon==1.46.0

COPY app/ /app/
COPY notify.py /app/
COPY notify_bark.json /app/
WORKDIR /app
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["python", "/app/main.py"]
CMD ["serve"]
