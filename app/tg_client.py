"""Adattatore Telethon (1.46.0): l'unico modulo che importa Telethon. Implementa `TgPort` e **legge soltanto**.

La sessione vive in una cartella 0700 con i file 0600 e la protegge un lock (`session_lock`): un secondo client con la
stessa sessione (servizio già avviato, login in corso) viene rifiutato prima di toccarla.
"""

import contextlib
import fcntl
import getpass
import os
import sys
from collections.abc import Awaitable, Callable, Iterator
from datetime import timezone
from pathlib import Path

from ports import FloodWait, SessionInvalid
from post import Post
from store import Canale
from telethon import TelegramClient, errors, events, types, utils

# Errori che vogliono dire «sessione da rifare»: tutta la famiglia 401 (chiave non registrata o non valida, sessione
# revocata o scaduta, account disattivato, 2FA richiesta fuori dal login interattivo) più la chiave duplicata.
_SESSIONE_NON_VALIDA = (errors.UnauthorizedError, errors.AuthKeyDuplicatedError)


class SessionBusy(Exception):
    """La sessione è già usata da un altro processo: un secondo client non è ammesso."""


def _proteggi(cartella: Path) -> None:
    """Cartella 0700 e file 0600; se chmod non è permesso si va avanti (best effort)."""
    with contextlib.suppress(OSError):
        os.chmod(cartella, 0o700)
    with contextlib.suppress(OSError):
        for f in cartella.iterdir():
            if f.is_file():
                with contextlib.suppress(OSError):
                    os.chmod(f, 0o600)


