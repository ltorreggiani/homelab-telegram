"""Scheda di ricerca del servizio telegram e confronto dei termini (solo stdlib, nessun LLM).

La scheda è il JSON che descrive cosa cercare nei post dei canali:
{"nome", "prezzo_max": numero|stringa|null, "richiedi": [[..]], "escludi": [..], "canali": [id]|null,
"attiva": bool, "creata": ISO 8601}; nessun'altra chiave, e `canali` null (tutti) oppure una lista non vuota.
`richiedi` è obbligatorio: ogni gruppo ha bisogno di almeno un termine nel testo (senza, la scheda avviserebbe per
qualsiasi post). `escludi` scarta il post se compare un termine.
Il confronto è permissivo sulla scrittura (maiuscole, accenti, separatori).
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation


@dataclass(frozen=True)
class Scheda:
    id: int | None
    nome: str
    prezzo_max: Decimal | None
    richiedi: tuple[tuple[str, ...], ...]
    escludi: tuple[str, ...]
    canali: tuple[int, ...] | None
    attiva: bool = True
    creata: datetime | None = None  # UTC, con fuso


def _str_list(value, campo: str) -> tuple[str, ...]:
    ok = (isinstance(value, list) and value
          and all(isinstance(x, str) and x.strip() for x in value))
    if not ok:
        raise ValueError(f'scheda non valida: "{campo}" deve essere una lista di stringhe non vuote')
    return tuple(value)


def _prezzo(value) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("scheda non valida: prezzo_max non è un numero")
    testo = value.strip().replace(",", ".") if isinstance(value, str) else str(value)
    try:
        prezzo = Decimal(testo)
    except InvalidOperation:
        raise ValueError("scheda non valida: prezzo_max non è un numero") from None
    if not prezzo.is_finite():
        raise ValueError("scheda non valida: prezzo_max non è un numero")
    if prezzo < 0:
        raise ValueError("scheda non valida: prezzo_max non può essere negativo")
    return prezzo


def _creata(value) -> datetime | None:
    if value is None:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError('scheda non valida: "creata" deve essere una data ISO 8601') from None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


CHIAVI = ("nome", "prezzo_max", "richiedi", "escludi", "canali", "attiva", "creata")


def scheda_from_json(data: dict, id: int | None = None) -> Scheda:
    """Valida il JSON di una scheda. Una chiave sconosciuta si rifiuta: un refuso (`prezo_max`) toglierebbe in
    silenzio il prezzo massimo."""
    ignote = [k for k in data if k not in CHIAVI]
    if ignote:
        raise ValueError(f'scheda non valida: chiave sconosciuta "{ignote[0]}" (ammesse: {", ".join(CHIAVI)})')
    nome = data.get("nome")
    if not isinstance(nome, str) or not nome.strip():
        raise ValueError('scheda non valida: "nome" deve essere una stringa non vuota')
    richiedi = data.get("richiedi")
    if not isinstance(richiedi, list) or not richiedi:
        raise ValueError('scheda non valida: "richiedi" deve essere una lista non vuota di liste di stringhe')
    gruppi = tuple(_str_list(g, "richiedi") for g in richiedi)
    escludi = data.get("escludi")
    if escludi is not None and not isinstance(escludi, list):
        raise ValueError('scheda non valida: "escludi" deve essere una lista di stringhe non vuote')
    termini = _str_list(escludi, "escludi") if escludi else ()
    canali = data.get("canali")
    if canali is not None:
        if not (isinstance(canali, list)
                and all(isinstance(c, int) and not isinstance(c, bool) for c in canali)):
            raise ValueError('scheda non valida: "canali" deve essere una lista di id numerici o null')
        if not canali:
            raise ValueError('scheda non valida: "canali" non può essere una lista vuota (null = tutti i canali)')
        canali = tuple(canali)
    attiva = data.get("attiva", True)
    if not isinstance(attiva, bool):
        raise ValueError('scheda non valida: "attiva" deve essere vero o falso')
    return Scheda(
        id=id,
        nome=nome.strip(),
        prezzo_max=_prezzo(data.get("prezzo_max")),
        richiedi=gruppi,
        escludi=termini,
        canali=canali,
        attiva=attiva,
        creata=_creata(data.get("creata")),
    )


def scheda_to_json(s: Scheda) -> dict:
    return {
        "nome": s.nome,
        "prezzo_max": None if s.prezzo_max is None else format(s.prezzo_max, "f"),
        "richiedi": [list(g) for g in s.richiedi],
        "escludi": list(s.escludi),
        "canali": None if s.canali is None else list(s.canali),
        "attiva": s.attiva,
        "creata": None if s.creata is None else s.creata.isoformat(),
    }


def norm(text: str) -> str:
    """Minuscole, senza accenti, ogni sequenza non alfanumerica diventa uno spazio."""
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _term_in(term: str, text: str, squashed: str) -> bool:
    """Il termine normalizzato compare nel testo, con gli spazi o compattato (sodimm = SO-DIMM)."""
    n = norm(term)
    if not n:
        return False
    return n in text or n.replace(" ", "") in squashed


def text_matches(s: Scheda, text: str) -> bool:
    """Vero se nessun termine di `escludi` compare e ogni gruppo di `richiedi` ha almeno un termine."""
    t = norm(text)
    squashed = t.replace(" ", "")
    if any(_term_in(x, t, squashed) for x in s.escludi):
        return False
    return all(any(_term_in(x, t, squashed) for x in g) for g in s.richiedi)
