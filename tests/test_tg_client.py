"""Adattatore Telethon: conversione dei messaggi, lock della sessione, porta con un client finto (serve telethon==1.46.0)."""

import asyncio
import inspect
import os
import stat
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("telethon")

import tg_client
from ports import FloodWait, SessionInvalid
from post import Post
from store import Canale
from telethon import TelegramClient, errors, types
from tg_client import SessionBusy, TelethonPort, post_from_message, session_lock

DATA = datetime(2026, 12, 13, 9, 30, tzinfo=timezone.utc)
CANALE = SimpleNamespace(title="Offerte Tech", username="offertetech")


def messaggio(testo="", entita=(), bottoni=None, peer=None, post=True, data=DATA, id=10, **extra):
    """Imita un `Message` di Telethon con i soli campi che l'adattatore legge."""
    return SimpleNamespace(id=id, peer_id=peer or types.PeerChannel(1234567890), post=post, date=data,
                           raw_text=testo, get_entities_text=lambda: list(entita), buttons=bottoni,
                           reply_markup=None, **extra)


def test_testo_e_url_visibile():
    testo = "SSD 1TB a 49,99€ https://amzn.to/abc"
    m = messaggio(testo, [(types.MessageEntityUrl(offset=20, length=17), "https://amzn.to/abc")])
    assert post_from_message(m, CANALE) == Post(
        channel_id=-1001234567890, channel_name="Offerte Tech", channel_username="offertetech", msg_id=10,
        date=DATA, text=testo, urls=("https://amzn.to/abc",), edited=False)


def test_didascalia_di_foto():
    m = messaggio("RAM DDR4 16GB a 29€", media=types.MessageMediaPhoto())
    assert post_from_message(m, CANALE).text == "RAM DDR4 16GB a 29€"


def test_url_nascosto_dietro_il_testo():
    url = "https://www.amazon.it/dp/B0ABCDEFGH?tag=x-21"
    m = messaggio("Vai all'offerta", [(types.MessageEntityTextUrl(offset=0, length=15, url=url), "Vai all'offerta"),
                                      (types.MessageEntityBold(offset=0, length=3), "Vai")])
    assert post_from_message(m, CANALE).urls == (url,)


def test_url_dei_bottoni_senza_doppioni():
    url = "https://amzn.to/abc"
    m = messaggio("offerta " + url, [(types.MessageEntityUrl(offset=8, length=19), url)],
                  bottoni=[[SimpleNamespace(url=url)], [SimpleNamespace(url="https://t.me/x"), SimpleNamespace(url=None)]])
    assert post_from_message(m, CANALE).urls == (url, "https://t.me/x")


def test_bottoni_letti_dal_markup_se_buttons_non_disponibile():
    markup = types.ReplyInlineMarkup(rows=[types.KeyboardInlineButtonRow(buttons=[
        types.KeyboardInlineButton(text="Compra", type=types.InlineButtonTypeUrl(url="https://amzn.to/zzz")),
        types.KeyboardInlineButton(text="Altro", type=types.InlineButtonTypeCallback(data=b"x"))])])
    m = messaggio("offerta")
    m.reply_markup = markup
    assert post_from_message(m, CANALE).urls == ("https://amzn.to/zzz",)


def test_messaggio_vero_di_telethon_senza_client():
    """Un `Message` costruito da Telethon 1.46.0 (non imitato): entità, URL nascosto e bottone inline."""
    m = types.Message(id=7, peer_id=types.PeerChannel(1234567890), date=DATA, post=True,
                      message="Offerta qui https://amzn.to/a",
                      entities=[types.MessageEntityUrl(offset=12, length=17),
                                types.MessageEntityTextUrl(offset=0, length=7, url="https://www.amazon.it/dp/B0ABCDEFGH")],
                      reply_markup=types.ReplyInlineMarkup(rows=[types.KeyboardInlineButtonRow(buttons=[
                          types.KeyboardInlineButton(text="Compra", type=types.InlineButtonTypeUrl(url="https://amzn.to/b"))])]))
    chat = types.Channel(id=1234567890, title="Offerte", photo=types.ChatPhotoEmpty(), date=DATA, username="off",
                         broadcast=True)
    p = post_from_message(m, chat)
    assert (p.channel_id, p.channel_name, p.channel_username, p.text) == (
        -1001234567890, "Offerte", "off", "Offerta qui https://amzn.to/a")
    assert set(p.urls) == {"https://amzn.to/a", "https://www.amazon.it/dp/B0ABCDEFGH", "https://amzn.to/b"}


