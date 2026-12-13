import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from scheda import scheda_from_json
from store import Canale, Notified, Store

T0 = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)


def scheda(nome="ram", **extra):
    data = {"nome": nome, "prezzo_max": "50.5", "richiedi": [["ddr4"], ["16gb", "16 gb"]],
            "escludi": ["rotto"], "canali": [1, 2]}
    data.update(extra)
    return scheda_from_json(data)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "telegram.db")


def test_add_scheda_imposta_creata_e_roundtrip(store):
    sid = store.add_scheda(scheda(), T0)
    s = store.get_scheda(sid)
    assert s.id == sid
    assert s.creata == T0
    assert s.prezzo_max == Decimal("50.5")
    assert s.richiedi == (("ddr4",), ("16gb", "16 gb"))
    assert s.escludi == ("rotto",)
    assert s.canali == (1, 2)
    assert s.attiva is True


def test_creata_della_scheda_in_ingresso_viene_sovrascritta(store):
    sid = store.add_scheda(scheda(creata="2020-01-01T00:00:00+00:00"), T0)
    assert store.get_scheda(sid).creata == T0


def test_date_senza_fuso_rifiutate(store):
    naive = datetime(2026, 12, 13, 10, 0)
    with pytest.raises(ValueError):
        store.add_scheda(scheda(), naive)
    with pytest.raises(ValueError):
        store.mark_notified(1, "k", None, naive)
    with pytest.raises(ValueError):
        store.set_last_msg_id(1, 5, naive)
    with pytest.raises(ValueError):
        store.add_richiesta("t", {}, naive)


def test_get_scheda_inesistente(store):
    with pytest.raises(KeyError):
        store.get_scheda(99)


def test_update_scheda(store):
    sid = store.add_scheda(scheda(), T0)
    s = store.get_scheda(sid)
    store.update_scheda(replace(s, nome="ssd", prezzo_max=None))
    nuova = store.get_scheda(sid)
    assert nuova.nome == "ssd"
    assert nuova.prezzo_max is None
    assert nuova.creata == T0
    with pytest.raises(KeyError):
        store.update_scheda(replace(s, id=99))
    with pytest.raises(KeyError):
        store.update_scheda(replace(s, id=None))


def test_list_schede_only_active_esclude_le_spente(store):
    a = store.add_scheda(scheda("a"), T0)
    b = store.add_scheda(scheda("b"), T0)
    store.set_attiva(b, False)
    assert [s.id for s in store.list_schede()] == [a, b]
    assert [s.id for s in store.list_schede(only_active=True)] == [a]
    assert store.get_scheda(b).attiva is False
    store.set_attiva(b, True)
    assert [s.id for s in store.list_schede(only_active=True)] == [a, b]
    with pytest.raises(KeyError):
        store.set_attiva(99, False)


def test_notified_none_distinto_da_mai_avvisato(store):
    assert store.get_notified(1, "k") is None
    store.mark_notified(1, "k", None, T0)
    assert store.get_notified(1, "k") == Notified(None, T0)


def test_notified_prezzo_decimale_e_aggiornamento(store):
    store.mark_notified(1, "k", Decimal("19.90"), T0)
    assert store.get_notified(1, "k") == Notified(Decimal("19.90"), T0)
    later = T0 + timedelta(hours=1)
    store.mark_notified(1, "k", Decimal("15"), later)
    assert store.get_notified(1, "k") == Notified(Decimal("15"), later)
    assert store.get_notified(2, "k") is None


def test_set_canali_sostituisce(store):
    assert store.list_canali() == []
    a = Canale(1, "Uno", "uno", False)
    b = Canale(2, "Due", None, True)
    c = Canale(3, "Tre", "tre", False)
    store.set_canali([a, b])
    assert store.list_canali() == [a, b]
    store.set_canali([c])
    assert store.list_canali() == [c]
    store.set_canali([])
    assert store.list_canali() == []


def test_last_msg_id_monotono(store):
    assert store.last_msg_id(1) is None
    assert store.last_seen_at(1) is None
    store.set_last_msg_id(1, 10, T0)
    store.set_last_msg_id(1, 7, T0 + timedelta(minutes=1))
    assert store.last_msg_id(1) == 10
    store.set_last_msg_id(1, 12, T0 + timedelta(minutes=2))
    assert store.last_msg_id(1) == 12
    assert store.last_seen_at(1) == T0 + timedelta(minutes=2)
    assert store.last_msg_id(2) is None


