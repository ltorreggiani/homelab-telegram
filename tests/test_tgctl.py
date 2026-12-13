"""tgctl: sottocomandi, codici di uscita e dialogo con il servizio (finto) tramite la tabella delle richieste."""

import io
import json
from datetime import datetime, timezone

import pytest

import tgctl
from store import Canale, Store

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
SCHEDA = {"nome": "RAM DDR4", "prezzo_max": "30", "richiedi": [["ram", "memoria"], ["ddr4"]],
          "escludi": ["usato"], "canali": None}
A = Canale(-1001, "Offerte Tech", None, False)
B = Canale(-1002, "Altro canale", "altro", True)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "telegram.db")


def esegui(store, argv, stdin="", wait=None, clock=lambda: NOW):
    """Lancia main con stdin e stdout finti; torna (codice, testo stampato)."""
    out = io.StringIO()
    kwargs = {} if wait is None else {"wait": wait}
    codice = tgctl.main(argv, stdin=io.StringIO(stdin), out=out, store=store, clock=clock, **kwargs)
    return codice, out.getvalue()


def scheda_json(**cambi):
    return json.dumps({**SCHEDA, **cambi})


def serve(risposta=None, errore=None):
    """`wait` finto: il «servizio» risponde alla richiesta appena creata; ricorda tipo e payload."""
    visto = {}

    def wait(store, id):
        riga = store.db.execute("SELECT tipo, payload FROM richieste WHERE id=?", (id,)).fetchone()
        visto["tipo"], visto["payload"] = riga[0], json.loads(riga[1])
        store.rispondi(id, risposta, errore)
        return store.get_risposta(id)

    wait.visto = visto
    return wait


def nessuna_risposta(store, id):
    return None


# nuova, elenco, mostra

def test_nuova_stampa_id_e_salva_con_creata(store):
    codice, out = esegui(store, ["nuova"], scheda_json())
    assert (codice, out.strip()) == (0, "1")
    s = store.get_scheda(1)
    assert s.nome == "RAM DDR4" and s.creata == NOW and s.attiva
    assert esegui(store, ["nuova"], scheda_json(nome="Secondo"))[1].strip() == "2"


def test_nuova_scheda_non_valida_esce_con_2_e_nomina_il_campo(store):
    codice, out = esegui(store, ["nuova"], json.dumps({"nome": "x", "richiedi": []}))
    assert codice == 2 and "richiedi" in out
    codice, out = esegui(store, ["nuova"], scheda_json(prezzo_max="tanto"))
    assert codice == 2 and "prezzo_max" in out
    assert store.list_schede() == []


def test_nuova_con_chiave_sconosciuta_esce_con_2_e_la_nomina(store):
    codice, out = esegui(store, ["nuova"], scheda_json(prezo_max="30"))
    assert codice == 2 and "prezo_max" in out
    assert store.list_schede() == []


def test_json_non_valido_o_non_oggetto(store):
    codice, out = esegui(store, ["nuova"], "{non json")
    assert codice == 2 and "JSON" in out
    codice, out = esegui(store, ["nuova"], "[1, 2]")
    assert codice == 2 and "oggetto" in out
    assert store.list_schede() == []


def test_elenco_una_riga_per_scheda(store):
    store.set_canali([A, B])
    esegui(store, ["nuova"], scheda_json())
    esegui(store, ["nuova"], scheda_json(nome="Senza limite", prezzo_max=None, canali=[-1001, -1002]))
    esegui(store, ["spegni", "2"])
    codice, out = esegui(store, ["elenco"])
    assert codice == 0
    assert out.splitlines() == [
        "1 · attiva · RAM DDR4 · 30 € · tutti i canali",
        "2 · spenta · Senza limite · nessun prezzo massimo · Offerte Tech, Altro canale",
    ]


def test_elenco_vuoto(store):
    assert esegui(store, ["elenco"]) == (0, "nessuna scheda\n")


