"""Nucleo del servizio: filtro dei canali, riconciliazione, update persi, richieste di tgctl (con una porta finta)."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from config import Config
from health import Health
from ports import FloodWait, SessionInvalid
from post import Post
from scheda import Scheda
from service import Service
from store import Canale, Store
from fakes import FakeNotify, FakePort

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
A = Canale(-1001, "Offerte Tech", None, False)
B = Canale(-1002, "Altro canale", "altro", False)
C = Canale(-1003, "Non seguito", None, True)
CFG = Config()


class Orologio:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.set_canali([A, B])
    return s


@pytest.fixture
def clock():
    return Orologio()


def nuova(store, nome="RAM DDR4", richiedi=(("ddr4",),), prezzo_max=None, creata=None):
    s = Scheda(id=None, nome=nome, prezzo_max=prezzo_max, richiedi=richiedi, escludi=(), canali=None)
    return store.add_scheda(s, creata or NOW - timedelta(days=1))


def post(msg_id=1, text="RAM DDR4 16GB a 40 €", canale=A, date=None, asin="B0ABCDEFGH", edited=False):
    return Post(channel_id=canale.id, channel_name=canale.nome, channel_username=canale.username,
                msg_id=msg_id, date=date or NOW - timedelta(minutes=1), text=text,
                urls=(f"https://www.amazon.it/dp/{asin}",), edited=edited)


def servizio(port, store, notify, clock, cfg=CFG):
    return Service(port, store, notify, cfg, clock)


def test_post_di_canale_non_seguito_ignorato(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    svc = servizio(port, store, notify, clock)
    asyncio.run(svc.handle_post(post(5, canale=C)))
    assert notify.calls == []
    assert store.last_msg_id(C.id) is None
    # un canale seguito invece passa: avviso, id letto e ultima lettura aggiornati
    asyncio.run(svc.handle_post(post(6, canale=A)))
    assert len(notify.calls) == 1
    assert store.last_msg_id(A.id) == 6
    assert store.last_seen_at(A.id) == NOW - timedelta(minutes=1)  # la data del post, non l'orologio


def test_modifica_non_alza_last_msg_id(store, clock):
    nuova(store)
    svc = servizio(FakePort(), store, FakeNotify(), clock)
    asyncio.run(svc.handle_post(post(5)))
    asyncio.run(svc.handle_post(post(9, edited=True, asin="B0ZZZZZZZZ")))
    assert store.last_msg_id(A.id) == 5


def test_modifica_senza_stato_aggiorna_solo_last_seen_at(store, clock):
    svc = servizio(FakePort(), store, FakeNotify(), clock)
    asyncio.run(svc.handle_post(post(9, edited=True)))
    assert store.last_msg_id(A.id) is None
    assert store.last_seen_at(A.id) == NOW - timedelta(minutes=1)


def test_modifica_di_un_post_vecchio_non_abbassa_last_seen_at(store, clock):
    svc = servizio(FakePort(), store, FakeNotify(), clock)
    asyncio.run(svc.handle_post(post(9)))  # data NOW - 1 minuto
    asyncio.run(svc.handle_post(post(3, edited=True, date=NOW - timedelta(hours=7), asin="B0ZZZZZZZZ")))
    assert store.last_seen_at(A.id) == NOW - timedelta(minutes=1)


def test_post_live_aggiorna_last_seen_at_alla_sua_data(store, clock):
    svc = servizio(FakePort(), store, FakeNotify(), clock)
    asyncio.run(svc.handle_post(post(1, date=NOW - timedelta(hours=3))))
    assert store.last_seen_at(A.id) == NOW - timedelta(hours=3)
    asyncio.run(svc.handle_post(post(2, date=NOW - timedelta(minutes=1))))
    assert store.last_seen_at(A.id) == NOW - timedelta(minutes=1)


def test_riconciliazione_non_rinnova_last_seen_at_e_il_silenzio_scatta(store, clock):
    ultimo = NOW - timedelta(hours=30)
    port, notify = FakePort(), FakeNotify()
    port.metti(post(1, date=ultimo - timedelta(hours=1)), post(2, date=ultimo))
    svc = servizio(port, store, notify, clock)
    for ore in (0, 1, 2):
        clock.now = NOW + timedelta(hours=ore)
        asyncio.run(svc.reconcile_once())
        assert store.last_seen_at(A.id) == ultimo
    allarme = FakeNotify()
    Health(store, allarme, CFG, clock).check_silence()
    assert len(allarme.calls) == 1
    assert "silenzio" in allarme.calls[0]["title"]


def test_update_live_durante_la_riconciliazione_non_raddoppia_l_avviso(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    svc = servizio(port, store, notify, clock)
    p = post(1, canale=B, asin="B0BBBBBBBB")  # B (-1002) viene letto per primo
    port.metti(p)

    async def live():
        await svc.handle_post(p)

    port.durante[A.id] = live  # mentre si legge A, arriva l'update live dello stesso post di B
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 1


def test_stato_persi_corrotto_non_ferma_gli_altri_canali(store, clock, capsys):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    store.set_last_msg_id(B.id, 1, NOW)
    store.set_meta(f"persi:{B.id}", "non-una-data")
    port.metti(post(2, text="post perso, non in tema", canale=B), post(1, canale=A))
    asyncio.run(servizio(port, store, notify, clock).reconcile_once())
    assert len(notify.calls) == 1
    assert "Offerte Tech" in notify.calls[0]["body"]
    assert "Altro canale" in capsys.readouterr().err


def test_riconciliazione_riprova_dopo_bark_giu(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify(result=False)
    port.metti(post(1))
    svc = servizio(port, store, notify, clock)
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 1
    assert store.get_notified(1, "asin:B0ABCDEFGH") is None  # non segnato: Bark non ha consegnato
    notify.result = True
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 2
    assert store.get_notified(1, "asin:B0ABCDEFGH") is not None
    asyncio.run(svc.reconcile_once())  # ora la deduplica tiene zitto
    assert len(notify.calls) == 2
    assert (A.id, CFG.reconcile_limit) in port.letture


def test_riconciliazione_non_riprova_oltre_le_6_ore(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify(result=False)
    port.metti(post(1, date=NOW - timedelta(hours=7)))
    asyncio.run(servizio(port, store, notify, clock).reconcile_once())
    assert notify.calls == []


def test_update_perso_conta_e_avvisa_una_volta_al_giorno(store, clock):
    port, notify = FakePort(), FakeNotify()
    store.set_last_msg_id(A.id, 5, NOW - timedelta(minutes=30))
    port.metti(post(4, text="vecchio"), post(5, text="noto"), post(6, text="perso"), post(7, text="perso"))
    svc = servizio(port, store, notify, clock)
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 1
    c = notify.calls[0]
    assert c["title"] == "Telegram: update persi su Offerte Tech"
    assert "2" in c["body"]
    assert c["source"] == "telegram-salute"
    assert "group" not in c and "level" not in c
    assert store.last_msg_id(A.id) == 7  # recuperato: non si ricontano
    # altri post persi nello stesso giorno: nessun secondo avviso
    clock.now = NOW + timedelta(hours=2)
    port.metti(post(8, text="perso"))
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 1
    # il giorno dopo l'avviso torna
    clock.now = NOW + timedelta(hours=25)
    port.metti(post(9, text="perso"))
    asyncio.run(svc.reconcile_once())
    assert len(notify.calls) == 2


def test_prima_riconciliazione_senza_last_msg_id_non_conta_persi(store, clock):
    port, notify = FakePort(), FakeNotify()
    port.metti(post(3, text="uno"), post(4, text="due"))
    asyncio.run(servizio(port, store, notify, clock).reconcile_once())
    assert notify.calls == []
    assert store.last_msg_id(A.id) == 4


def test_canale_che_fallisce_non_ferma_gli_altri(store, clock, capsys):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    port.errori[A.id] = ValueError("canale lasciato")
    port.metti(post(1, canale=B, asin="B0BBBBBBBB"))
    asyncio.run(servizio(port, store, notify, clock).reconcile_once())
    assert len(notify.calls) == 1
    assert "Altro canale" in notify.calls[0]["body"]
    assert "Offerte Tech" in capsys.readouterr().err


@pytest.mark.parametrize("errore", [FloodWait(30), SessionInvalid("revocata")])
def test_floodwait_o_sessione_ferma_le_letture_ma_avvisa_il_gia_letto(store, clock, errore):
    store.set_canali([A, B, C])
    ordine = [c.id for c in store.list_canali()]
    primo, secondo, _ = ordine
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    port.metti(post(1, canale=next(c for c in (A, B, C) if c.id == primo), asin="B0AAAAAAAA"))
    port.errori[secondo] = errore
    with pytest.raises(type(errore)):
        asyncio.run(servizio(port, store, notify, clock).reconcile_once())
    assert len(notify.calls) == 1  # i post del primo canale sono avvisati comunque
    assert [c for c, _ in port.letture] == [primo, secondo]  # il terzo non viene letto


@pytest.mark.parametrize("errore", [FloodWait(30), SessionInvalid("revocata")])
def test_richiesta_con_floodwait_o_sessione_risponde_e_rilancia(store, clock, errore):
    port = FakePort()

    async def dialogs():
        raise errore

    port.dialogs = dialogs
    svc = servizio(port, store, FakeNotify(), clock)
    rid = store.add_richiesta("canali", {}, NOW)
    with pytest.raises(type(errore)):
        asyncio.run(svc.serve_request_once())
    risposta, messaggio = store.get_risposta(rid)
    assert risposta is None and type(errore).__name__ in messaggio  # tgctl non resta appeso


def test_richiesta_canali_e_prova(store, clock):
    port = FakePort([A, B, C])
    port.metti(
        post(1, text="RAM DDR4 8GB a 30 €", date=NOW - timedelta(hours=30)),  # vecchio, già avvisato
        post(2, text="RAM DDR4 32GB a 120 €"),  # sopra il prezzo massimo
        post(3, text="Mouse a 10 €"),
        post(4, text="DDR4 16GB a 45 €", canale=B, asin="B0BBBBBBBB"))
    notify = FakeNotify()
    svc = servizio(port, store, notify, clock)

    rid = store.add_richiesta("canali", {}, NOW)
    assert asyncio.run(svc.serve_request_once()) is True
    risposta, errore = store.get_risposta(rid)
    assert errore is None
    assert {c["id"] for c in risposta["canali"]} == {A.id, B.id, C.id}
    assert {"id": B.id, "nome": "Altro canale", "username": "altro", "privato": False} in risposta["canali"]
    assert sorted(risposta["seguiti"]) == sorted([A.id, B.id])

    sid = nuova(store)
    store.mark_notified(sid, "asin:B0ABCDEFGH", None, NOW)  # la deduplica non conta
    scheda = {"nome": "prova", "richiedi": [["ddr4"]], "prezzo_max": 50, "canali": None,
              "creata": (NOW + timedelta(days=1)).isoformat()}  # `creata` nel futuro: ignorata
    notificati_prima = store.get_notified(sid, "asin:B0ABCDEFGH")
    rid = store.add_richiesta("prova", {"scheda": scheda, "limit": 10}, NOW)
    assert asyncio.run(svc.serve_request_once()) is True
    risposta, errore = store.get_risposta(rid)
    assert errore is None
    assert risposta["letti"] == 4
    assert sorted((m["canale"], m["msg_id"], m["prezzo"]) for m in risposta["match"]) == [
        ("Altro canale", 4, "45"), ("Offerte Tech", 1, "30")]
    assert all("DDR4" in m["testo"] for m in risposta["match"])
    assert (A.id, 10) in port.letture
    assert notify.calls == []
    assert store.get_notified(sid, "asin:B0ABCDEFGH") == notificati_prima
    assert store.get_notified(sid, "asin:B0BBBBBBBB") is None  # la prova non segna nulla
    assert asyncio.run(svc.serve_request_once()) is False  # niente altro da fare


def test_richiesta_errata_risponde_con_errore(store, clock):
    svc = servizio(FakePort(), store, FakeNotify(), clock)
    r1 = store.add_richiesta("boh", {}, NOW)
    r2 = store.add_richiesta("prova", {"scheda": {"nome": "x"}, "limit": 5}, NOW)
    r3 = store.add_richiesta("prova", {"scheda": {"nome": "x", "richiedi": [["a"]]}, "limit": "tanti"}, NOW)
    for _ in range(3):
        assert asyncio.run(svc.serve_request_once()) is True
    for rid in (r1, r2, r3):
        risposta, errore = store.get_risposta(rid)
        assert risposta is None and errore
    assert "boh" in store.get_risposta(r1)[1]


# prova a vuoto: ogni offerta si stampa una volta sola

def test_prova_a_vuoto_due_riconciliazioni_una_sola_riga(store, clock, capsys):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    port.metti(post(1, date=NOW - timedelta(minutes=1)))
    svc = servizio(port, store, notify, clock, cfg=replace(CFG, modalita_prova=True))
    asyncio.run(svc.reconcile_once())
    clock.now = NOW + timedelta(minutes=15)
    asyncio.run(svc.reconcile_once())
    righe = [r for r in capsys.readouterr().out.splitlines() if r.startswith("PROVA ")]
    assert righe == ["PROVA RAM DDR4 Offerte Tech 1 40"]
    assert notify.calls == [] and store.get_notified(1, "asin:B0ABCDEFGH") is None  # sempre nulla di scritto


def test_prova_a_vuoto_post_live_poi_riletto_una_sola_riga(store, clock, capsys):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    p = post(1, date=NOW - timedelta(seconds=30))
    port.metti(p)
    svc = servizio(port, store, notify, clock, cfg=replace(CFG, modalita_prova=True))
    asyncio.run(svc.handle_post(p))
    asyncio.run(svc.reconcile_once())
    righe = [r for r in capsys.readouterr().out.splitlines() if r.startswith("PROVA ")]
    assert righe == ["PROVA RAM DDR4 Offerte Tech 1 40"]


# post recuperati (catch_up dopo un fermo): buffer e un solo giro dopo la quiete

VECCHIO = NOW - timedelta(hours=1)  # più vecchio di 2 minuti: recuperato, non live


class Pause:
    """`sleep` finto: registra la durata e cede il controllo una volta, senza aspettare."""

    def __init__(self):
        self.durate = []

    async def __call__(self, s):
        self.durate.append(s)
        await asyncio.sleep(0)


async def _gira(n=20):
    for _ in range(n):
        await asyncio.sleep(0)


def recuperati(n, canale=A, data=VECCHIO, primo=1):
    return [post(primo + i, text=f"RAM DDR4 modello {i} a 40 €", canale=canale, date=data, asin=f"B0{i:08d}")
            for i in range(n)]


def test_sette_post_recuperati_un_solo_riepilogo(store, clock):
    nuova(store)
    port, notify, pause = FakePort(), FakeNotify(), Pause()
    svc = Service(port, store, notify, CFG, clock, sleep=pause)

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        await asyncio.sleep(0)
        for p in recuperati(7):  # arrivano tutti di fila, come da catch_up
            await svc.handle_post(p)
        assert notify.calls == []  # niente subito: si aspetta la quiete
        assert store.last_msg_id(A.id) == 7 and store.last_seen_at(A.id) == VECCHIO  # stato aggiornato subito
        await _gira()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert [c["title"] for c in notify.calls] == ["7 offerte nuove"]
    assert svc.quiete_s in pause.durate
    assert all(store.get_notified(1, f"asin:B0{i:08d}") is not None for i in range(7))


def test_due_post_recuperati_due_avvisi_dopo_la_quiete(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    svc = Service(port, store, notify, CFG, clock, sleep=Pause())

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        for p in recuperati(2):
            await svc.handle_post(p)
        assert notify.calls == []
        await _gira()
        assert len(notify.calls) == 2 and not task.done()  # il ciclo resta vivo per il prossimo fermo
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert all("url" in c for c in notify.calls)  # avvisi singoli, con il link


class PausaManuale:
    """`sleep` finto che finisce solo quando il test chiama `scadi`: il tempo lo decide il test."""

    def __init__(self):
        self.durate = []
        self.attesa: asyncio.Future | None = None

    async def __call__(self, s):
        self.durate.append(s)
        self.attesa = asyncio.get_running_loop().create_future()
        await self.attesa

    async def scadi(self):
        assert self.attesa is not None and not self.attesa.done(), "nessuna quiete in corso"
        self.attesa.set_result(None)
        await _gira()


def test_post_che_arrivano_durante_la_quiete_la_allungano(store, clock):
    nuova(store)
    port, notify, pausa = FakePort(), FakeNotify(), PausaManuale()
    svc = Service(port, store, notify, CFG, clock, sleep=pausa)

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        await asyncio.sleep(0)
        for i, p in enumerate(recuperati(7)):
            await svc.handle_post(p)
            if i == 0:
                await _gira()  # parte la quiete
            else:
                await pausa.scadi()  # la quiete finisce, ma intanto è arrivato un altro recuperato: si riparte
            assert notify.calls == []
        await pausa.scadi()  # quiete piena senza arrivi: un solo giro
        assert [c["title"] for c in notify.calls] == ["7 offerte nuove"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert pausa.durate == [svc.quiete_s] * 7


def test_post_live_avvisato_subito(store, clock):
    nuova(store)
    notify = FakeNotify()
    svc = Service(FakePort(), store, notify, CFG, clock, sleep=Pause())
    asyncio.run(svc.handle_post(post(1, date=NOW - timedelta(seconds=30))))  # nessun ciclo di svuotamento acceso
    assert len(notify.calls) == 1 and "url" in notify.calls[0]


def test_post_recuperato_e_riconciliazione_un_solo_avviso(store, clock):
    nuova(store)
    port, notify = FakePort(), FakeNotify()
    p = post(1, date=VECCHIO)
    port.metti(p)
    svc = Service(port, store, notify, CFG, clock, sleep=Pause())

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        await svc.handle_post(p)  # nel buffer
        await svc.reconcile_once()  # il controllo attivo lo rilegge e lo avvisa
        await _gira()  # poi la quiete: il giro del buffer trova l'offerta già avvisata
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert len(notify.calls) == 1


def test_post_recuperati_non_contano_come_update_persi(store, clock):
    port, notify = FakePort(), FakeNotify()
    store.set_last_msg_id(A.id, 5, VECCHIO - timedelta(minutes=5))
    posts = [post(6, text="uno", date=VECCHIO), post(7, text="due", date=VECCHIO)]
    port.metti(*posts)
    svc = Service(port, store, notify, CFG, clock, sleep=Pause())

    async def corsa():
        for p in posts:
            await svc.handle_post(p)  # nel buffer, ma l'id letto sale subito
        await svc.reconcile_once()

    asyncio.run(corsa())
    assert notify.calls == []  # nessun «update persi»: erano arrivati, solo in attesa del giro


def test_arresto_svuota_il_buffer(store, clock):
    nuova(store)
    notify = FakeNotify()
    svc = Service(FakePort(), store, notify, CFG, clock, sleep=PausaManuale())

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        await asyncio.sleep(0)
        await svc.handle_post(post(1, date=VECCHIO))
        await asyncio.sleep(0)  # la quiete è cominciata
        task.cancel()  # arresto prima della fine della quiete
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert len(notify.calls) == 1  # il post in attesa non si perde


def test_svuotamento_guasto_scrive_e_il_ciclo_resta_vivo(store, clock, capsys, monkeypatch):
    import service as modulo

    nuova(store)
    notify = FakeNotify()
    svc = Service(FakePort(), store, notify, CFG, clock, sleep=Pause())
    vera = modulo.evaluate

    def evaluate(p, *a):
        if p.msg_id == 1:
            raise RuntimeError("scheda guasta")
        return vera(p, *a)

    monkeypatch.setattr(modulo, "evaluate", evaluate)

    async def corsa():
        task = asyncio.create_task(svc.ciclo_recuperati())
        for p in recuperati(2):
            await svc.handle_post(p)
        await _gira()
        assert not task.done()  # il servizio non si ferma
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(corsa())
    assert len(notify.calls) == 1  # il post sano è avvisato
    assert "scheda guasta" in capsys.readouterr().err


def test_prova_con_limit_oltre_500_risponde_errore(store, clock):
    port = FakePort()
    svc = servizio(port, store, FakeNotify(), clock)
    scheda = {"nome": "x", "richiedi": [["a"]]}
    troppi = store.add_richiesta("prova", {"scheda": scheda, "limit": 501}, NOW)
    giusti = store.add_richiesta("prova", {"scheda": scheda, "limit": 500}, NOW)
    for _ in range(2):
        asyncio.run(svc.serve_request_once())
    risposta, errore = store.get_risposta(troppi)
    assert risposta is None and "500" in errore
    assert store.get_risposta(giusti)[1] is None
    assert all(limit == 500 for _, limit in port.letture)  # con 501 nessuna lettura


def test_prova_canale_non_leggibile_non_ferma_gli_altri(store, clock):
    port = FakePort()
    port.errori[A.id] = ValueError("entità non in cache")
    port.metti(post(4, text="DDR4 16GB a 45 €", canale=B, asin="B0BBBBBBBB"))
    svc = servizio(port, store, FakeNotify(), clock)
    rid = store.add_richiesta("prova", {"scheda": {"nome": "x", "richiedi": [["ddr4"]]}, "limit": 10}, NOW)
    asyncio.run(svc.serve_request_once())
    risposta, errore = store.get_risposta(rid)
    assert errore is None
    assert [m["msg_id"] for m in risposta["match"]] == [4] and risposta["letti"] == 1
    assert risposta["errori"] == [{"canale": "Offerte Tech", "errore": "ValueError: entità non in cache"}]


@pytest.mark.parametrize("errore", [FloodWait(30), SessionInvalid("revocata")])
def test_prova_floodwait_o_sessione_si_propagano(store, clock, errore):
    port = FakePort()
    port.errori[B.id] = errore  # B è letto per primo
    svc = servizio(port, store, FakeNotify(), clock)
    rid = store.add_richiesta("prova", {"scheda": {"nome": "x", "richiedi": [["ddr4"]]}, "limit": 10}, NOW)
    with pytest.raises(type(errore)):
        asyncio.run(svc.serve_request_once())
    assert type(errore).__name__ in store.get_risposta(rid)[1]
    assert len(port.letture) == 1  # dopo un FloodWait nessun'altra lettura