def test_touch_seen_non_crea_ne_cambia_last_msg_id(store):
    store.touch_seen(1, T0)
    assert store.last_msg_id(1) is None
    assert store.last_seen_at(1) == T0
    store.set_last_msg_id(1, 4, T0 + timedelta(minutes=1))  # da riga senza id a riga con id
    store.touch_seen(1, T0 + timedelta(minutes=2))
    assert store.last_msg_id(1) == 4
    assert store.last_seen_at(1) == T0 + timedelta(minutes=2)


def test_seen_at_monotono(store):
    store.set_last_msg_id(1, 10, T0 + timedelta(hours=5))
    store.set_last_msg_id(1, 11, T0)  # data più vecchia: l'id sale, la data no
    assert store.last_msg_id(1) == 11
    assert store.last_seen_at(1) == T0 + timedelta(hours=5)
    store.touch_seen(1, T0 + timedelta(hours=1))
    assert store.last_seen_at(1) == T0 + timedelta(hours=5)
    # anche con formati diversi (con e senza microsecondi) il confronto è sulle date
    store.touch_seen(1, T0 + timedelta(hours=5, microseconds=1))
    assert store.last_seen_at(1) == T0 + timedelta(hours=5, microseconds=1)
    store.touch_seen(1, T0 + timedelta(hours=5))
    assert store.last_seen_at(1) == T0 + timedelta(hours=5, microseconds=1)
    store.touch_seen(2, T0 + timedelta(hours=1))
    store.touch_seen(2, T0)
    assert store.last_seen_at(2) == T0 + timedelta(hours=1)


def test_meta(store):
    assert store.get_meta("x") is None
    store.set_meta("x", "1")
    store.set_meta("x", "2")
    assert store.get_meta("x") == "2"


def test_richieste_fifo_e_risposta(store):
    assert store.next_richiesta() is None
    r1 = store.add_richiesta("canali", {"a": 1}, T0)
    r2 = store.add_richiesta("test", {"b": [2]}, T0)
    assert store.get_risposta(r1) is None
    assert store.next_richiesta() == (r1, "canali", {"a": 1})
    store.rispondi(r1, risposta={"ok": True})
    assert store.get_risposta(r1) == ({"ok": True}, None)
    assert store.next_richiesta() == (r2, "test", {"b": [2]})
    assert store.get_risposta(r2) is None
    store.rispondi(r2, errore="non riuscito")
    assert store.get_risposta(r2) == (None, "non riuscito")
    assert store.next_richiesta() is None
    with pytest.raises(KeyError):
        store.rispondi(99, risposta={})
    assert store.get_risposta(99) is None


def test_rispondi_senza_nulla_conta_come_risposta(store):
    r = store.add_richiesta("t", {}, T0)
    store.rispondi(r)
    assert store.get_risposta(r) == (None, None)
    assert store.next_richiesta() is None


def test_dati_persistono_alla_riapertura(tmp_path):
    path = tmp_path / "t.db"
    Store(path).set_meta("k", "v")
    assert Store(path).get_meta("k") == "v"


def test_wal_e_busy_timeout(store):
    assert store.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert store.db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_due_store_sullo_stesso_file(tmp_path):
    path = tmp_path / "t.db"
    scrittore, lettore = Store(path), Store(path)
    sid = scrittore.add_scheda(scheda(), T0)
    assert lettore.get_scheda(sid).nome == "ram"
    scrittore.set_meta("k", "v")
    assert lettore.get_meta("k") == "v"
    rid = lettore.add_richiesta("t", {"x": 1}, T0)
    assert scrittore.next_richiesta() == (rid, "t", {"x": 1})

    errori = []

    def scrivi():
        try:
            s = Store(path)
            for i in range(200):
                s.set_last_msg_id(1, i, T0)
                s.set_meta("n", str(i))
        except Exception as e:  # noqa: BLE001
            errori.append(e)

    def leggi():
        try:
            s = Store(path)
            for _ in range(200):
                s.last_msg_id(1)
                s.get_meta("n")
                s.set_meta("lettore", "1")
        except Exception as e:  # noqa: BLE001
            errori.append(e)

    ts = [threading.Thread(target=scrivi), threading.Thread(target=leggi)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errori == []
    assert scrittore.last_msg_id(1) == 199
