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
    """`park` torna subito invece di dormire per sempre; registra gli heartbeat e se la porta era connessa al park."""

    def __init__(self, *a, porta=None, **kw):
        super().__init__(*a, **kw)
        self.porta = porta
        self.parcheggiato = 0
        self.battiti = 0
        self.stati: list[bool] = []
        self.connessa_al_park: list[bool] = []

    async def heartbeat(self, connected):
        self.battiti += 1
        self.stati.append(connected)
        await super().heartbeat(connected)

    async def park(self):
        self.parcheggiato += 1
        if self.porta is not None:
            self.connessa_al_park.append(self.porta.is_connected())


class Attese:
    """`sleep` finto: registra la durata (anche in `diario`, se c'è) e cede il controllo senza aspettare."""

    def __init__(self, diario=None):
        self.durate = []
        self.diario = diario

    async def __call__(self, s):
        self.durate.append(s)
        if self.diario is not None:
            self.diario.append(("attesa", s))
        await asyncio.sleep(0)


class Porta(FakePort):
    """Come FakePort, ma `run_forever` resta in ascolto e può sollevare un'eccezione alla prima chiamata."""

    def __init__(self, *a, errori_connect=(), errore_ascolto=None, termina=False, **kw):
        super().__init__(*a, **kw)
        self.errori_connect = list(errori_connect)
        self.errore_ascolto, self.termina = errore_ascolto, termina
        self.ascolti = 0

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
    health = HealthProva(store, notify, cfg, clock, porta=porta)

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
    porta, notify = Porta(errori_connect=[SessionInvalid("revocata")]), FakeNotify()
    h = avvia(CRED, porta, store, notify, Attese(), lambda h: False)
    assert h.parcheggiato == 1 and porta.ascolti == 0
    assert h.connessa_al_park == [False]
    assert store.get_meta("sessione") == "revocata"
    assert [(c["title"], c["level"]) for c in notify.calls] == [("Telegram: sessione non valida", "timeSensitive")]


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
    assert all(h.stati)  # connessa: heartbeat con success=true


def test_floodwait_alla_connessione_aspetta_e_riprova(store):
    porta, notify, attese = Porta(errori_connect=[FloodWait(600)]), FakeNotify(), Attese()
    avvia(CRED, porta, store, notify, attese, lambda h: porta.ascolti >= 1)
    assert porta.connessioni == 2 and attese.durate[0] == 600
    assert store.get_meta("sessione") == "ok"
    assert [(c["title"], c["level"]) for c in notify.calls] == [("Telegram: FloodWait", "timeSensitive")]


def test_floodwait_ripetuti_alla_connessione_non_escono_mai(store):
    # nessun tetto di tentativi: uscire farebbe ripartire subito il container, che riconnetterebbe in pieno flood
    porta, attese = Porta(errori_connect=[FloodWait(10)] * 8), Attese()
    avvia(CRED, porta, store, FakeNotify(), attese, lambda h: porta.ascolti >= 1)
    assert porta.connessioni == 9 and porta.ascolti == 1
    assert attese.durate[:8] == [10] * 8  # ogni volta si aspetta il tempo indicato prima di riprovare
    assert store.get_meta("sessione") == "ok"


def test_floodwait_continuo_alla_connessione_resta_in_attesa(store):
    porta, attese = Porta(errori_connect=[FloodWait(10)] * 50), Attese()
    avvia(CRED, porta, store, FakeNotify(), attese, lambda h: porta.connessioni >= 20)  # poi cancellata da fuori
    assert porta.connessioni == 20 and porta.ascolti == 0
    assert attese.durate == [10] * 20  # mai un'uscita: dopo ogni FloodWait un'attesa


def test_errore_generico_alla_connessione_si_propaga(store):
    porta, notify = Porta(errori_connect=[ConnectionError("rete giù")]), FakeNotify()
    with pytest.raises(ConnectionError):
        avvia(CRED, porta, store, notify, Attese(), lambda h: False)
    assert store.get_meta("sessione") is None and notify.calls == []  # non è una sessione revocata


def test_heartbeat_non_connesso_manda_false(store):
    class Staccata(Porta):
        def is_connected(self):
            return False

    h = avvia(CRED, Staccata(), store, FakeNotify(), Attese(), lambda h: h.battiti >= 1)
    assert h.stati[0] is False