def test_senza_testo_ne_url_non_solleva():
    m = messaggio(None, media=types.MessageMediaPoll(poll=None, results=None))
    p = post_from_message(m, CANALE)
    assert p is not None and p.text == "" and p.urls == ()


def test_non_canale_nessun_post():
    assert post_from_message(messaggio("ciao", peer=types.PeerUser(42), post=False), None) is None
    # supergruppo: il peer è un canale ma il messaggio non è un post
    assert post_from_message(messaggio("ciao", post=False), CANALE) is None


def test_modifica_conserva_la_data_originale():
    m = messaggio("prezzo corretto 19€", edit_date=DATA + timedelta(hours=2))
    p = post_from_message(m, CANALE, edited=True)
    assert p.edited is True and p.date == DATA


def test_data_senza_fuso_diventa_utc_e_chat_mancante():
    p = post_from_message(messaggio("x", data=datetime(2026, 12, 13, 9, 30)), None)
    assert p.date == DATA and p.channel_username is None and p.channel_name == "-1001234567890"


def test_session_lock_secondo_client_rifiutato(tmp_path):
    cartella = tmp_path / "session"
    with session_lock(cartella):
        with pytest.raises(SessionBusy):
            with session_lock(cartella):
                pass
    with session_lock(cartella):  # liberato all'uscita
        pass


def test_session_lock_permessi(tmp_path):
    cartella = tmp_path / "session"
    cartella.mkdir(mode=0o755)
    (cartella / "telegram.session").write_text("x")
    os.chmod(cartella / "telegram.session", 0o644)
    with session_lock(cartella):
        assert stat.S_IMODE(cartella.stat().st_mode) == 0o700
        for f in cartella.iterdir():
            assert stat.S_IMODE(f.stat().st_mode) == 0o600


def test_firme_telethon_usate():
    parametri = inspect.signature(TelegramClient.__init__).parameters
    for nome in ("catch_up", "sequential_updates", "flood_sleep_threshold", "receive_updates"):
        assert nome in parametri
    for nome in ("iter_messages", "iter_dialogs", "add_event_handler", "run_until_disconnected",
                 "is_user_authorized", "connect", "disconnect", "start"):
        assert callable(getattr(TelegramClient, nome))
    assert "limit" in inspect.signature(TelegramClient.iter_messages).parameters
    assert {"phone", "password", "code_callback"} <= set(inspect.signature(TelegramClient.start).parameters)


# --- porta con un client finto ---------------------------------------------------------------------------------


class _Iter:
    def __init__(self, items, errore=None):
        self.items, self.errore = list(items), errore

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.errore is not None:
            raise self.errore
        if not self.items:
            raise StopAsyncIteration
        return self.items.pop(0)


class ClientFinto:
    istanze: list["ClientFinto"] = []

    def __init__(self, session, api_id, api_hash, **kw):
        self.session, self.api_id, self.api_hash, self.kw = session, api_id, api_hash, kw
        self.handlers = []
        self.autorizzato = True
        self.errore = None
        self.messaggi = []
        self.dialoghi = []
        self.connesso = False
        ClientFinto.istanze.append(self)

    def add_event_handler(self, callback, event=None):
        self.handlers.append((callback, event))

    async def connect(self):
        self.connesso = True

    async def is_user_authorized(self):
        return self.autorizzato

    def iter_messages(self, entity, limit=None):
        self.letto = (entity, limit)
        return _Iter(self.messaggi, self.errore)

    def iter_dialogs(self):
        return _Iter(self.dialoghi, self.errore)

    async def run_until_disconnected(self):
        if self.errore is not None:
            raise self.errore


@pytest.fixture
def finto(monkeypatch):
    ClientFinto.istanze = []
    monkeypatch.setattr(tg_client, "TelegramClient", ClientFinto)
    return ClientFinto


