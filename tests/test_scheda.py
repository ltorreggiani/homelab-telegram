"""Test di scheda.py. Uso: uv run --no-project --with pytest pytest stacks/telegram/tests/test_scheda.py -q"""

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from scheda import Scheda, norm, scheda_from_json, scheda_to_json, text_matches


def _scheda(**campi) -> Scheda:
    dati = {"nome": "RAM", "richiedi": [["ddr4"]]}
    dati.update(campi)
    return scheda_from_json(dati)


def test_norm_toglie_accenti_e_punteggiatura():
    assert norm("Più-Veloce, SO-DIMM!") == "piu veloce so dimm"


def test_richiedi_ogni_gruppo_serve_un_termine():
    s = _scheda(richiedi=[["ddr4"], ["16gb", "2x8"]])
    assert text_matches(s, "RAM DDR4 2x8GB")
    assert not text_matches(s, "RAM DDR4 8GB")


def test_vale_anche_senza_spazi():
    s = _scheda(richiedi=[["sodimm"]])
    assert text_matches(s, "Ram SO-DIMM 8GB")


def test_escludi_scarta():
    s = _scheda(escludi=["ddr3"])
    assert text_matches(s, "RAM DDR4 8GB")
    assert not text_matches(s, "RAM DDR4 e DDR3 8GB")


def test_json_roundtrip():
    s = Scheda(
        id=7,
        nome="RAM portatile",
        prezzo_max=Decimal("60.5"),
        richiedi=(("ddr4",), ("16gb", "2x8")),
        escludi=("ddr3",),
        canali=(-1001234, 42),
        attiva=False,
        creata=datetime(2026, 12, 13, 10, 30, tzinfo=timezone.utc),
    )
    dati = scheda_to_json(s)
    assert dati["prezzo_max"] == "60.5"
    assert scheda_from_json(dati, id=7) == s


def test_json_roundtrip_minimo():
    s = _scheda()
    assert s.prezzo_max is None and s.canali is None and s.escludi == () and s.attiva
    assert scheda_from_json(scheda_to_json(s)) == s


def test_prezzo_max_numero_o_stringa_con_virgola():
    assert _scheda(prezzo_max=60).prezzo_max == Decimal("60")
    assert _scheda(prezzo_max=60.5).prezzo_max == Decimal("60.5")
    assert _scheda(prezzo_max="60,5").prezzo_max == Decimal("60.5")


@pytest.mark.parametrize("dati, campo", [
    ({"nome": "", "richiedi": [["a"]]}, "nome"),
    ({"nome": "  ", "richiedi": [["a"]]}, "nome"),
    ({"richiedi": [["a"]]}, "nome"),
    ({"nome": "x"}, "richiedi"),
    ({"nome": "x", "richiedi": []}, "richiedi"),
    ({"nome": "x", "richiedi": [[]]}, "richiedi"),
    ({"nome": "x", "richiedi": [["a"], []]}, "richiedi"),
    ({"nome": "x", "richiedi": [["a", ""]]}, "richiedi"),
    ({"nome": "x", "richiedi": "ddr4"}, "richiedi"),
    ({"nome": "x", "richiedi": [["a"]], "escludi": "ddr3"}, "escludi"),
    ({"nome": "x", "richiedi": [["a"]], "escludi": [3]}, "escludi"),
    ({"nome": "x", "richiedi": [["a"]], "prezzo_max": -5}, "prezzo_max"),
    ({"nome": "x", "richiedi": [["a"]], "prezzo_max": "tanto"}, "prezzo_max"),
    ({"nome": "x", "richiedi": [["a"]], "prezzo_max": "nan"}, "prezzo_max"),
    ({"nome": "x", "richiedi": [["a"]], "prezzo_max": True}, "prezzo_max"),
    ({"nome": "x", "richiedi": [["a"]], "canali": "uno"}, "canali"),
    ({"nome": "x", "richiedi": [["a"]], "canali": ["a"]}, "canali"),
    ({"nome": "x", "richiedi": [["a"]], "attiva": "si"}, "attiva"),
    ({"nome": "x", "richiedi": [["a"]], "canali": []}, "canali"),
    ({"nome": "x", "richiedi": [["a"]], "prezo_max": 30}, "prezo_max"),
    ({"nome": "x", "richiedi": [["a"]], "id": 3}, '"id"'),
])
def test_scheda_non_valida(dati, campo):
    with pytest.raises(ValueError, match=campo):
        scheda_from_json(dati)


def test_chiave_sconosciuta_rifiutata_e_nominata():
    with pytest.raises(ValueError, match=r'chiave sconosciuta "prezo_max"'):
        scheda_from_json({"nome": "x", "richiedi": [["a"]], "prezo_max": 30})


def test_canali_lista_vuota_rifiutata_null_vuol_dire_tutti():
    with pytest.raises(ValueError, match="null"):
        scheda_from_json({"nome": "x", "richiedi": [["a"]], "canali": []})
    assert scheda_from_json({"nome": "x", "richiedi": [["a"]], "canali": None}).canali is None
