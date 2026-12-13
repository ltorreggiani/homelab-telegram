"""Nucleo del servizio telegram: post in tempo reale, controllo attivo dei canali, richieste di tgctl (solo stdlib).

Tutto gira nel thread dell'event loop (lo Store SQLite non si condivide tra thread) e c'è una sola connessione
Telegram, quella della porta: `tgctl` non la apre mai, passa dalla tabella `richieste`.
"""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from config import LIMITE_PROVA, Config
from pipeline import GRUPPO, LIVELLO, Notify, deliver, evaluate, would_match
from ports import FloodWait, SessionInvalid, TgPort
from post import Post
from scheda import scheda_from_json
from store import Canale, Store

_PAUSA_PERSI = timedelta(days=1)  # al massimo un avviso «update persi» al giorno per canale
ETA_RECUPERATO = timedelta(minutes=2)  # un post più vecchio di così è recuperato dopo un fermo, non in tempo reale
QUIETE_S = 10.0  # i post recuperati si avvisano insieme dopo tanti secondi senza altri recuperati


class Service:
    def __init__(self, port: TgPort, store: Store, notify: Notify, cfg: Config, clock: Callable[[], datetime],
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 eta_recuperato: timedelta = ETA_RECUPERATO, quiete_s: float = QUIETE_S):
        self.port = port
        self.store = store
        self.notify = notify
        self.cfg = cfg
        self.clock = clock
        self.sleep = sleep
        self.eta_recuperato = eta_recuperato
        self.quiete_s = quiete_s
        self.stampati_in_prova: set[tuple[int, str]] = set()  # (scheda, chiave) già scritti nel log della prova
        # post recuperati in attesa del giro comune, per (canale, id): una modifica sostituisce la versione vecchia
        self._recuperati: dict[tuple[int, int], Post] = {}
        self._arrivato = asyncio.Event()

    async def handle_post(self, p: Post) -> None:
        """Post nuovo o modificato: ignora i canali non seguiti, poi decide e avvisa.

        Un post recente (live) si decide e si avvisa subito. Uno più vecchio di `eta_recuperato` arriva da catch_up
        dopo un fermo: va nel buffer e si avvisa insieme agli altri recuperati in `ciclo_recuperati`, così oltre
        `cfg.riepilogo_oltre` arriva un solo riepilogo invece di una raffica. In entrambi i casi l'id letto e la data
        dell'ultimo post si aggiornano subito: il controllo attivo non li conta come «update persi».
        """
        if p.channel_id not in {c.id for c in self.store.list_canali()}:
            return
        now = self.clock()
        if now - p.date > self.eta_recuperato:
            self._recuperati[(p.channel_id, p.msg_id)] = p
            self._arrivato.set()
        else:
            matches = evaluate(p, self.store, now, self.cfg)
            deliver([(p, matches)] if matches else [], self.store, self.notify, now, self.cfg, self.stampati_in_prova)
        if p.edited:
            self.store.touch_seen(p.channel_id, p.date)  # una modifica non fa avanzare l'id letto
        else:
            self.store.set_last_msg_id(p.channel_id, p.msg_id, p.date)  # `last_seen_at` = data dell'ultimo post

    async def ciclo_recuperati(self) -> None:
        """Avvisa i post recuperati tutti insieme dopo `quiete_s` secondi senza altri recuperati; non termina mai.

        Alla cancellazione (arresto del servizio) svuota comunque il buffer, così nessun post in attesa si perde.
        """
        try:
            while True:
                await self._arrivato.wait()
                while self._arrivato.is_set():  # ogni recuperato arrivato durante la quiete la fa ripartire
                    self._arrivato.clear()
                    await self.sleep(self.quiete_s)
                self.svuota_recuperati()
        finally:
            self.svuota_recuperati()

    def svuota_recuperati(self) -> None:
        """Un unico blocco senza `await`: `evaluate` su tutto il buffer e un solo `deliver` (riepilogo oltre 5).

        Nessun update live né controllo attivo si inserisce tra `evaluate` e `deliver`: niente doppi avvisi. Un errore
        su un post o nella consegna si scrive su stderr e non ferma il servizio (i post restano rileggibili dal
        controllo attivo, finché più recenti di `cfg.max_age`).
        """
        if not self._recuperati:
            return
        posts, self._recuperati = list(self._recuperati.values()), {}
        now = self.clock()
        batch = []
        for p in posts:
            try:
                matches = evaluate(p, self.store, now, self.cfg)
            except Exception as e:
                print(f"post recuperato {p.msg_id} di «{p.channel_name}» non valutato: {type(e).__name__}: {e}",
                      file=sys.stderr)
                continue
            if matches:
                batch.append((p, matches))
        try:
            deliver(batch, self.store, self.notify, now, self.cfg, self.stampati_in_prova)
        except Exception as e:
            print(f"avviso dei post recuperati fallito: {type(e).__name__}: {e}", file=sys.stderr)

    async def reconcile_once(self) -> None:
        """Controllo attivo: rilegge gli ultimi post di ogni canale seguito e li passa dalla pipeline.

        Prima tutte le letture (le attese), poi un unico blocco senza `await`: nessun update live si inserisce
        tra `evaluate` e `deliver`, quindi la stessa offerta non viene avvisata due volte.
        Un canale che fallisce viene saltato e registrato su stderr. Un FloodWait o una sessione non valida invece
        fermano le letture (altre richieste durante un FloodWait peggiorano i limiti dell'account): i post già letti
        passano comunque dalla pipeline, poi l'eccezione si rilancia a chi gestisce l'attesa o la sessione.
        """
        letti = []
        interrotto: Exception | None = None
        for canale in self.store.list_canali():
            try:
                letti.append((canale, await self.port.recent(canale.id, self.cfg.reconcile_limit)))
            except (FloodWait, SessionInvalid) as e:
                self._errore_canale(canale, e)
                interrotto = e
                break
            except Exception as e:
                self._errore_canale(canale, e)
        now = self.clock()
        batch = []
        for canale, posts in letti:
            try:
                posts = sorted(posts, key=lambda p: p.msg_id)
                try:
                    self._conta_persi(canale, posts, now)
                except Exception as e:  # un conteggio guasto non deve togliere gli avvisi del canale
                    self._errore_canale(canale, e)
                for p in posts:
                    matches = evaluate(p, self.store, now, self.cfg)
                    if matches:
                        batch.append((p, matches))
                if posts:
                    self.store.set_last_msg_id(canale.id, posts[-1].msg_id, posts[-1].date)
            except Exception as e:
                self._errore_canale(canale, e)
        deliver(batch, self.store, self.notify, now, self.cfg, self.stampati_in_prova)
        if interrotto is not None:
            raise interrotto

    @staticmethod
    def _errore_canale(canale: Canale, e: Exception) -> None:
        print(f"controllo di «{canale.nome}» fallito: {type(e).__name__}: {e}", file=sys.stderr)

    def _conta_persi(self, canale: Canale, posts: list[Post], now: datetime) -> None:
        """Post con id oltre l'ultimo letto che gli update non avevano consegnato; avviso al massimo uno al giorno."""
        ultimo = self.store.last_msg_id(canale.id)  # letto dopo le attese: gli update live possono averlo alzato
        if ultimo is None:
            return
        persi = [p for p in posts if p.msg_id > ultimo]
        if not persi:
            return
        chiave = f"persi:{canale.id}"
        precedente = self.store.get_meta(chiave)
        if precedente is not None and now - datetime.fromisoformat(precedente) < _PAUSA_PERSI:
            return
        corpo = f"{len(persi)} post non arrivati in tempo reale, recuperati dal controllo attivo."
        try:
            consegnato = self.notify(f"Telegram: update persi su {canale.nome}", corpo, level=LIVELLO, group=GRUPPO)
        except Exception as e:
            print(f"notify ha sollevato {type(e).__name__}: {e}", file=sys.stderr)
            return
        if consegnato:
            self.store.set_meta(chiave, now.isoformat())

    async def serve_request_once(self) -> bool:
        """Esegue la prima richiesta di tgctl in coda; vero se ha servito qualcosa.

        FloodWait e sessione non valida: risposta d'errore scritta, poi l'eccezione si rilancia.
        """
        richiesta = self.store.next_richiesta()
        if richiesta is None:
            return False
        id, tipo, payload = richiesta
        try:
            if tipo == "canali":
                risposta = await self._canali()
            elif tipo == "prova":
                risposta = await self._prova(payload)
            else:
                raise ValueError(f"richiesta sconosciuta: {tipo}")
        except Exception as e:
            self.store.rispondi(id, errore=f"{type(e).__name__}: {e}")  # prima la risposta: tgctl non resta appeso
            if isinstance(e, (FloodWait, SessionInvalid)):
                raise
        else:
            self.store.rispondi(id, risposta)
        return True

    async def _canali(self) -> dict:
        dialoghi = await self.port.dialogs()
        return {"canali": [{"id": c.id, "nome": c.nome, "username": c.username, "privato": c.privato}
                           for c in dialoghi],
                "seguiti": [c.id for c in self.store.list_canali()]}

    async def _prova(self, payload: dict) -> dict:
        """Quali post la scheda avviserebbe, senza `creata`, età né deduplica e senza scrivere nulla.

        Un canale che non si legge finisce in `errori` e la prova continua con gli altri; un FloodWait o una sessione
        non valida invece si rilanciano (nessun'altra lettura durante un FloodWait).
        """
        scheda = scheda_from_json(payload["scheda"])
        limit = payload["limit"]
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError('"limit" deve essere un intero positivo')
        if limit > LIMITE_PROVA:
            raise ValueError(f'"limit" massimo {LIMITE_PROVA}')
        match, letti, errori = [], 0, []
        for canale in self.store.list_canali():
            if scheda.canali is not None and canale.id not in scheda.canali:
                continue
            try:
                posts = await self.port.recent(canale.id, limit)
            except (FloodWait, SessionInvalid):
                raise
            except Exception as e:
                self._errore_canale(canale, e)
                errori.append({"canale": canale.nome, "errore": f"{type(e).__name__}: {e}"})
                continue
            for p in posts:
                letti += 1
                ok, prezzo = would_match(scheda, p)
                if ok:
                    match.append({"canale": canale.nome, "msg_id": p.msg_id,
                                  "prezzo": None if prezzo is None else format(prezzo, "f"),
                                  "testo": p.text[:self.cfg.body_chars]})
        return {"match": match, "letti": letti, "errori": errori}
