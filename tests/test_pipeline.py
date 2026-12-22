"""Pipeline di decisione: età, schede, deduplica, consegna (con un `notify` finto)."""

import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from config import Config
from pipeline import Match, deliver, evaluate, would_match
from post import Post, dedup_key, offer_url, post_link
from scheda import Scheda
from store import Store

RADICE = Path(__file__).resolve().parent.parent
if str(RADICE) not in sys.path:
    sys.path.insert(0, str(RADICE))

import notify

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
CFG = Config()


class FakeNotify:
    """Registra le chiamate; `result` decide se Bark «consegna»."""

    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def __call__(self, title, body, **kw):
        self.calls.append({"title": title, "body": body, **kw})
        return self.result


class PostFinto:
    """Registra i payload che `notify` manderebbe a Bark, senza rete."""

    def __init__(self):
        self.chiamate = []

    def __call__(self, url, payload, timeout):
        self.chiamate.append(payload)


@pytest.fixture
def store(tmp_path: Path):
    return Store(tmp_path / "t.db")


def nuova(store, nome="RAM DDR4", richiedi=(("ddr4",),), prezzo_max=None, canali=None, creata=None, **kw):
    s = Scheda(id=None, nome=nome, prezzo_max=prezzo_max, richiedi=richiedi, escludi=kw.pop("escludi", ()),
               canali=canali, **kw)
    sid = store.add_scheda(s, creata or NOW - timedelta(days=1))
    return store.get_scheda(sid)


def post(msg_id=1, text="RAM DDR4 16GB a 40 €", channel=-1001, name="Offerte Tech", date=None,
         urls=("https://www.amazon.it/dp/B0ABCDEFGH?tag=x",), edited=False):
    return Post(channel_id=channel, channel_name=name, channel_username=None, msg_id=msg_id,
                date=date or NOW - timedelta(minutes=10), text=text, urls=urls, edited=edited)


def giro(p, store, notify, cfg=CFG, now=NOW):
    """evaluate + deliver per un post, come fa il servizio."""
    ms = evaluate(p, store, now, cfg)
    return deliver([(p, ms)] if ms else [], store, notify, now, cfg)


def test_stessa_offerta_in_due_canali_un_solo_avviso(store):
    nuova(store)
    n = FakeNotify()
    a = post(1, channel=-1001, urls=("https://www.amazon.it/dp/B0ABCDEFGH?tag=x",))
    b = post(7, channel=-1002, name="Altro canale", urls=("https://amazon.it/dp/B0ABCDEFGH/ref=zz",))
    assert dedup_key(a) == dedup_key(b)
    assert giro(a, store, n) == 1
    assert giro(b, store, n) == 0
    assert len(n.calls) == 1


def test_stessa_offerta_nello_stesso_giro_un_solo_avviso(store):
    nuova(store)
    n = FakeNotify()
    a = post(1, channel=-1001)
    b = post(7, channel=-1002, name="Altro canale")
    batch = [(p, evaluate(p, store, NOW, CFG)) for p in (a, b)]
    assert deliver(batch, store, n, NOW, CFG) == 1
    assert len(n.calls) == 1


def test_post_piu_vecchio_di_6_ore_scartato_anche_se_modificato(store):
    nuova(store)
    vecchio = post(date=NOW - timedelta(hours=7), edited=True, text="RAM DDR4 a 30 €")
    assert evaluate(vecchio, store, NOW, CFG) == []
    # il limite è sulla data originale: 6 ore esatte passano, un secondo in più no
    assert evaluate(post(date=NOW - timedelta(hours=6)), store, NOW, CFG)
    assert evaluate(post(date=NOW - timedelta(hours=6, seconds=1)), store, NOW, CFG) == []


def test_modifica_entro_6_ore_con_ribasso_10_percento_riavvisa(store):
    nuova(store)
    n = FakeNotify()
    assert giro(post(text="RAM DDR4 a 100 €"), store, n) == 1
    modificato = post(text="RAM DDR4 a 90 €", edited=True)  # esattamente -10%
    assert giro(modificato, store, n) == 1
    assert len(n.calls) == 2
    assert store.get_notified(1, dedup_key(modificato)).price == Decimal("90")


