"""Pipeline di decisione: quali schede corrispondono a un post, se avvisare e come (solo stdlib, nessun LLM).

`evaluate` decide (età, schede, prezzo, deduplica) senza effetti collaterali; `deliver` manda gli avvisi e
segna «avvisato» solo se Bark ha consegnato, così il controllo successivo riprova ciò che non è arrivato.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from config import Config
from post import Post, dedup_key, offer_url
from prezzo import extract_prices, price_ok
from scheda import Scheda, text_matches
from store import Notified, Store

# Firma di notify.notify: (title, body, *, level="active", group=None, url=None) -> bool
Notify = Callable[..., bool]

GRUPPO = "offerte"
LIVELLO = "active"
_LIMITE_BYTE = 4000  # APNs rifiuta oltre 4096 byte: titolo + corpo restano sotto, con un po' di margine
_NON_LETTO = "prezzo non letto"


@dataclass(frozen=True)
class Match:
    scheda: Scheda
    prezzo: Decimal | None
    key: str


def would_match(s: Scheda, p: Post) -> tuple[bool, Decimal | None]:
    """(passa?, prezzo più basso tra gli importi letti o `None`): solo canale, termini e prezzo massimo.

    Non guarda `creata`, l'età del post né la deduplica: la usano `evaluate` e la richiesta `prova`.
    """
    prezzi = extract_prices(p.text)
    prezzo = min(prezzi) if prezzi else None
    if s.canali is not None and p.channel_id not in s.canali:
        return False, prezzo
    return text_matches(s, p.text) and price_ok(s.prezzo_max, prezzi), prezzo


def _da_tacere(gia: Notified | None, prezzo: Decimal | None, cfg: Config) -> bool:
    """Già avvisato e senza un ribasso di almeno `ribasso_min`; con un prezzo non letto non si riavvisa mai."""
    if gia is None:
        return False
    if gia.price is None or prezzo is None:
        return True
    return prezzo > gia.price * (1 - cfg.ribasso_min)


def evaluate(p: Post, store: Store, now: datetime, cfg: Config) -> list[Match]:
    """Schede attive per cui `p` va avvisato ora; vuota se il post è più vecchio di `cfg.max_age`.

    L'età si misura sulla data originale del post, quindi vale anche per le modifiche.
    """
    if now - p.date > cfg.max_age:
        return []
    key = dedup_key(p)
    trovati = []
    for s in store.list_schede(only_active=True):
        if s.creata is not None and p.date < s.creata:  # la scheda non guarda indietro
            continue
        ok, prezzo = would_match(s, p)
        if ok and not _da_tacere(store.get_notified(s.id, key), prezzo, cfg):
            trovati.append(Match(s, prezzo, key))
    return trovati


def _euro(prezzo: Decimal | None) -> str:
    if prezzo is None:
        return _NON_LETTO
    testo = f"{prezzo:.0f}" if prezzo == prezzo.to_integral_value() else f"{prezzo:.2f}".replace(".", ",")
    return f"{testo} €"


def _breve(testo: str, n: int) -> str:
    return testo if len(testo) <= n else testo[:n].rstrip() + "…"


def _entro_byte(testo: str, n: int) -> str:
    return testo.encode()[:max(n, 0)].decode(errors="ignore")


def _etichetta(matches: list[Match]) -> str:
    """`<nomi schede> · <prezzo più basso | prezzo non letto>`."""
    nomi = _breve(", ".join(m.scheda.nome for m in matches), 150)
    prezzi = [m.prezzo for m in matches if m.prezzo is not None]
    return f"{nomi} · {_euro(min(prezzi) if prezzi else None)}"


def _avviso_post(p: Post, matches: list[Match], cfg: Config) -> tuple[str, str]:
    titolo = _etichetta(matches)
    righe = [r.strip() for r in p.text.splitlines() if r.strip()]
    corpo = f"Canale: {_breve(p.channel_name, 100)}"
    if righe:
        corpo += "\n" + _breve("\n".join(righe), cfg.body_chars)
    return titolo, _entro_byte(corpo, _LIMITE_BYTE - len(titolo.encode()))


def _riepilogo(batch: list[tuple[Post, list[Match]]], cfg: Config) -> tuple[str, str]:
    titolo = f"{len(batch)} offerte nuove"
    righe = []
    lunghezza = 0
    for p, matches in batch:
        if lunghezza >= cfg.body_chars:
            righe.append(f"…e altre {len(batch) - len(righe)}")
            break
        riga = _breve(f"{_etichetta(matches)} · {_breve(p.channel_name, 40)}", 120)
        righe.append(riga)
        lunghezza += len(riga) + 1
    return titolo, _entro_byte("\n".join(righe), _LIMITE_BYTE - len(titolo.encode()))


def _invia(notify: Notify, titolo: str, corpo: str, **extra) -> bool:
    try:
        return bool(notify(titolo, corpo, level=LIVELLO, group=GRUPPO, **extra))
    except Exception as e:  # notify non dovrebbe sollevare; se lo fa, l'avviso conta come non consegnato
        print(f"notify ha sollevato {type(e).__name__}: {e}", file=sys.stderr)
        return False


def _unici(batch: list[tuple[Post, list[Match]]]) -> list[tuple[Post, list[Match]]]:
    """Toglie le coppie (scheda, chiave) già presenti prima nello stesso giro: la stessa offerta in due canali conta una volta."""
    viste = set()
    uniti = []
    for p, matches in batch:
        nuovi = [m for m in matches if (m.scheda.id, m.key) not in viste]
        viste.update((m.scheda.id, m.key) for m in nuovi)
        if nuovi:
            uniti.append((p, nuovi))
    return uniti


def deliver(batch: list[tuple[Post, list[Match]]], store: Store, notify: Notify, now: datetime, cfg: Config,
            gia_stampati: set[tuple[int, str]] | None = None) -> int:
    """Manda gli avvisi del giro e segna «avvisato» solo ciò che Bark ha consegnato; torna gli avvisi consegnati.

    Un avviso per post con tutte le sue schede; oltre `cfg.riepilogo_oltre` post un solo riepilogo (senza link).
    In `modalita_prova` scrive su stdout cosa avviserebbe: niente notify, niente segni nel database. Con
    `gia_stampati` (le coppie (scheda, chiave) già stampate, tenute in memoria dal servizio) ogni offerta si stampa
    una volta sola, anche se il controllo attivo la rilegge a ogni giro.
    """
    batch = _unici(batch)
    if cfg.modalita_prova:
        for p, matches in batch:
            for m in matches:
                if gia_stampati is not None:
                    if (m.scheda.id, m.key) in gia_stampati:
                        continue
                    gia_stampati.add((m.scheda.id, m.key))
                prezzo = "non letto" if m.prezzo is None else format(m.prezzo, "f")
                print(f"PROVA {m.scheda.nome} {p.channel_name} {p.msg_id} {prezzo}", flush=True)
        return 0

    def segna(matches: list[Match]) -> None:
        for m in matches:
            store.mark_notified(m.scheda.id, m.key, m.prezzo, now)

    if len(batch) > cfg.riepilogo_oltre:
        if not _invia(notify, *_riepilogo(batch, cfg)):
            return 0
        for _, matches in batch:
            segna(matches)
        return 1
    consegnati = 0
    for p, matches in batch:
        if _invia(notify, *_avviso_post(p, matches, cfg), url=offer_url(p)):
            segna(matches)
            consegnati += 1
    return consegnati
