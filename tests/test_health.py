"""Test di health.py. Uso: uv run --no-project --with pytest pytest stacks/telegram/tests -q"""

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from config import Config
from fakes import FakeNotify
from health import Health
from store import Canale, Store

T0 = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
ORE = timedelta(hours=1)


def _server(code: int = 200):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            u = urlparse(self.path)
            requests.append(SimpleNamespace(method="POST", path=u.path, query=parse_qs(u.query),
                                            headers=dict(self.headers)))
            self.send_response(code)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", requests


@pytest.fixture
def recorder():
    srv, url, requests = _server()
    yield SimpleNamespace(url=url, requests=requests)
    srv.shutdown()


class Orologio:
    def __init__(self, now: datetime = T0):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "telegram.db")


@pytest.fixture
def notify():
    return FakeNotify()


@pytest.fixture
def clock():
    return Orologio()


def health(store, notify, clock, **cfg):
    return Health(store, notify, Config(**cfg), clock)


# heartbeat

def test_heartbeat_connesso(recorder, store, notify, clock):
    h = health(store, notify, clock, gatus_url=recorder.url, gatus_token="tok")
    asyncio.run(h.heartbeat(True))
    (r,) = recorder.requests
    assert r.method == "POST" and r.path == "/api/v1/endpoints/servizi_telegram/external"
    assert r.query == {"success": ["true"]}
    assert r.headers["Authorization"] == "Bearer tok"


def test_heartbeat_non_connesso(recorder, store, notify, clock):
    h = health(store, notify, clock, gatus_url=recorder.url, gatus_token="tok")
    asyncio.run(h.heartbeat(False))
    (r,) = recorder.requests
    assert r.path == "/api/v1/endpoints/servizi_telegram/external"
    assert r.query["success"] == ["false"] and r.query["error"]
    assert r.headers["Authorization"] == "Bearer tok"


def test_heartbeat_senza_gatus_non_fa_nulla(recorder, store, notify, clock):
    asyncio.run(health(store, notify, clock).heartbeat(True))
    assert recorder.requests == []


def test_heartbeat_gatus_irraggiungibile_non_solleva(store, notify, clock, capsys):
    h = health(store, notify, clock, gatus_url="http://127.0.0.1:1", gatus_token="tok")
    asyncio.run(h.heartbeat(True))
    err = capsys.readouterr().err
    assert "heartbeat" in err and "tok" not in err


def test_heartbeat_errore_http_non_solleva(store, notify, clock, capsys):
    srv, url, _ = _server(401)
    try:
        asyncio.run(health(store, notify, clock, gatus_url=url, gatus_token="tok").heartbeat(True))
    finally:
        srv.shutdown()
    assert "heartbeat" in capsys.readouterr().err


def test_heartbeat_non_tocca_lo_store_da_un_altro_thread(store, notify, clock):
    chiamate = []

    def post(url, token, timeout):
        chiamate.append(threading.current_thread())

    h = Health(store, notify, Config(gatus_url="http://x", gatus_token="t"), clock, post=post)
    asyncio.run(h.heartbeat(True))
    assert chiamate and chiamate[0] is not threading.main_thread()


# silenzio

def segui(store, *seen_ore_fa, now=T0):
    """Un canale per ogni valore: visto tante ore fa (None = mai visto)."""
    store.set_canali([Canale(i + 1, f"c{i + 1}", None, False) for i in range(len(seen_ore_fa))])
    for i, ore in enumerate(seen_ore_fa):
        if ore is not None:
            store.touch_seen(i + 1, now - ore * ORE)


def test_silenzio_a_23_ore_tace(store, notify, clock):
    segui(store, 23)
    health(store, notify, clock).check_silence()
    assert notify.calls == []


def test_silenzio_a_25_ore_avvisa(store, notify, clock):
    segui(store, 25)
    health(store, notify, clock).check_silence()
    (c,) = notify.calls
    assert c["level"] == "active" and c["source"] == "telegram-salute" and "group" not in c
    assert "24 ore" in c["title"] + c["body"]


def test_silenzio_non_ripete_prima_di_24_ore(store, notify, clock):
    segui(store, 25)
    h = health(store, notify, clock)
    h.check_silence()
    clock.now = T0 + 23 * ORE
    h.check_silence()
    assert len(notify.calls) == 1
    clock.now = T0 + 25 * ORE
    h.check_silence()
    assert len(notify.calls) == 2


def test_silenzio_un_canale_recente_basta(store, notify, clock):
    segui(store, 30, 2)
    health(store, notify, clock).check_silence()
    assert notify.calls == []


def test_silenzio_senza_canali_o_senza_post_visti_tace(store, notify, clock):
    h = health(store, notify, clock)
    h.check_silence()
    segui(store, None, None)
    h.check_silence()
    assert notify.calls == []


def test_silenzio_avviso_non_consegnato_si_riprova(store, clock):
    segui(store, 25)
    notify = FakeNotify(result=False)
    h = health(store, notify, clock)
    h.check_silence()
    assert store.get_meta("silenzio_avvisato") is None
    notify.result = True
    h.check_silence()
    assert len(notify.calls) == 2 and store.get_meta("silenzio_avvisato") is not None


def test_silenzio_rispetta_cfg_silenzio(store, notify, clock):
    segui(store, 3)
    health(store, notify, clock, silenzio=2 * ORE).check_silence()
    assert len(notify.calls) == 1


# flood

def test_flood_sotto_soglia_tace_ma_scrive_nel_log(store, notify, clock, capsys):
    health(store, notify, clock).flood(10)
    assert notify.calls == []
    assert "FloodWait di 10 s" in capsys.readouterr().err


def test_flood_alla_soglia_tace_ma_scrive_nel_log(store, notify, clock, capsys):
    health(store, notify, clock).flood(300)
    assert notify.calls == []
    assert "FloodWait di 300 s" in capsys.readouterr().err


def test_flood_sopra_soglia_avvisa_time_sensitive(store, notify, clock, capsys):
    health(store, notify, clock).flood(600)
    assert "FloodWait di 600 s" in capsys.readouterr().err
    (c,) = notify.calls
    assert c["level"] == "timeSensitive" and c["source"] == "telegram-salute" and "group" not in c
    assert "600" in c["body"] or "10 minuti" in c["body"]


# sessione e credenziali

def test_session_invalid_avvisa_time_sensitive_e_imposta_meta(store, notify, clock):
    health(store, notify, clock).session_invalid()
    (c,) = notify.calls
    assert c["level"] == "timeSensitive" and c["source"] == "telegram-salute" and "group" not in c
    assert "login" in c["title"] + c["body"]
    assert store.get_meta("sessione") == "revocata"


def test_session_invalid_imposta_meta_anche_se_notify_solleva(store, clock):
    def rotto(*a, **kw):
        raise RuntimeError("bark giù")

    Health(store, rotto, Config(), clock).session_invalid()
    assert store.get_meta("sessione") == "revocata"


def test_credentials_missing_avvisa_time_sensitive(store, notify, clock):
    health(store, notify, clock).credentials_missing()
    (c,) = notify.calls
    assert c["level"] == "timeSensitive" and c["source"] == "telegram-salute" and "group" not in c
    assert "api_id" in c["title"] + c["body"]


# park

def test_park_non_termina(store, notify, clock):
    async def prova():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(health(store, notify, clock).park(), 0.05)

    asyncio.run(prova())