def test_modifica_entro_6_ore_senza_ribasso_tace(store):
    nuova(store)
    n = FakeNotify()
    assert giro(post(text="RAM DDR4 a 100 €"), store, n) == 1
    for testo in ("RAM DDR4 a 91 €", "RAM DDR4 a 100 €", "RAM DDR4 a 120 €"):
        assert giro(post(text=testo, edited=True), store, n) == 0
    assert len(n.calls) == 1


def test_scheda_nuova_non_guarda_indietro(store):
    nuova(store, creata=NOW - timedelta(minutes=5))
    prima = post(date=NOW - timedelta(minutes=6))
    dopo = post(msg_id=2, date=NOW - timedelta(minutes=4), urls=("https://example.com/altro",))
    assert evaluate(prima, store, NOW, CFG) == []
    assert len(evaluate(dopo, store, NOW, CFG)) == 1


def test_bark_giu_non_segna(store):
    nuova(store)
    p = post()
    assert giro(p, store, FakeNotify(result=False)) == 0
    assert store.get_notified(1, dedup_key(p)) is None
    n = FakeNotify(result=True)  # il controllo successivo la riprova
    assert giro(p, store, n) == 1
    assert store.get_notified(1, dedup_key(p)) is not None
    assert len(n.calls) == 1


def test_prezzo_non_letto_avvisa_una_volta_con_etichetta(store):
    nuova(store, prezzo_max=Decimal("50"))
    n = FakeNotify()
    p = post(text="RAM DDR4 16GB offerta lampo")
    assert giro(p, store, n) == 1
    assert n.calls[0]["title"] == "RAM DDR4 · prezzo non letto"
    assert store.get_notified(1, dedup_key(p)).price is None
    assert giro(replace(p, edited=True), store, n) == 0
    # già avvisato con un prezzo e ora non letto: tace; viceversa idem
    q = post(msg_id=2, text="RAM DDR4 a 40 €", urls=("https://example.com/b",))
    assert giro(q, store, n) == 1
    assert giro(replace(q, text="RAM DDR4 super prezzo", edited=True), store, n) == 0
    assert len(n.calls) == 2


def test_una_notifica_per_piu_schede(store):
    nuova(store, nome="RAM DDR4")
    nuova(store, nome="Kit 16GB", richiedi=(("16gb",),))
    nuova(store, nome="Solo SSD", richiedi=(("ssd",),))
    n = FakeNotify()
    p = post(text="RAM DDR4 16GB a 40 €")
    assert giro(p, store, n) == 1
    assert len(n.calls) == 1
    c = n.calls[0]
    assert c["title"] == "RAM DDR4, Kit 16GB · 40 €"
    assert c["source"] == "offerte"
    assert "group" not in c and "level" not in c
    assert c["url"] == offer_url(p)
    assert "Offerte Tech" in c["body"] and "RAM DDR4 16GB a 40 €" in c["body"]
    assert store.get_notified(1, dedup_key(p)) and store.get_notified(2, dedup_key(p))
    assert store.get_notified(3, dedup_key(p)) is None


def test_riepilogo_oltre_5(store, tmp_path):
    nuova(store)
    posts = [post(i, text=f"RAM DDR4 modello {i} a {30 + i} €", urls=(f"https://example.com/{i}",))
             for i in range(1, 7)]
    batch = [(p, evaluate(p, store, NOW, CFG)) for p in posts]

    giu = FakeNotify(result=False)
    assert deliver(batch, store, giu, NOW, CFG) == 0
    assert len(giu.calls) == 1
    assert all(store.get_notified(1, dedup_key(p)) is None for p in posts)

    n = FakeNotify()
    assert deliver(batch, store, n, NOW, CFG) == 1
    assert len(n.calls) == 1
    c = n.calls[0]
    assert "url" not in c or c["url"] is None
    assert c["title"] == "6 offerte nuove"
    assert c["source"] == "offerte"
    assert "group" not in c and "level" not in c
    assert all(store.get_notified(1, dedup_key(p)) is not None for p in posts)

    # con esattamente 5 post nessun riepilogo: un avviso a testa
    store2 = Store(tmp_path / "b.db")
    nuova(store2)
    n5 = FakeNotify()
    cinque = [(p, evaluate(p, store2, NOW, CFG)) for p in posts[:5]]
    assert deliver(cinque, store2, n5, NOW, CFG) == 5
    assert len(n5.calls) == 5


