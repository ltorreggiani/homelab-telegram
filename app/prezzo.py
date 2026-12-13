"""Estrazione dei prezzi dai post (solo stdlib, `Decimal` mai float).

Riconosce importi in euro con la valuta prima o dopo (`€`, `eur`, `euro`) e i separatori italiani:
`1.299,00` (migliaia col punto, decimali con la virgola), `19.99` (punto + 1-2 cifre = decimali),
`1.299` (punto + 3 cifre senza decimali = migliaia). Gli importi sotto 1 € si scartano.
"""

import re
from decimal import Decimal

# Importo: migliaia col punto (con decimali opzionali) oppure numero semplice con 1-2 decimali.
# Il lookbehind evita di agganciare un numero a metà (es. «299» di «1,299»).
_NUM = r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?![\d])"
_VALUTA = r"(?:€|\beuro?\b)"

_PRIMA = re.compile(_VALUTA + r"\s*" + _NUM, re.IGNORECASE)  # «€ 19,99»
_DOPO = re.compile(_NUM + r"\s*" + _VALUTA, re.IGNORECASE)  # «19.99€», «49 euro»

_MINIMO = Decimal(1)


def _to_decimal(raw: str) -> Decimal:
    """Normalizza un importo italiano: i punti seguiti da 3 cifre sono migliaia, la virgola è il decimale."""
    if re.fullmatch(r"\d+\.\d{3}", raw) or raw.count(".") > 1 or ("." in raw and "," in raw):
        raw = raw.replace(".", "")
    return Decimal(raw.replace(",", "."))


def extract_prices(text: str) -> list[Decimal]:
    """Importi in euro (≥ 1 €) nell'ordine di apparizione."""
    trovati = []  # (inizio, fine, importo)
    for regex in (_PRIMA, _DOPO):
        for m in regex.finditer(text):
            trovati.append((m.start(), m.end(), _to_decimal(m.group(1))))
    trovati.sort()
    prezzi = []
    fine_prec = -1
    for inizio, fine, importo in trovati:
        if inizio < fine_prec:  # stessa cifra già letta dall'altra regex
            continue
        fine_prec = fine
        if importo >= _MINIMO:
            prezzi.append(importo)
    return prezzi


def price_ok(prezzo_max: Decimal | None, prices: list[Decimal]) -> bool:
    """True se non c'è limite, se nessun importo è leggibile (filtro largo) o se almeno uno è ≤ `prezzo_max`."""
    if prezzo_max is None or not prices:
        return True
    return any(p <= prezzo_max for p in prices)
