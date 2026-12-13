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


def messaggio(testo="", entita=(), markup=None, peer=None, post=True, data=DATA, id=10, **extra):
    """Un `Message` vero di Telethon 1.46.0, costruito senza client."""
    return types.Message(id=id, peer_id=peer or types.PeerChannel(1234567890), date=data, message=testo, post=post,
                         entities=list(entita) or None, reply_markup=markup, **extra)


def bottoni_url(*urls):
    return types.ReplyInlineMarkup(rows=[types.KeyboardInlineButtonRow(buttons=[
        types.KeyboardInlineButton(text="Compra", type=types.InlineButtonTypeUrl(url=u)) for u in urls])])


class ConBottoni(types.Message):
    """Messaggio di cui Telethon ha già risolto `buttons` (chat nota al client)."""

    righe = None

    @property
    def buttons(self):
        return self.righe


def test_testo_e_url_visibile():
    testo = "SSD 1TB a 49,99€ https://amzn.to/abc"
    m = messaggio(testo, [types.MessageEntityUrl(offset=17, length=19)])
    assert post_from_message(m, CANALE) == Post(
        channel_id=-1001234567890, channel_name="Offerte Tech", channel_username="offertetech", msg_id=10,
        date=DATA, text=testo, urls=("https://amzn.to/abc",), edited=False)


def test_didascalia_di_foto():
    m = messaggio("RAM DDR4 16GB a 29€", media=types.MessageMediaPhoto())
    assert post_from_message(m, CANALE).text == "RAM DDR4 16GB a 29€"


def test_url_nascosto_dietro_il_testo():
    url = "https://www.amazon.it/dp/B0ABCDEFGH?tag=x-21"
    m = messaggio("Vai all'offerta", [types.MessageEntityTextUrl(offset=0, length=15, url=url),
                                      types.MessageEntityBold(offset=0, length=3)])
    assert post_from_message(m, CANALE).urls == (url,)


def test_url_dei_bottoni_risolti_senza_doppioni():
    url = "https://amzn.to/abc"
    m = ConBottoni(id=10, peer_id=types.PeerChannel(1234567890), date=DATA, message="offerta " + url, post=True,
                   entities=[types.MessageEntityUrl(offset=8, length=19)])
    m.righe = [[SimpleNamespace(url=url)], [SimpleNamespace(url="https://t.me/x"), SimpleNamespace(url=None)]]
    assert post_from_message(m, CANALE).urls == (url, "https://t.me/x")


def test_bottoni_letti_dal_markup_se_buttons_non_disponibile():
    markup = bottoni_url("https://amzn.to/zzz")
    markup.rows[0].buttons.append(types.KeyboardInlineButton(text="Altro", type=types.InlineButtonTypeCallback(data=b"x")))
    assert post_from_message(messaggio("offerta", markup=markup), CANALE).urls == ("https://amzn.to/zzz",)


def test_entita_bottoni_e_chat_vera():
    m = messaggio("Offerta qui https://amzn.to/a",
                  [types.MessageEntityUrl(offset=12, length=17),
                   types.MessageEntityTextUrl(offset=0, length=7, url="https://www.amazon.it/dp/B0ABCDEFGH")],
                  markup=bottoni_url("https://amzn.to/b"), id=7)
    chat = types.Channel(id=1234567890, title="Offerte", photo=types.ChatPhotoEmpty(), date=DATA, username="off",
                         broadcast=True)
    p = post_from_message(m, chat)
    assert (p.channel_id, p.channel_name, p.channel_username, p.text) == (
        -1001234567890, "Offerte", "off", "Offerta qui https://amzn.to/a")
    assert set(p.urls) == {"https://amzn.to/a", "https://www.amazon.it/dp/B0ABCDEFGH", "https://amzn.to/b"}