def test_corpo_multibyte_sotto_4096_byte(store):
    nuova(store, nome="Offerta " + "è" * 400)
    n = FakeNotify()
    testo = "RAM DDR4 " + "🔥€ è漢字 " * 2000 + " a 40 €"
    assert len(testo) > 10_000
    p = post(text=testo, name="Canale " + "🔥" * 600)
    assert giro(p, store, n) == 1
    c = n.calls[0]
    assert len((c["title"] + c["body"]).encode()) < 4096
    assert 300 < len(c["body"]) < 700  # ≈ body_chars, non il post intero

    # anche il riepilogo resta sotto il limite
    posts = [post(i, text=testo, name="Canale " + "🔥" * 600, urls=(f"https://example.com/{i}",))
             for i in range(1, 30)]
    n2 = FakeNotify()
    batch = [(q, evaluate(q, store, NOW, CFG)) for q in posts]
    assert deliver(batch, store, n2, NOW, CFG) == 1
    c = n2.calls[0]
    assert len((c["title"] + c["body"]).encode()) < 4096


def test_pipeline_payload_completo(store):
    """Il payload reale (titolo/corpo della pipeline, stile del catalogo e URL lungo) resta entro 4096 byte."""
    nuova(store)
    url_lungo = "https://www.amazon.it/dp/B0ABCDEFGH?tag=" + "x" * 180
    p = post(text="RAM DDR4 " + "a" * 5000 + " a 40 €", urls=(url_lungo,))
    cfg = replace(CFG, body_chars=5000)  # corpo lungo fino a _LIMITE_BYTE
    inviati, post_finto = [], PostFinto()
    env = {"BARK_KEY": "chiave-di-prova", "NOTIFY_ICONS_BASE": "https://esempio.invalid/icone"}

    def consegna(titolo, corpo, **extra):
        inviati.append((titolo, corpo, extra))
        return notify.notify(titolo, corpo, env=env, post=post_finto, sleep=lambda _: None, **extra)

    assert giro(p, store, consegna, cfg) == 1
    (titolo, corpo, extra), = inviati
    (payload,) = post_finto.chiamate
    assert extra == {"source": "offerte", "url": url_lungo}
    assert payload["title"] == titolo and payload["body"] == corpo and payload["url"] == url_lungo
    assert len(json.dumps(payload).encode("utf-8")) <= notify.LIMITE_PAYLOAD


def test_post_senza_testo_ne_url_non_solleva(store):
    nuova(store)
    vuoto = post(text="", urls=())
    assert evaluate(vuoto, store, NOW, CFG) == []
    assert would_match(nuova(store, richiedi=(("ddr4",),)), vuoto) == (False, None)
    # consegna diretta di un post muto: l'avviso ha il link al post
    s = store.get_scheda(1)
    n = FakeNotify()
    assert deliver([(vuoto, [Match(s, None, dedup_key(vuoto))])], store, n, NOW, CFG) == 1
    assert n.calls[0]["url"] == post_link(vuoto)
    assert n.calls[0]["title"] == "RAM DDR4 · prezzo non letto"


def test_prova_a_vuoto_non_notifica_non_segna_e_stampa(store, capsys):
    nuova(store)
    cfg = replace(CFG, modalita_prova=True)
    n = FakeNotify()
    p = post(msg_id=42, text="RAM DDR4 a 39,90 €")
    assert giro(p, store, n, cfg) == 0
    assert n.calls == []
    assert store.get_notified(1, dedup_key(p)) is None
    out = capsys.readouterr().out
    assert out.splitlines() == ["PROVA RAM DDR4 Offerte Tech 42 39.90"]


def test_prova_a_vuoto_con_gia_stampati_stampa_ogni_coppia_una_volta(store, capsys):
    nuova(store)
    cfg = replace(CFG, modalita_prova=True)
    p = post(msg_id=42, text="RAM DDR4 a 39,90 €")
    ms = evaluate(p, store, NOW, cfg)
    stampati = set()
    for _ in range(3):
        assert deliver([(p, ms)], store, FakeNotify(), NOW, cfg, gia_stampati=stampati) == 0
    assert capsys.readouterr().out.splitlines() == ["PROVA RAM DDR4 Offerte Tech 42 39.90"]
    assert stampati == {(1, dedup_key(p))}
    assert store.get_notified(1, dedup_key(p)) is None


