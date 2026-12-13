"""Modello di un post di canale, chiave di deduplica e link (solo stdlib, nessun LLM)."""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from scheda import norm

_ASIN = re.compile(r"/(?:dp|gp/product)/([A-Za-z0-9]{10})(?![A-Za-z0-9])")
_PARAMETRI_TRACCIAMENTO = {"tag", "ref", "fbclid", "gclid"}


@dataclass(frozen=True)
class Post:
    channel_id: int
    channel_name: str
    channel_username: str | None
    msg_id: int
    date: datetime  # data originale del post, UTC con fuso, anche per le modifiche
    text: str
    urls: tuple[str, ...]
    edited: bool = False


def post_link(p: Post) -> str:
    """Link al post: canale pubblico con username, privato con l'id senza il prefisso -100."""
    if p.channel_username:
        return f"https://t.me/{p.channel_username.lstrip('@')}/{p.msg_id}"
    interno = str(p.channel_id).removeprefix("-100").lstrip("-")
    return f"https://t.me/c/{interno}/{p.msg_id}"


def offer_url(p: Post) -> str:
    """Primo URL del post; senza URL ricade sul link al post."""
    return p.urls[0] if p.urls else post_link(p)


def _url_canonico(url: str) -> str:
    """Host in minuscolo, parametri ordinati, senza parametri di tracciamento (utm_*, tag, ref, fbclid, gclid) né frammento."""
    parti = urlsplit(url.strip())
    query = sorted((k, v) for k, v in parse_qsl(parti.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in _PARAMETRI_TRACCIAMENTO)
    return urlunsplit((parti.scheme.lower(), parti.netloc.lower(), parti.path, urlencode(query), ""))


def dedup_key(p: Post) -> str:
    """Chiave per riconoscere la stessa offerta: ASIN, altrimenti URL canonico, altrimenti hash della prima riga."""
    for url in p.urls:
        trovato = _ASIN.search(url)
        if trovato:
            return f"asin:{trovato.group(1).upper()}"
    if p.urls:
        return f"url:{_url_canonico(p.urls[0])}"
    # prima riga con almeno un carattere alfanumerico (salta righe vuote o di soli emoji);
    # se non ce n'è, il testo normalizzato è vuoto e vale l'hash della stringa vuota
    prima_riga = next((n for n in map(norm, p.text.splitlines()) if n), "")
    return "txt:" + hashlib.sha1(prima_riga.encode("utf-8")).hexdigest()
