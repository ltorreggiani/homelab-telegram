# Servizio telegram (offerte dai canali). Contesto di build preparato da Ansible in /srv/stacks/telegram/build:
# Dockerfile, app/ (stacks/telegram/app/*.py) e notify.py (automations/jobs/notify.py, copiato, non duplicato nel repo).
# L'immagine non contiene test, sessioni né segreti: la sessione sta nel volume /data, i segreti arrivano dal .env.
# Immagine base con tag + digest da images.telegram_base in vars.yml (passata da compose come build arg).
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# Telethon pinnato: tra versioni minori cambia i nomi dei tipi
RUN pip install --no-cache-dir telethon==1.46.0

COPY app/ /app/
COPY notify.py /app/
WORKDIR /app
ENV PYTHONUNBUFFERED=1

ENTRYPOINT ["python", "/app/main.py"]
CMD ["serve"]