def test_would_match_ignora_creata_eta_e_dedup(store):
    s = nuova(store, prezzo_max=Decimal("50"), canali=(-1001,), creata=NOW + timedelta(days=1))
    vecchio = post(date=NOW - timedelta(days=30), text="RAM DDR4 a 60 € ora 45 €")
    assert would_match(s, vecchio) == (True, Decimal("45"))
    assert would_match(s, post(text="RAM DDR4 a 80 €")) == (False, Decimal("80"))
    assert would_match(s, post(channel=-1002)) == (False, Decimal("40"))
    assert would_match(s, post(text="RAM DDR4")) == (True, None)


def test_config_from_env():
    c = Config.from_env({})
    assert c.max_age == timedelta(hours=6) and c.ribasso_min == Decimal("0.10")
    assert c.riepilogo_oltre == 5 and c.reconcile_every == timedelta(minutes=15) and c.reconcile_limit == 5
    assert c.silenzio == timedelta(hours=24) and c.flood_alert_s == 300 and c.body_chars == 400
    assert c.modalita_prova is False
    assert (c.gatus_url, c.gatus_token, c.api_id, c.api_hash) == (None, None, None, None)

    c = Config.from_env({
        "TG_API_ID": "12345", "TG_API_HASH": "abc", "TG_DATA": "/tmp/tg", "MODALITA_PROVA": "1",
        "TG_MAX_AGE_HOURS": "3", "TG_RIBASSO_MIN": "0.2", "TG_RECONCILE_MIN": "30", "TG_SILENZIO_ORE": "12",
        "GATUS_URL": "http://gatus:8082", "GATUS_PUSH_TOKEN": "tok"})
    assert c.api_id == 12345 and c.api_hash == "abc" and c.data_dir == Path("/tmp/tg")
    assert c.modalita_prova is True and c.max_age == timedelta(hours=3) and c.ribasso_min == Decimal("0.2")
    assert c.reconcile_every == timedelta(minutes=30) and c.silenzio == timedelta(hours=12)
    assert (c.gatus_url, c.gatus_token) == ("http://gatus:8082", "tok")

    c = Config.from_env({"TG_API_ID": "CHANGEME", "TG_API_HASH": "CHANGEME", "GATUS_PUSH_TOKEN": "  ",
                         "GATUS_URL": "CHANGEME", "MODALITA_PROVA": "0"})
    assert (c.api_id, c.api_hash, c.gatus_token, c.gatus_url) == (None, None, None, None)
    assert c.modalita_prova is False
    with pytest.raises(ValueError, match="TG_MAX_AGE_HOURS"):
        Config.from_env({"TG_MAX_AGE_HOURS": "boh"})


@pytest.mark.parametrize("chiave, valore", [
    ("TG_RIBASSO_MIN", "10"), ("TG_RIBASSO_MIN", "1"), ("TG_RIBASSO_MIN", "0"), ("TG_RIBASSO_MIN", "-0.1"),
    ("TG_RIBASSO_MIN", "NaN"),
    ("TG_MAX_AGE_HOURS", "0"), ("TG_MAX_AGE_HOURS", "-1"), ("TG_MAX_AGE_HOURS", "inf"), ("TG_MAX_AGE_HOURS", "nan"),
    ("TG_RECONCILE_MIN", "0"), ("TG_RECONCILE_MIN", "-15"), ("TG_RECONCILE_MIN", "4.9"),
    ("TG_RECONCILE_MIN", "inf"),
    ("TG_SILENZIO_ORE", "0"), ("TG_SILENZIO_ORE", "-2"), ("TG_SILENZIO_ORE", "inf"),
])
def test_config_from_env_fuori_dai_limiti(chiave, valore):
    with pytest.raises(ValueError, match=chiave):
        Config.from_env({chiave: valore})


def test_config_from_env_ai_limiti_ammessi():
    c = Config.from_env({"TG_RIBASSO_MIN": "0,05", "TG_MAX_AGE_HOURS": "0.5", "TG_RECONCILE_MIN": "5",
                         "TG_SILENZIO_ORE": "1"})
    assert c.ribasso_min == Decimal("0.05") and c.max_age == timedelta(minutes=30)
    assert c.reconcile_every == timedelta(minutes=5) and c.silenzio == timedelta(hours=1)
