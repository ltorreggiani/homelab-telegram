"""Avvio del servizio (`serve`) con la porta finta, senza Telethon né `notify`; `main` con la sessione occupata."""

import asyncio
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import main
import pytest
from config import Config
from fakes import FakeNotify, FakePort
from health import Health
from ports import FloodWait, SessionInvalid
from store import Canale, Store

APP = Path(__file__).resolve().parent.parent / "app"

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
CRED = Config(api_id=123, api_hash="abc", reconcile_every=timedelta(minutes=15))
A = Canale(-1001, "Offerte Tech", None, False)


def clock():
    return NOW


class HealthProva(Health):
    """`park` torna subito invece di dormire per sempre; conta gli heartbeat."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.parcheggiato = 0
        self.battiti = 0

    async def heartbeat(self, connected):
        self.battiti += 1
        await super().heartbeat(connected)

    async def park(self):
        self.parcheggiato += 1


class Attese:
    """`sleep` finto: registra la durata e cede il controllo senza aspettare."""

    def __init__(self):
        self.durate = []

    async def __call__(self, s):
        self.durate.append(s)
        await asyncio.sleep(0)


class Porta(FakePort):
    """Come FakePort, ma `run_forever` resta in ascolto e può sollevare un'eccezione alla prima chiamata."""

    def __init__(self, *a, errore_connect=None, errore_ascolto=None, termina=False, **kw):
        super().__init__(*a, **kw)
        self.errore_connect, self.errore_ascolto, self.termina = errore_connect, errore_ascolto, termina
        self.ascolti = 0

    async def connect(self):
        await super().connect()
        if self.errore_connect is not None:
            raise self.errore_connect

    async def run_forever(self):
        self.ascolti += 1
        if self.errore_ascolto is not None:
            e, self.errore_ascolto = self.errore_ascolto, None
            raise e
        if self.termina:
            return
        await asyncio.Event().wait()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.set_canali([A])
    return s


def avvia(cfg, porta, store, notify, attese, finche, giri=2000):
    """Fa girare `serve` finché `finche()` è vero (o termina da sola), poi la cancella; restituisce la Health."""
    health = HealthProva(store, notify, cfg, clock)

    async def corsa():
        task = asyncio.create_task(main.serve(cfg, porta, store, notify, clock=clock, sleep=attese, health=health))
        for _ in range(giri):
            if task.done() or finche(health):
                break
            await asyncio.sleep(0)
        if not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            task.result()

    asyncio.run(corsa())
    return health


def test_credenziali_mancanti_parcheggia_senza_connettersi(store):
    porta, notify = Porta(), FakeNotify()
    h = avvia(Config(), porta, store, notify, Attese(), lambda h: False)
    assert h.parcheggiato == 1 and porta.connessioni == 0
    assert [c["title"] for c in notify.calls] == ["Telegram: credenziali mancanti"]


def test_sessione_non_valida_alla_connessione_parcheggia(store):
    porta, notify = Porta(errore_connect=SessionInvalid("revocata")), FakeNotify()
    h = avvia(CRED, porta, store, notify, Attese(), lambda h: False)
    assert h.parcheggiato == 1 and porta.ascolti == 0
    assert store.get_meta("sessione") == "revocata"
    assert [(c["title"], c["level"]) for c in notify.calls] == [("Telegram: sessione non valida", "critical")]


def test_connesso_scrive_meta_e_fa_girare_i_cicli(store):
    porta, notify, attese = Porta(), FakeNotify(), Attese()
    id_richiesta = store.add_richiesta("canali", {}, NOW)
    h = avvia(CRED, porta, store, notify, attese, lambda h: h.battiti >= 3 and porta.letture)
    assert porta.handler is not None and porta.connessioni == 1 and porta.ascolti == 1
    assert store.get_meta("sessione") == "ok"
    assert datetime.fromisoformat(store.get_meta("connesso_alle")) == NOW
    assert store.get_risposta(id_richiesta)[0] is not None  # la richiesta di tgctl è stata servita
    assert (A.id, CRED.reconcile_limit) in porta.letture  # controllo attivo fatto dopo l'attesa
    assert {CRED.reconcile_every.total_seconds(), 60, 3600, 1} <= set(attese.durate)
    assert h.parcheggiato == 0 and notify.calls == []


def test_floodwait_avvisa_aspetta_e_riprende(store):
    porta, notify, attese = Porta(errore_ascolto=FloodWait(600)), FakeNotify(), Attese()
    avvia(CRED, porta, store, notify, attese, lambda h: porta.ascolti >= 2)
    assert porta.ascolti == 2 and 600 in attese.durate
    assert [(c["title"], c["level"]) for c in notify.calls] == [("Telegram: FloodWait", "timeSensitive")]


def test_sessione_revocata_in_ascolto_parcheggia(store):
    porta, notify = Porta(errore_ascolto=SessionInvalid("revocata")), FakeNotify()
    h = avvia(CRED, porta, store, notify, Attese(), lambda h: False)
    assert h.parcheggiato == 1 and store.get_meta("sessione") == "revocata"


def test_ciclo_guasto_ferma_il_servizio(store, capsys):
    porta = Porta(errore_ascolto=RuntimeError("rotto"))
    with pytest.raises(ExceptionGroup) as e:
        avvia(CRED, porta, store, FakeNotify(), Attese(), lambda h: False)
    assert e.value.subgroup(RuntimeError) is not None
    assert "rotto" in capsys.readouterr().err


def test_connessione_chiusa_ferma_il_servizio(store, capsys):
    with pytest.raises(ExceptionGroup):
        avvia(CRED, Porta(termina=True), store, FakeNotify(), Attese(), lambda h: False)
    assert "connessione a Telegram chiusa" in capsys.readouterr().err


def test_main_sessione_occupata_esce_con_3(tmp_path, monkeypatch, capsys):
    tg_client = pytest.importorskip("tg_client")  # serve Telethon
    monkeypatch.setenv("TG_DATA", str(tmp_path))
    monkeypatch.setenv("TG_API_ID", "123")
    monkeypatch.setenv("TG_API_HASH", "abc")
    with tg_client.session_lock(tmp_path / "session"):
        assert main.main(["serve"]) == 3
        assert main.main(["login"]) == 3
    assert not (tmp_path / "telegram.db").exists()  # niente è stato aperto prima del lock
    assert "già in uso" in capsys.readouterr().err


def test_importare_main_non_carica_telethon_ne_notify():
    codice = ("import sys; sys.path.insert(0, sys.argv[1]); import main; "
              "print(sorted(m for m in ('telethon', 'tg_client', 'notify') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-I", "-c", codice, str(APP)], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"
