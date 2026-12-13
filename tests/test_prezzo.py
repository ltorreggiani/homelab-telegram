"""Test di prezzo.py. Uso: uv run --no-project --with pytest pytest stacks/telegram/tests/test_prezzo.py -q"""

from decimal import Decimal

import pytest

from prezzo import extract_prices, price_ok


@pytest.mark.parametrize(
    "testo, atteso",
    [
        ("€ 19,99", ["19.99"]),
        ("19.99€", ["19.99"]),
        ("a soli 49 euro", ["49"]),
        ("1.299,00 € invece di 1.599€", ["1299.00", "1599"]),
        ("1.299 €", ["1299"]),  # punto + 3 cifre senza decimali = migliaia
        ("sconto 5€ su 120€", ["5", "120"]),
        ("0,50 €", []),  # sotto 1 €
        ("nessun prezzo", []),
        ("5€ 120€", ["5", "120"]),  # la valuta di un importo non si legge anche come prefisso del successivo
        ("1,299 €", []),  # virgola + 3 cifre: non è un importo italiano valido, non si indovina
    ],
)
def test_extract_prices(testo, atteso):
    assert extract_prices(testo) == [Decimal(x) for x in atteso]


def test_extract_prices_restituisce_decimal():
    assert all(isinstance(p, Decimal) for p in extract_prices("solo 10 EUR"))


def test_price_ok_senza_limite():
    assert price_ok(None, [Decimal("500")]) is True
    assert price_ok(None, []) is True


def test_price_ok_senza_importi_leggibili():
    # filtro largo, scelta del design: nessun importo leggibile non scarta il post
    assert price_ok(Decimal("60"), []) is True


def test_price_ok_almeno_un_importo_entro_il_limite():
    assert price_ok(Decimal("60"), [Decimal("120"), Decimal("55")]) is True
    assert price_ok(Decimal("60"), [Decimal("60")]) is True


def test_price_ok_tutti_sopra_il_limite():
    assert price_ok(Decimal("60"), [Decimal("120")]) is False
