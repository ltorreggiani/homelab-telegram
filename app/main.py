"""Avvio del servizio telegram: `serve` (il servizio) e `login` (interattivo, solo a servizio fermo).

`serve` è separata dalla riga di comando e riceve porta, Store e notify già pronti, così si prova con la porta
finta. Telethon (`tg_client`) e `notify` si importano solo quando servono davvero.
"""

import argparse
import asyncio
import functools
import logging
import os
import sys
from datetime import datetime, timezone

from config import Config
from health import META_SESSIONE, Health
from pipeline import Notify
from ports import FloodWait, SessionInvalid, TgPort
from service import Service
from store import Store

HEARTBEAT_S = 60  # heartbeat a Gatus ogni minuto
SILENZIO_S = 3600  # controllo del silenzio dei canali ogni ora
PAUSA_RICHIESTE_S = 1  # coda di tgctl vuota: si riguarda dopo un secondo
USCITA_SESSIONE_OCCUPATA = 3


def _adesso() -> datetime:
    return datetime.now(timezone.utc)


async def _protetto(nome: str, ciclo, health: Health, sleep) -> None:
    """Esegue un ciclo; un FloodWait si segnala, si aspetta e si riparte. Ogni altro guasto si scrive e si rilancia."""
    while True:
        try:
            await ciclo()
        except FloodWait as e:
            health.flood(e.seconds)
            await sleep(e.seconds)
            continue
        except SessionInvalid:
            raise
        except Exception as e:
            print(f"telegram: «{nome}» si è fermato: {type(e).__name__}: {e}", file=sys.stderr)
            raise
        messaggio = f"«{nome}» è terminato: connessione a Telegram chiusa"
        print(f"telegram: {messaggio}", file=sys.stderr)
        raise RuntimeError(messaggio)


async def serve(cfg: Config, port: TgPort, store: Store, notify: Notify, clock=_adesso, sleep=asyncio.sleep,
                health: Health | None = None) -> None:
    """Il servizio. Senza credenziali o con la sessione non valida avvisa e resta fermo (`park`), senza uscire.

    Un FloodWait alla connessione si segnala, si aspetta il tempo indicato e si riprova, senza un tetto di tentativi:
    uscire farebbe ripartire subito il container, che si riconnetterebbe in pieno flood (Telethon ricorda i FloodWait
    solo in memoria). Un FloodWait in un ciclo si segnala, si aspetta e il ciclo riparte. Un guasto di un ciclo (diverso
    da FloodWait e sessione non valida) o un altro errore alla connessione fermano tutto e si rilanciano: il container
    riparte.
    """
    health = health or Health(store, notify, cfg, clock)
    if cfg.api_id is None or cfg.api_hash is None:
        print("telegram: credenziali mancanti (TG_API_ID/TG_API_HASH), servizio in attesa", file=sys.stderr)
        health.credentials_missing()
        await health.park()
        return
    service = Service(port, store, notify, cfg, clock, sleep=sleep)
    port.on_post(service.handle_post)  # prima della connessione: anche i post recuperati con catch_up passano di qui
    while True:  # FloodWait alla connessione: si aspetta e si riprova, senza tetto (mai uscire: vedi sopra)
        try:
            await port.connect()
            break
        except SessionInvalid as e:
            await _sessione_non_valida(health, port, e)
            return
        except FloodWait as e:
            health.flood(e.seconds)
            await sleep(e.seconds)
    store.set_meta("connesso_alle", clock().isoformat())
    store.set_meta(META_SESSIONE, "ok")

    async def ascolto():
        await port.run_forever()

    async def controllo():
        while True:  # prima l'attesa: all'avvio i post persi li recupera catch_up
            await sleep(cfg.reconcile_every.total_seconds())
            await service.reconcile_once()

    async def richieste():
        while True:
            if not await service.serve_request_once():
                await sleep(PAUSA_RICHIESTE_S)

    async def battito():
        while True:
            await health.heartbeat(port.is_connected())
            await sleep(HEARTBEAT_S)

    async def silenzio():
        while True:
            await sleep(SILENZIO_S)
            health.check_silence()

    revocata = None
    try:
        async with asyncio.TaskGroup() as tg:
            for nome, ciclo in (("ascolto", ascolto), ("controllo attivo", controllo), ("richieste", richieste),
                                ("heartbeat", battito), ("silenzio", silenzio),
                                ("post recuperati", service.ciclo_recuperati)):
                tg.create_task(_protetto(nome, ciclo, health, sleep))
    except* SessionInvalid as gruppo:
        revocata = gruppo.exceptions[0]  # gli altri cicli sono già stati cancellati: nessun'altra richiesta
    finally:
        if revocata is None:  # arresto (SIGINT da docker stop) o guasto: la connessione si chiude pulita
            service.svuota_recuperati()  # recuperati arrivati prima che il loro ciclo partisse
            await _disconnetti(port)
    if revocata is not None:
        await _sessione_non_valida(health, port, revocata)


async def _disconnetti(port: TgPort) -> None:
    """Chiude la connessione; un errore si scrive su stderr e non nasconde quello che ha portato qui."""
    try:
        await port.disconnect()
    except Exception as errore:
        print(f"telegram: disconnessione fallita: {type(errore).__name__}: {errore}", file=sys.stderr)


async def _sessione_non_valida(health: Health, port: TgPort, e: BaseException) -> None:
    """Avviso critical e attesa per sempre, ma prima si chiude la connessione: fermi non si resta collegati."""
    print(f"telegram: sessione non valida ({e}): rifare login; servizio in attesa", file=sys.stderr)
    await _disconnetti(port)
    health.session_invalid()
    await health.park()


def build_notify() -> Notify:
    import notify  # copiato accanto a main.py nell'immagine

    return functools.partial(notify.notify, env=os.environ)


def build_port(cfg: Config) -> TgPort:
    import tg_client

    return tg_client.TelethonPort(cfg.api_id, cfg.api_hash, cfg.data_dir / "session" / "telegram")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="telegram", description="Servizio telegram: offerte dai canali.")
    parser.add_argument("comando", choices=["serve", "login"])
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    try:
        cfg = Config.from_env(os.environ)
    except ValueError as e:
        print(f"configurazione non valida: {e}", file=sys.stderr)
        return 2
    import tg_client  # il lock della sessione sta accanto al client che la usa

    try:
        with tg_client.session_lock(cfg.data_dir / "session"):
            return _login(cfg, tg_client) if args.comando == "login" else _serve(cfg)
    except tg_client.SessionBusy:
        print("La sessione Telegram è già in uso da un altro processo (servizio avviato o login in corso): "
              "un secondo client con la stessa sessione non è ammesso. Fermare il servizio prima del login.",
              file=sys.stderr)
        return USCITA_SESSIONE_OCCUPATA


def _login(cfg: Config, tg_client) -> int:
    if cfg.api_id is None or cfg.api_hash is None:
        print("credenziali mancanti: TG_API_ID e TG_API_HASH vanno impostati nel vault", file=sys.stderr)
        return 2
    asyncio.run(tg_client.login(cfg))
    return 0


def _serve(cfg: Config) -> int:
    store = Store(cfg.data_dir / "telegram.db")
    try:
        asyncio.run(serve(cfg, build_port(cfg), store, build_notify()))
    except KeyboardInterrupt:  # SIGINT (docker stop, stop_signal in compose.yml): cicli cancellati, client chiuso
        print("telegram: arresto richiesto, servizio fermato", file=sys.stderr)
        return 0
    except Exception as e:
        print(f"telegram: servizio fermato: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