def test_porta_crea_il_client_solo_alla_connessione(tmp_path, finto):
    porta = TelethonPort(123, "hash", tmp_path / "session" / "telegram")
    assert finto.istanze == []  # costruire la porta non tocca la sessione
    porta.on_post(lambda p: None)
    asyncio.run(porta.connect())
    (c,) = finto.istanze
    assert c.session == str(tmp_path / "session" / "telegram") and c.api_id == 123
    assert c.kw == {"catch_up": True, "sequential_updates": True, "flood_sleep_threshold": 0}
    assert c.connesso
    tipi = sorted(type(ev).__name__ for _, ev in c.handlers)
    assert tipi == ["MessageEdited", "NewMessage"]
    assert all(ev.chats is None for _, ev in c.handlers)  # il filtro dei canali seguiti è nel servizio


def test_porta_sessione_non_autorizzata(tmp_path, finto, monkeypatch):
    class NonAutorizzato(ClientFinto):
        async def is_user_authorized(self):
            return False

    monkeypatch.setattr(tg_client, "TelegramClient", NonAutorizzato)
    porta = TelethonPort(123, "hash", tmp_path / "telegram")
    porta.on_post(lambda p: None)
    with pytest.raises(SessionInvalid):
        asyncio.run(porta.connect())


def _connessa(tmp_path):
    porta = TelethonPort(123, "hash", tmp_path / "telegram")
    ricevuti = []

    async def handler(p):
        ricevuti.append(p)

    porta.on_post(handler)
    asyncio.run(porta.connect())
    return porta, ClientFinto.istanze[-1], ricevuti


def test_porta_inoltra_post_nuovi_e_modificati(tmp_path, finto):
    _, c, ricevuti = _connessa(tmp_path)
    per_tipo = {type(ev).__name__: cb for cb, ev in c.handlers}

    async def get_chat():
        return CANALE

    async def evento(tipo, msg):
        await per_tipo[tipo](SimpleNamespace(message=msg, get_chat=get_chat))

    asyncio.run(evento("NewMessage", messaggio("nuovo", id=1)))
    asyncio.run(evento("MessageEdited", messaggio("modificato", id=1)))
    asyncio.run(evento("NewMessage", messaggio("privato", peer=types.PeerUser(5), post=False)))
    assert [(p.text, p.edited) for p in ricevuti] == [("nuovo", False), ("modificato", True)]


def test_porta_recent_e_dialogs(tmp_path, finto):
    porta, c, _ = _connessa(tmp_path)
    c.messaggi = [messaggio("b", id=2, chat=CANALE), messaggio("a", id=1, chat=CANALE),
                  messaggio("servizio", id=0, chat=CANALE, post=False)]
    posts = asyncio.run(porta.recent(-1001234567890, 5))
    assert c.letto == (-1001234567890, 5)
    assert [p.msg_id for p in posts] == [2, 1]
    canale = types.Channel(id=1234567890, title="Offerte", photo=types.ChatPhotoEmpty(), date=DATA,
                           username="offerte", access_hash=1)
    gruppo = SimpleNamespace(username=None)
    c.dialoghi = [SimpleNamespace(id=-1001234567890, name="Offerte", is_channel=True, is_group=False, entity=canale),
                  SimpleNamespace(id=-1009, name="Gruppo", is_channel=True, is_group=True, entity=gruppo),
                  SimpleNamespace(id=-1008, name="Privato", is_channel=True, is_group=False,
                                  entity=SimpleNamespace(username=None)),
                  SimpleNamespace(id=42, name="Mario", is_channel=False, is_group=False, entity=gruppo)]
    assert asyncio.run(porta.dialogs()) == [Canale(-1001234567890, "Offerte", "offerte", False),
                                           Canale(-1008, "Privato", None, True)]


@pytest.mark.parametrize("errore", [errors.AuthKeyUnregisteredError(request=None),
                                    errors.SessionRevokedError(request=None),
                                    errors.UserDeactivatedBanError(request=None),
                                    errors.SessionPasswordNeededError(request=None)])
def test_porta_sessione_revocata(tmp_path, finto, errore):
    porta, c, _ = _connessa(tmp_path)
    c.errore = errore
    for chiamata in (porta.recent(-1001234567890, 5), porta.dialogs(), porta.run_forever()):
        with pytest.raises(SessionInvalid):
            asyncio.run(chiamata)


def test_porta_floodwait(tmp_path, finto):
    porta, c, _ = _connessa(tmp_path)
    c.errore = errors.FloodWaitError(request=None, capture=42)
    with pytest.raises(FloodWait) as e:
        asyncio.run(porta.recent(-1001234567890, 5))
    assert e.value.seconds == 42