def test_mostra_stampa_il_json_della_scheda(store):
    esegui(store, ["nuova"], scheda_json())
    codice, out = esegui(store, ["mostra", "1"])
    assert codice == 0
    dati = json.loads(out)
    assert dati["nome"] == "RAM DDR4" and dati["prezzo_max"] == "30" and dati["attiva"] is True
    assert dati["creata"] == NOW.isoformat()


@pytest.mark.parametrize("cmd", ["mostra", "spegni", "riattiva", "modifica"])
def test_id_sconosciuto_esce_con_2(store, cmd):
    codice, out = esegui(store, [cmd, "99"], scheda_json())
    assert codice == 2 and "99" in out and "sconosciuta" in out


def test_spegni_e_riattiva(store):
    esegui(store, ["nuova"], scheda_json())
    assert esegui(store, ["spegni", "1"])[0] == 0
    assert not store.get_scheda(1).attiva
    assert esegui(store, ["riattiva", "1"])[0] == 0
    assert store.get_scheda(1).attiva


# modifica

def test_modifica_tiene_creata_e_stato_attiva(store):
    esegui(store, ["nuova"], scheda_json(), clock=lambda: NOW)
    esegui(store, ["spegni", "1"])
    piu_tardi = datetime(2026, 12, 20, tzinfo=timezone.utc)
    codice, _ = esegui(store, ["modifica", "1"],
                       scheda_json(nome="RAM nuova", prezzo_max="25", creata="2030-01-01T00:00:00+00:00", attiva=True),
                       clock=lambda: piu_tardi)
    assert codice == 0
    s = store.get_scheda(1)
    assert s.nome == "RAM nuova" and str(s.prezzo_max) == "25"
    assert s.creata == NOW  # non guarda indietro: la data originale resta
    assert not s.attiva


def test_modifica_non_valida_non_cambia_nulla(store):
    esegui(store, ["nuova"], scheda_json())
    codice, out = esegui(store, ["modifica", "1"], scheda_json(escludi="usato"))
    assert codice == 2 and "escludi" in out
    assert store.get_scheda(1).nome == "RAM DDR4"


# canali

RISPOSTA_CANALI = {"canali": [{"id": -1001, "nome": "Offerte Tech", "username": None, "privato": False},
                              {"id": -1002, "nome": "Altro canale", "username": "altro", "privato": True},
                              {"id": -1003, "nome": "Terzo", "username": None, "privato": False}],
                   "seguiti": [-1001]}


def test_canali_chiede_al_servizio_e_stampa(store):
    wait = serve(RISPOSTA_CANALI)
    codice, out = esegui(store, ["canali"], wait=wait)
    assert codice == 0 and wait.visto["tipo"] == "canali"
    assert out.splitlines() == [
        "-1001 · Offerte Tech · pubblico · seguito",
        "-1002 · Altro canale · privato · non seguito",
        "-1003 · Terzo · pubblico · non seguito",
    ]


def test_canali_senza_risposta_esce_con_1(store):
    codice, out = esegui(store, ["canali"], wait=nessuna_risposta)
    assert codice == 1 and "il servizio non risponde: è fermo?" in out


def test_canali_con_errore_del_servizio_esce_con_1(store):
    codice, out = esegui(store, ["canali"], wait=serve(errore="FloodWait: 300 s"))
    assert codice == 1 and "FloodWait" in out


def test_salva_usa_solo_gli_id_dell_ultima_risposta(store):
    esegui(store, ["canali"], wait=serve(RISPOSTA_CANALI))
    codice, out = esegui(store, ["canali", "--salva", "-1002,-1003"])
    assert codice == 0
    assert sorted(store.list_canali(), key=lambda c: c.id) == [
        Canale(-1003, "Terzo", None, False), Canale(-1002, "Altro canale", "altro", True)]
    # sostituisce l'insieme, non lo accumula
    assert esegui(store, ["canali", "--salva=-1001"])[0] == 0
    assert store.list_canali() == [A]


def test_salva_con_id_sconosciuto_non_salva_nulla(store):
    store.set_canali([A])
    esegui(store, ["canali"], wait=serve(RISPOSTA_CANALI))
    codice, out = esegui(store, ["canali", "--salva", "-1002,-9999"])
    assert codice == 2 and "-9999" in out
    assert store.list_canali() == [A]