def test_senza_testo_ne_url_non_solleva():
    m = messaggio("", media=types.MessageMediaPoll(poll=None, results=None))
    p = post_from_message(m, CANALE)
    assert p is not None and p.text == "" and p.urls == ()


def test_non_canale_nessun_post():
    assert post_from_message(messaggio("ciao", peer=types.PeerUser(42), post=False), None) is None
    # supergruppo: il peer è un canale ma il messaggio non è un post
    assert post_from_message(messaggio("ciao", post=False), CANALE) is None


def test_messaggio_di_servizio_e_vuoto_nessun_post():
    # un post fissato è un MessageService con post=True: non deve sembrare un post (falsi «update persi»)
    fissato = types.MessageService(id=11, peer_id=types.PeerChannel(1234567890), date=DATA, post=True,
                                   action=types.MessageActionPinMessage())
    assert post_from_message(fissato, CANALE) is None
    assert post_from_message(types.MessageEmpty(id=12, peer_id=types.PeerChannel(1234567890)), CANALE) is None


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
    """Al posto di TelegramClient: nessuna rete. `me` è ciò che rende `get_me` (None = non autorizzato)."""

    istanze: list["ClientFinto"] = []
    errore_me: Exception | None = None
    me = SimpleNamespace(id=1)

    def __init__(self, session, api_id, api_hash, **kw):
        self.session, self.api_id, self.api_hash, self.kw = session, api_id, api_hash, kw
        self.handlers = []
        self.errore = None
        self.messaggi = []
        self.dialoghi = []
        self.connesso = False
        self.connessioni = 0
        self.disconnessioni = 0
        ClientFinto.istanze.append(self)

    def add_event_handler(self, callback, event=None):
        self.handlers.append((callback, event))

    async def connect(self):
        self.connessioni += 1
        self.connesso = True

    def is_connected(self):
        return self.connesso

    async def disconnect(self):
        self.disconnessioni += 1
        self.connesso = False

    async def get_me(self):
        if self.errore_me is not None:
            raise self.errore_me
        return self.me

    def iter_messages(self, entity, limit=None):
        self.letto = (entity, limit)
        return _Iter(self.messaggi, self.errore)

    def iter_dialogs(self):
        return _Iter(self.dialoghi, self.errore)

    async def run_until_disconnected(self):
        try:
            if self.errore is not None:
                raise self.errore
        finally:
            self.connesso = False  # come Telethon: all'uscita disconnette sempre


@pytest.fixture
def finto(monkeypatch):
    ClientFinto.istanze = []
    ClientFinto.errore_me = None
    monkeypatch.setattr(tg_client, "TelegramClient", ClientFinto)
    return ClientFinto


def test_porta_crea_il_client_solo_alla_connessione(tmp_path, finto):
    porta = TelethonPort(123, "hash", tmp_path / "session" / "telegram")
    assert finto.istanze == [] and porta.is_connected() is False  # costruire la porta non tocca la sessione
    porta.on_post(lambda p: None)
    asyncio.run(porta.connect())
    (c,) = finto.istanze
    assert c.session == str(tmp_path / "session" / "telegram") and c.api_id == 123
    assert c.kw == {"catch_up": True, "sequential_updates": True, "flood_sleep_threshold": 0}
    assert c.connesso and porta.is_connected()
    tipi = sorted(type(ev).__name__ for _, ev in c.handlers)
    assert tipi == ["MessageEdited", "NewMessage"]
    assert all(ev.chats is None for _, ev in c.handlers)  # il filtro dei canali seguiti è nel servizio
    asyncio.run(porta.disconnect())
    assert not porta.is_connected()


def _porta(tmp_path):
    porta = TelethonPort(123, "hash", tmp_path / "telegram")
    porta.on_post(lambda p: None)
    return porta