def test_floodwait_dal_controllo_attivo_avvisa_e_aspetta_prima_di_rileggere(store):
    diario = []

    class Diario(Porta):
        async def recent(self, channel_id, limit):
            diario.append(("lettura", channel_id))
            return await super().recent(channel_id, limit)

    porta, notify = Diario(), FakeNotify()
    porta.errori[A.id] = FloodWait(600)
    attese = Attese(diario)
    avvia(CRED, porta, store, notify, attese, lambda h: diario.count(("lettura", A.id)) >= 2)
    eventi = [e for e in diario if e[0] == "lettura" or e[1] in (600, CRED.reconcile_every.total_seconds())]
    prima = eventi.index(("lettura", A.id))
    seconda = eventi.index(("lettura", A.id), prima + 1)
    assert ("attesa", 600) in eventi[prima:seconda]  # nessuna nuova lettura prima della fine dell'attesa
    assert ("Telegram: FloodWait", "timeSensitive") in [(c["title"], c["level"]) for c in notify.calls]


def test_floodwait_in_ascolto_avvisa_aspetta_e_riascolta(store):
    # la porta vera si riconnette in `run_forever` (vedi test_tg_client): qui conta che serve aspetti e richiami
    porta, notify, attese = Porta(errore_ascolto=FloodWait(600)), FakeNotify(), Attese()
    avvia(CRED, porta, store, notify, attese, lambda h: porta.ascolti >= 2)
    assert porta.ascolti == 2 and 600 in attese.durate
    assert [(c["title"], c["level"]) for c in notify.calls] == [("Telegram: FloodWait", "timeSensitive")]


def test_sessione_revocata_in_ascolto_parcheggia_disconnesso(store):
    porta, notify = Porta(errore_ascolto=SessionInvalid("revocata")), FakeNotify()
    h = avvia(CRED, porta, store, notify, Attese(), lambda h: False)
    assert h.parcheggiato == 1 and store.get_meta("sessione") == "revocata"
    assert h.connessa_al_park == [False] and porta.disconnessioni == 1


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


def test_post_recuperati_all_avvio_un_solo_riepilogo(store):
    from post import Post
    from scheda import Scheda

    store.add_scheda(Scheda(None, "RAM DDR4", None, (("ddr4",),), (), None), NOW - timedelta(days=1))
    recuperati = [Post(A.id, A.nome, None, i, NOW - timedelta(hours=1), f"RAM DDR4 n.{i} a 40 €",
                       (f"https://www.amazon.it/dp/B0{i:08d}",)) for i in range(1, 8)]

    class CatchUp(Porta):
        async def run_forever(self):  # come catch_up: i post persi arrivano di fila appena in ascolto
            self.ascolti += 1
            for p in recuperati:
                await self.handler(p)
            await asyncio.Event().wait()

    porta, notify, attese = CatchUp(), FakeNotify(), Attese()
    avvia(CRED, porta, store, notify, attese, lambda h: bool(notify.calls))
    assert [c["title"] for c in notify.calls] == ["7 offerte nuove"]
    assert 10 in attese.durate  # la quiete passa dal `sleep` di serve
    assert store.last_msg_id(A.id) == 7


def test_arresto_cancella_tutti_i_cicli(store):
    porta = Porta()

    async def corsa():
        health = HealthProva(store, FakeNotify(), CRED, clock, porta=porta)
        prima = asyncio.all_tasks()
        task = asyncio.create_task(main.serve(CRED, porta, store, FakeNotify(), clock=clock, sleep=Attese(),
                                              health=health))
        for _ in range(50):
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert asyncio.all_tasks() == prima  # nessun task orfano (svuotamento dei recuperati compreso)

    asyncio.run(corsa())
    assert porta.disconnessioni == 1 and not porta.is_connected()  # arresto pulito: la connessione si chiude


def test_ciclo_guasto_chiude_la_connessione(store):
    porta = Porta(errore_ascolto=RuntimeError("rotto"))
    with pytest.raises(ExceptionGroup):
        avvia(CRED, porta, store, FakeNotify(), Attese(), lambda h: False)
    assert porta.disconnessioni == 1


def test_disconnessione_fallita_all_arresto_non_nasconde_l_arresto(store, capsys):
    class Testarda(Porta):
        async def disconnect(self):
            await super().disconnect()
            raise OSError("socket già chiuso")

    porta = Testarda()
    avvia(CRED, porta, store, FakeNotify(), Attese(), lambda h: porta.ascolti >= 1)  # cancellata: CancelledError
    assert porta.disconnessioni == 1 and "socket già chiuso" in capsys.readouterr().err


def test_serve_interrotto_da_sigint_esce_pulito(tmp_path, monkeypatch, capsys):
    async def interrotta(*a, **kw):
        raise KeyboardInterrupt  # come asyncio.run dopo SIGINT (docker stop con stop_signal: SIGINT)

    monkeypatch.setattr(main, "serve", interrotta)
    monkeypatch.setattr(main, "build_port", lambda cfg: Porta())
    monkeypatch.setattr(main, "build_notify", lambda: FakeNotify())
    assert main._serve(Config(data_dir=tmp_path)) == 0
    err = capsys.readouterr().err
    assert "arresto" in err and "Traceback" not in err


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