def test_salva_senza_aver_chiesto_i_canali_esce_con_2(store):
    codice, out = esegui(store, ["canali", "--salva", "-1001"])
    assert codice == 2 and "canali" in out
    assert store.list_canali() == []


def test_salva_id_non_numerico_o_vuoto(store):
    esegui(store, ["canali"], wait=serve(RISPOSTA_CANALI))
    assert esegui(store, ["canali", "--salva", "abc"])[0] == 2
    assert esegui(store, ["canali", "--salva", ""])[0] == 2
    assert store.list_canali() == []


def test_salva_senza_servizio_funziona_con_la_risposta_ricordata(store):
    esegui(store, ["canali"], wait=serve(RISPOSTA_CANALI))
    assert esegui(store, ["canali", "--salva", "-1001"], wait=nessuna_risposta)[0] == 0


# prova

RISPOSTA_PROVA = {"match": [{"canale": "Offerte Tech", "msg_id": 7, "prezzo": "24.90",
                             "testo": "Kit RAM DDR4\n16GB  a 24,90"},
                            {"canale": "Altro canale", "msg_id": 9, "prezzo": None, "testo": "RAM DDR4"}],
                  "letti": 40}


def test_prova_manda_la_scheda_e_stampa_i_match(store):
    wait = serve(RISPOSTA_PROVA)
    codice, out = esegui(store, ["prova"], scheda_json(), wait=wait)
    assert codice == 0
    assert wait.visto["tipo"] == "prova"
    assert wait.visto["payload"]["limit"] == 200
    assert wait.visto["payload"]["scheda"]["nome"] == "RAM DDR4"
    assert out.splitlines() == [
        "Offerte Tech · #7 · 24.90 € · Kit RAM DDR4 16GB a 24,90",
        "Altro canale · #9 · prezzo non trovato · RAM DDR4",
        "letti 40 post, 2 corrispondenze",
    ]
    assert store.list_schede() == []


def test_prova_stampa_i_canali_non_leggibili(store):
    risposta = {**RISPOSTA_PROVA, "errori": [{"canale": "Offerte Tech", "errore": "ValueError: entità non in cache"}]}
    codice, out = esegui(store, ["prova"], scheda_json(), wait=serve(risposta))
    assert codice == 0
    assert "canale Offerte Tech non leggibile: ValueError: entità non in cache" in out.splitlines()
    assert out.splitlines()[-1] == "letti 40 post, 2 corrispondenze"


def test_prova_con_limit(store):
    wait = serve({"match": [], "letti": 3})
    codice, out = esegui(store, ["prova", "--limit", "20"], scheda_json(), wait=wait)
    assert codice == 0 and wait.visto["payload"]["limit"] == 20
    assert out.strip() == "letti 3 post, 0 corrispondenze"


@pytest.mark.parametrize("limit", ["0", "-3", "501"])
def test_prova_limit_non_valido(store, limit):
    codice, out = esegui(store, ["prova", "--limit", limit], scheda_json(), wait=serve({}))
    assert codice == 2
    assert store.db.execute("SELECT COUNT(*) FROM richieste").fetchone()[0] == 0  # nessuna richiesta al servizio
    if limit == "501":
        assert "--limit massimo 500" in out


def test_prova_limit_massimo_ammesso(store):
    wait = serve({"match": [], "letti": 0})
    assert esegui(store, ["prova", "--limit", "500"], scheda_json(), wait=wait)[0] == 0
    assert wait.visto["payload"]["limit"] == 500


def test_prova_scheda_non_valida_non_chiede_nulla(store):
    codice, out = esegui(store, ["prova"], scheda_json(nome=""), wait=serve({"match": [], "letti": 0}))
    assert codice == 2 and "nome" in out
    assert store.db.execute("SELECT COUNT(*) FROM richieste").fetchone()[0] == 0