def test_porta_non_autorizzata_disconnette_e_solleva(tmp_path, finto, monkeypatch):
    monkeypatch.setattr(finto, "me", None)  # get_me di Telethon rende None se la sessione non è autorizzata
    with pytest.raises(SessionInvalid):
        asyncio.run(_porta(tmp_path).connect())
    (c,) = finto.istanze
    assert c.disconnessioni == 1 and not c.connesso  # mai fermi con una connessione aperta


@pytest.mark.parametrize("errore", [errors.FloodWaitError(request=None, capture=42),
                                    errors.ServerError(request=None, message="INTERNAL", code=500)])
def test_porta_errore_transitorio_alla_connessione_non_e_sessione_revocata(tmp_path, finto, errore):
    finto.errore_me = errore
    porta = _porta(tmp_path)
    with pytest.raises(FloodWait if isinstance(errore, errors.FloodWaitError) else errors.ServerError):
        asyncio.run(porta.connect())
    assert finto.istanze[0].disconnessioni == 1
    finto.errore_me = None
    asyncio.run(porta.connect())  # nuovo tentativo: stesso client, mai un secondo
    assert len(finto.istanze) == 1 and porta.is_connected()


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
        await per_tipo[tipo](SimpleNamespace(message=msg, get_chat=get_chat, chat=CANALE))

    asyncio.run(evento("NewMessage", messaggio("nuovo", id=1)))
    asyncio.run(evento("MessageEdited", messaggio("modificato", id=1)))
    asyncio.run(evento("NewMessage", messaggio("privato", peer=types.PeerUser(5), post=False)))
    assert [(p.text, p.edited) for p in ricevuti] == [("nuovo", False), ("modificato", True)]


@pytest.mark.parametrize("chat", [CANALE, None])
def test_porta_get_chat_fallita_non_perde_il_post(tmp_path, finto, chat):
    _, c, ricevuti = _connessa(tmp_path)
    nuovo = next(cb for cb, ev in c.handlers if type(ev).__name__ == "NewMessage")

    async def get_chat():
        raise ValueError("entità non in cache")

    asyncio.run(nuovo(SimpleNamespace(message=messaggio("offerta", id=3), get_chat=get_chat, chat=chat)))
    (p,) = ricevuti
    assert p.msg_id == 3 and p.channel_name == ("Offerte Tech" if chat else "-1001234567890")


class Evento:
    """Evento finto: registra ogni `get_chat` (che in Telethon può fare richieste a Telegram)."""

    def __init__(self, msg, chat=None):
        self.message, self.chat = msg, chat
        self.richieste_chat = 0

    async def get_chat(self):
        self.richieste_chat += 1
        return CANALE


@pytest.mark.parametrize("msg", [
    messaggio("ciao", peer=types.PeerUser(5), post=False),  # messaggio privato
    messaggio("ciao", peer=types.PeerChat(7), post=False),  # gruppo base
    messaggio("ciao", post=False),  # supergruppo: peer canale, ma non è un post
    types.MessageService(id=11, peer_id=types.PeerChannel(1234567890), date=DATA, post=True,
                         action=types.MessageActionPinMessage()),
], ids=["privato", "gruppo", "supergruppo", "servizio"])
def test_porta_messaggi_non_di_canale_nessuna_richiesta(tmp_path, finto, msg):
    _, c, ricevuti = _connessa(tmp_path)
    for cb, _ev in c.handlers:  # nuovi e modificati
        evento = Evento(msg)
        asyncio.run(cb(evento))
        assert evento.richieste_chat == 0
    assert ricevuti == []


def test_porta_post_con_chat_nota_non_chiede_la_chat(tmp_path, finto):
    _, c, ricevuti = _connessa(tmp_path)
    nuovo = next(cb for cb, ev in c.handlers if type(ev).__name__ == "NewMessage")
    evento = Evento(messaggio("offerta", id=4), chat=SimpleNamespace(title="Dalla cache", username=None))
    asyncio.run(nuovo(evento))
    assert evento.richieste_chat == 0
    (p,) = ricevuti
    assert p.channel_name == "Dalla cache"


