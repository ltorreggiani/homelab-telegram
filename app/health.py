"""Salute del servizio: heartbeat a Gatus e avvisi di guasto (solo stdlib).

`heartbeat` è asincrona e fa la POST bloccante in un thread che non tocca lo Store; tutti gli altri metodi sono
sincroni e girano sul thread dell'event loop, dove vivono lo Store e `notify`.
"""

import asyncio
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta

from config import Config
from pipeline import Notify
from store import Store

CHIAVE_GATUS = "servizi_telegram"  # endpoint esterno `telegram` del gruppo `servizi` in gatus.yaml.j2
TIMEOUT_GATUS = 5.0
PAUSA_SILENZIO = timedelta(hours=24)  # al massimo un avviso di silenzio ogni tanto
META_SILENZIO = "silenzio_avvisato"
META_SESSIONE = "sessione"


def post_gatus(url: str, token: str | None, timeout: float) -> None:
    """POST vuota con `Authorization: Bearer` (stesso formato di `stacks/gatus/push.py`); solleva se fallisce."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    req = urllib.request.Request(url, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout):
        pass


class Health:
    def __init__(self, store: Store, notify: Notify, cfg: Config, clock: Callable[[], datetime],
                 post: Callable[[str, str | None, float], None] = post_gatus):
        self.store = store
        self.notify = notify
        self.cfg = cfg
        self.clock = clock
        self.post = post

    async def heartbeat(self, connected: bool) -> None:
        """Dice a Gatus se il servizio è connesso a Telegram. Non solleva mai: un errore finisce su stderr."""
        if not self.cfg.gatus_url:
            return
        query = {"success": "true" if connected else "false"}
        if not connected:
            query["error"] = "non connesso a Telegram"
        url = f"{self.cfg.gatus_url.rstrip('/')}/api/v1/endpoints/{CHIAVE_GATUS}/external?{urllib.parse.urlencode(query)}"
        try:
            await asyncio.to_thread(self.post, url, self.cfg.gatus_token, TIMEOUT_GATUS)
        except Exception as e:  # Gatus giù, token sbagliato, timeout: il servizio non si ferma per questo
            print(f"heartbeat a Gatus fallito: {type(e).__name__}: {e}", file=sys.stderr)

    def _avvisa(self, titolo: str, corpo: str, level: str) -> bool:
        try:
            return bool(self.notify(titolo, corpo, source="telegram-salute", level=level))
        except Exception as e:  # notify non dovrebbe sollevare; se lo fa, l'avviso conta come non consegnato
            print(f"notify ha sollevato {type(e).__name__}: {e}", file=sys.stderr)
            return False

    def check_silence(self) -> None:
        """Avvisa (`active`) se nessun canale è stato visto negli ultimi `cfg.silenzio`; al massimo uno ogni 24 ore.

        Senza canali seguiti o senza alcun post mai visto non avvisa: non c'è ancora un silenzio da misurare.
        """
        now = self.clock()
        visti = [t for c in self.store.list_canali() if (t := self.store.last_seen_at(c.id)) is not None]
        if not visti or any(now - t < self.cfg.silenzio for t in visti):
            return
        precedente = self.store.get_meta(META_SILENZIO)
        if precedente is not None and now - datetime.fromisoformat(precedente) < PAUSA_SILENZIO:
            return
        ore = round(self.cfg.silenzio.total_seconds() / 3600)
        if self._avvisa("Telegram: canali in silenzio", f"Nessun post da {ore} ore su nessun canale seguito.", "active"):
            self.store.set_meta(META_SILENZIO, now.isoformat())

    def flood(self, seconds: int) -> None:
        """Scrive sempre il FloodWait su stderr (`docker logs`); avvisa (`timeSensitive`) solo se supera
        `cfg.flood_alert_s`: Telegram sta guardando l'account."""
        print(f"telegram: FloodWait di {seconds} s", file=sys.stderr, flush=True)
        if seconds <= self.cfg.flood_alert_s:
            return
        self._avvisa("Telegram: FloodWait", f"Telegram chiede di aspettare {seconds} s ({seconds // 60} minuti).",
                     "timeSensitive")

    def session_invalid(self) -> None:
        """Sessione revocata: avviso `timeSensitive` e meta `sessione=revocata`."""
        self.store.set_meta(META_SESSIONE, "revocata")
        self._avvisa("Telegram: sessione non valida", "La sessione è stata revocata: rifare `login`.", "timeSensitive")

    def credentials_missing(self) -> None:
        self._avvisa("Telegram: credenziali mancanti", "api_id/api_hash mancanti nel vault.", "timeSensitive")

    async def park(self) -> None:
        """Dorme per sempre senza uscire: sotto `restart` un'uscita farebbe altri login falliti."""
        await asyncio.Event().wait()