def test_prova_senza_risposta_esce_con_1_e_non_salva_nulla(store):
    codice, out = esegui(store, ["prova"], scheda_json(), wait=nessuna_risposta)
    assert codice == 1 and "il servizio non risponde: è fermo?" in out
    assert store.list_schede() == []
    assert store.next_richiesta() is None  # la richiesta scaduta non resta in coda per il servizio


def test_prova_con_errore_del_servizio_esce_con_1(store):
    codice, out = esegui(store, ["prova"], scheda_json(), wait=serve(errore="ValueError: boh"))
    assert codice == 1 and "ValueError: boh" in out


# attesa reale (polling)

def test_attendi_fa_polling_fino_alla_risposta(store):
    id = store.add_richiesta("canali", {}, NOW)
    pause = []

    def dormi(s):
        pause.append(s)
        if len(pause) == 3:
            store.rispondi(id, {"ok": 1})

    t = [0.0]
    risposta = tgctl._attendi(store, id, timeout=60, intervallo=0.5, dormi=dormi, orologio=lambda: t[0])
    assert risposta == ({"ok": 1}, None) and pause == [0.5, 0.5, 0.5]


def test_attendi_scade_dopo_il_timeout(store):
    id = store.add_richiesta("canali", {}, NOW)
    t = [0.0]

    def dormi(s):
        t[0] += s

    assert tgctl._attendi(store, id, timeout=60, intervallo=0.5, dormi=dormi, orologio=lambda: t[0]) is None
    assert t[0] >= 60


# stato

def test_stato(store, monkeypatch):
    monkeypatch.setenv("MODALITA_PROVA", "1")
    store.set_canali([A, B])
    store.set_last_msg_id(-1001, 55, datetime(2026, 12, 13, 11, 30, tzinfo=timezone.utc))
    store.set_meta("connesso_alle", "2026-12-13T08:00:00+00:00")
    store.set_meta("sessione", "ok")
    esegui(store, ["nuova"], scheda_json())
    esegui(store, ["nuova"], scheda_json())
    esegui(store, ["spegni", "2"])
    codice, out = esegui(store, ["stato"])
    assert codice == 0
    righe = out.splitlines()
    assert "Offerte Tech · ultimo post 55 · visto 2026-12-13T11:30:00+00:00" in righe
    assert "Altro canale · ultimo post nessuno · visto mai" in righe
    assert "connesso_alle: 2026-12-13T08:00:00+00:00" in righe
    assert "sessione: ok" in righe
    assert "modalita_prova: sì" in righe
    assert "schede attive: 1" in righe


def test_stato_a_servizio_mai_avviato(store, monkeypatch):
    monkeypatch.delenv("MODALITA_PROVA", raising=False)
    codice, out = esegui(store, ["stato"])
    assert codice == 0
    assert "connesso_alle: mai" in out and "sessione: sconosciuta" in out
    assert "modalita_prova: no" in out and "schede attive: 0" in out


# percorso del database

def test_percorso_db(monkeypatch):
    monkeypatch.delenv("TG_DB", raising=False)
    monkeypatch.delenv("TG_DATA", raising=False)
    assert str(tgctl.percorso_db({})) == "/data/telegram.db"
    assert str(tgctl.percorso_db({"TG_DATA": "/x"})) == "/x/telegram.db"
    assert str(tgctl.percorso_db({"TG_DATA": "/x", "TG_DB": "/y/z.db"})) == "/y/z.db"


def test_senza_store_usa_tg_db(tmp_path, monkeypatch):
    monkeypatch.setenv("TG_DB", str(tmp_path / "x.db"))
    out = io.StringIO()
    assert tgctl.main(["nuova"], stdin=io.StringIO(scheda_json()), out=out, clock=lambda: NOW) == 0
    assert out.getvalue().strip() == "1"
    assert Store(tmp_path / "x.db").get_scheda(1).nome == "RAM DDR4"


def test_argomenti_sbagliati_escono_con_2(store):
    assert esegui(store, ["inesistente"])[0] == 2
    assert esegui(store, ["mostra", "abc"])[0] == 2