def test_porta_post_senza_chat_la_chiede(tmp_path, finto):
    _, c, ricevuti = _connessa(tmp_path)
    nuovo = next(cb for cb, ev in c.handlers if type(ev).__name__ == "NewMessage")
    evento = Evento(messaggio("offerta", id=5))
    asyncio.run(nuovo(evento))
    assert evento.richieste_chat == 1 and ricevuti[0].channel_name == "Offerte Tech"


def test_porta_recent_e_dialogs(tmp_path, finto):
    porta, c, _ = _connessa(tmp_path)
    c.messaggi = [messaggio("b", id=2), messaggio("a", id=1), messaggio("supergruppo", id=0, post=False),
                  types.MessageService(id=3, peer_id=types.PeerChannel(1234567890), date=DATA, post=True,
                                       action=types.MessageActionPinMessage())]
    for m in c.messaggi:
        m._chat = CANALE  # come dopo iter_messages: la chat arriva con il messaggio
    posts = asyncio.run(porta.recent(-1001234567890, 5))
    assert c.letto == (-1001234567890, 5)
    assert [p.msg_id for p in posts] == [2, 1]
    assert posts[0].channel_name == "Offerte Tech"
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


ERRORI_SESSIONE = [errors.UnauthorizedError, errors.ActiveUserRequiredError, errors.AuthKeyInvalidError,
                   errors.AuthKeyPermEmptyError, errors.AuthKeyUnregisteredError, errors.SessionExpiredError,
                   errors.SessionPasswordNeededError, errors.SessionRevokedError, errors.UserDeactivatedBanError,
                   errors.UserDeactivatedError, errors.AuthKeyDuplicatedError]


def _istanza(cls):
    try:
        return cls(request=None)
    except TypeError:  # le classi base vogliono anche il messaggio
        return cls(request=None, message=cls.__name__)


def test_famiglia_401_in_telethon_1_46_0():
    for cls in ERRORI_SESSIONE[1:-1]:
        assert issubclass(cls, errors.UnauthorizedError)
    assert issubclass(errors.AuthKeyDuplicatedError, errors.AuthKeyError)


@pytest.mark.parametrize("cls", ERRORI_SESSIONE, ids=lambda c: c.__name__)
def test_porta_sessione_revocata(tmp_path, finto, cls):
    porta, c, _ = _connessa(tmp_path)
    c.errore = _istanza(cls)
    for chiamata in (porta.recent(-1001234567890, 5), porta.dialogs(), porta.run_forever()):
        with pytest.raises(SessionInvalid):
            asyncio.run(chiamata)


@pytest.mark.parametrize("cls", ERRORI_SESSIONE, ids=lambda c: c.__name__)
def test_porta_sessione_revocata_alla_connessione(tmp_path, finto, cls):
    finto.errore_me = _istanza(cls)
    porta = _porta(tmp_path)
    with pytest.raises(SessionInvalid):
        asyncio.run(porta.connect())
    assert finto.istanze[0].disconnessioni == 1


def test_porta_floodwait(tmp_path, finto):
    porta, c, _ = _connessa(tmp_path)
    c.errore = errors.FloodWaitError(request=None, capture=42)
    with pytest.raises(FloodWait) as e:
        asyncio.run(porta.recent(-1001234567890, 5))
    assert e.value.seconds == 42


def test_porta_riascolta_dopo_un_floodwait_riconnettendo_lo_stesso_client(tmp_path, finto):
    porta, c, _ = _connessa(tmp_path)
    c.errore = errors.FloodWaitError(request=None, capture=5)
    with pytest.raises(FloodWait):
        asyncio.run(porta.run_forever())
    assert not c.connesso  # Telethon disconnette all'uscita dall'ascolto
    c.errore = None
    asyncio.run(porta.run_forever())
    assert c.connessioni == 2 and len(finto.istanze) == 1