@contextlib.contextmanager
def session_lock(cartella: Path) -> Iterator[None]:
    """Lock esclusivo non bloccante (`flock`) su `<cartella>/.lock`; `SessionBusy` se lo tiene già un altro."""
    cartella.mkdir(mode=0o700, parents=True, exist_ok=True)
    _proteggi(cartella)
    fd = os.open(cartella / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SessionBusy(f"sessione in uso: {cartella}") from None
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _urls(msg) -> tuple[str, ...]:
    """URL dalle entità (visibili e nascosti dietro un testo) e dai bottoni inline, senza doppioni."""
    trovati = []
    for entita, testo in msg.get_entities_text() or []:
        if isinstance(entita, types.MessageEntityTextUrl):
            trovati.append(entita.url)
        elif isinstance(entita, types.MessageEntityUrl):
            trovati.append(testo)
    righe = msg.buttons
    if righe is not None:
        trovati += [b.url for riga in righe for b in riga if getattr(b, "url", None)]
    elif isinstance(msg.reply_markup, types.ReplyInlineMarkup):
        # `buttons` è None se Telethon non conosce la chat: si leggono i bottoni grezzi (layout 1.46: il tipo del
        # bottone sta in `.type`, quello con l'URL è InlineButtonTypeUrl)
        trovati += [b.type.url for riga in msg.reply_markup.rows for b in riga.buttons
                    if isinstance(getattr(b, "type", None), types.InlineButtonTypeUrl)]
    return tuple(dict.fromkeys(u for u in trovati if u))


def _post_di_canale(msg) -> bool:
    """Vero solo per un post di canale; nessuna richiesta a Telegram.

    Serve la classe vera: un messaggio di servizio (post fissato…) o vuoto ha anch'esso `post`, ma non è un post.
    """
    return isinstance(msg, types.Message) and isinstance(msg.peer_id, types.PeerChannel) and bool(msg.post)


def post_from_message(msg, chat, edited: bool = False) -> Post | None:
    """Converte un messaggio Telethon in `Post`; `None` se non è un post di canale (privati, gruppi, supergruppi,
    messaggi di servizio o vuoti).

    La data è quella originale del post (UTC con fuso) anche per le modifiche; un post senza testo né URL
    (foto muta, sondaggio) diventa un `Post` con testo vuoto.
    """
    if not _post_di_canale(msg):
        return None
    channel_id = utils.get_peer_id(msg.peer_id)
    data = msg.date if msg.date.tzinfo is not None else msg.date.replace(tzinfo=timezone.utc)
    return Post(
        channel_id=channel_id,
        channel_name=getattr(chat, "title", None) or str(channel_id),
        channel_username=getattr(chat, "username", None),
        msg_id=msg.id,
        date=data.astimezone(timezone.utc),
        text=msg.raw_text or "",
        urls=_urls(msg),
        edited=edited,
    )


@contextlib.contextmanager
def _traduci() -> Iterator[None]:
    """Errori di Telethon → eccezioni della porta (`FloodWait`, `SessionInvalid`)."""
    try:
        yield
    except errors.FloodWaitError as e:
        raise FloodWait(e.seconds) from None
    except _SESSIONE_NON_VALIDA as e:
        raise SessionInvalid(f"{type(e).__name__}: {e}") from None


class TelethonPort:
    """`TgPort` reale. Il client nasce in `connect`, così costruire la porta non tocca la sessione."""

    def __init__(self, api_id: int, api_hash: str, session: Path):
        self.api_id = api_id
        self.api_hash = api_hash
        self.session = session
        self.client = None
        self._handler: Callable[[Post], Awaitable[None]] | None = None

    def on_post(self, handler: Callable[[Post], Awaitable[None]]) -> None:
        self._handler = handler

    async def connect(self) -> None:
        """Connette e verifica la sessione con una richiesta vera (`get_me`).

        Solo gli errori di sessione diventano `SessionInvalid`; un FloodWait diventa `FloodWait`, ogni altro errore
        (rete, errore 500) si propaga così com'è. Se fallisce, la connessione si chiude prima di sollevare.
        Un nuovo tentativo riusa lo stesso client: mai due client per la stessa sessione.
        """
        if self.client is None:
            # flood_sleep_threshold=0: nessuna attesa silenziosa, ogni FloodWait arriva al servizio che lo segnala
            self.client = TelegramClient(str(self.session), self.api_id, self.api_hash,
                                         catch_up=True, sequential_updates=True, flood_sleep_threshold=0)
            # tutti i post nuovi e modificati, senza `chats`: il filtro sui canali seguiti è in Service.handle_post
            self.client.add_event_handler(self._nuovo, events.NewMessage())
            self.client.add_event_handler(self._modificato, events.MessageEdited())
        try:
            with _traduci():
                await self.client.connect()
                # non is_user_authorized: rende False per qualunque errore RPC, anche un FloodWait o un 500
                me = await self.client.get_me()  # None solo se la sessione non è autorizzata
            if me is None:
                raise SessionInvalid("sessione non autorizzata: rifare login")
        except BaseException:
            with contextlib.suppress(Exception):  # l'errore che conta è quello originale
                await self.disconnect()
            raise
        finally:
            _proteggi(self.session.parent)

    def is_connected(self) -> bool:
        return self.client is not None and bool(self.client.is_connected())

    async def disconnect(self) -> None:
        if self.client is not None:
            await self.client.disconnect()

    async def _inoltra(self, event, edited: bool) -> None:
        """Inoltra al servizio i soli post di canale.

        Prima il filtro, senza rete: privati e gruppi escono subito, senza chiedere la chat (`get_chat` può fare
        richieste a Telegram sull'account). La chat arrivata con l'update basta; la si chiede solo se manca.
        """
        if self._handler is None or not _post_di_canale(event.message):
            return
        chat = getattr(event, "chat", None)
        if chat is None:
            try:
                chat = await event.get_chat()
            except Exception:  # la chat serve solo per nome e username: senza, il post vale lo stesso
                chat = None
        p = post_from_message(event.message, chat, edited)
        if p is not None:
            await self._handler(p)

    async def _nuovo(self, event) -> None:
        await self._inoltra(event, False)

    async def _modificato(self, event) -> None:
        await self._inoltra(event, True)

    async def recent(self, channel_id: int, limit: int) -> list[Post]:
        posts = []
        with _traduci():
            async for msg in self.client.iter_messages(channel_id, limit=limit):
                if (p := post_from_message(msg, msg.chat)) is not None:
                    posts.append(p)
        return posts

    async def dialogs(self) -> list[Canale]:
        """Solo i canali (non i gruppi): sono gli unici che pubblicano post."""
        canali = []
        with _traduci():
            async for d in self.client.iter_dialogs():
                if d.is_channel and not d.is_group:
                    username = getattr(d.entity, "username", None)
                    canali.append(Canale(id=d.id, nome=d.name, username=username, privato=username is None))
        return canali

    async def run_forever(self) -> None:
        """Ascolta finché la connessione cade.

        Telethon chiude la connessione quando l'ascolto finisce (anche per un FloodWait): al giro successivo si
        riconnette lo stesso client.
        """
        with _traduci():
            if not self.client.is_connected():
                await self.client.connect()
            await self.client.run_until_disconnected()


async def login(cfg) -> None:
    """Login interattivo (numero, codice, password 2FA da terminale). Da chiamare **solo** dentro `session_lock`.

    Il numero di telefono non viene salvato né stampato.
    """
    cartella = cfg.data_dir / "session"
    client = TelegramClient(str(cartella / "telegram"), cfg.api_id, cfg.api_hash, receive_updates=False)
    try:
        await client.start(phone=lambda: input("Numero di telefono (con prefisso, es. +39…): "),
                           password=lambda: getpass.getpass("Password della verifica in due passaggi: "),
                           code_callback=lambda: input("Codice ricevuto su Telegram: "))
    finally:
        await client.disconnect()
        _proteggi(cartella)
    print("Login riuscito: sessione salvata. Ora si può avviare il servizio.", file=sys.stderr)
