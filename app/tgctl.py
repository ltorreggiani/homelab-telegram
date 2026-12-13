"""tgctl — gestisce le schede del servizio telegram (usato da Claude Code, via `docker exec`).

  tgctl elenco                      una riga per scheda
  tgctl mostra ID                   la scheda JSON
  tgctl nuova                       scheda JSON da stdin, stampa l'id
  tgctl modifica ID                 scheda JSON da stdin (`creata` e stato attiva restano quelli originali)
  tgctl spegni ID | riattiva ID
  tgctl canali                      chiede al servizio le chat; con `--salva ID[,ID…]` sceglie quali seguire
  tgctl prova [--limit N]           scheda JSON da stdin: cosa avviserebbe sugli ultimi N post per canale (200, max 500)
  tgctl stato                       ultimo post per canale, connessione, sessione, modalità prova, schede attive

Il servizio ha l'unica connessione a Telegram: `tgctl` non ne apre mai una, parla con lui solo attraverso la
tabella `richieste` del database SQLite. Uscita 0 = ok, 2 = input sbagliato, 1 = il servizio non risponde.
"""

import argparse
import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from config import LIMITE_PROVA, Config
from scheda import scheda_from_json, scheda_to_json
from store import Canale, Store

ATTESA_S = 60  # tempo massimo di attesa della risposta del servizio
POLL_S = 0.5
META_CANALI = "tgctl_canali"  # ultima risposta alla richiesta `canali`, da cui `--salva` risolve gli id


class InputError(Exception):
    """Input sbagliato: codice di uscita 2."""


class NessunaRisposta(Exception):
    """Il servizio non ha risposto o ha risposto con un errore: codice di uscita 1."""


def percorso_db(env: Mapping[str, str]) -> Path:
    if env.get("TG_DB"):
        return Path(env["TG_DB"])
    return Path(env.get("TG_DATA") or "/data") / "telegram.db"


def _ora() -> datetime:
    return datetime.now(timezone.utc)


def _attendi(store: Store, id: int, timeout: float = ATTESA_S, intervallo: float = POLL_S,
             dormi: Callable[[float], None] = time.sleep, orologio: Callable[[], float] = time.monotonic):
    """Interroga la richiesta finché il servizio risponde; `None` se scade il tempo."""
    limite = orologio() + timeout
    while True:
        risposta = store.get_risposta(id)
        if risposta is not None:
            return risposta
        if orologio() >= limite:
            return None
        dormi(intervallo)


def _leggi_json(stdin) -> dict:
    try:
        dati = json.load(stdin)
    except ValueError:
        raise InputError("la scheda non è JSON valido") from None
    if not isinstance(dati, dict):
        raise InputError("scheda non valida: serve un oggetto JSON")
    return dati


def _scheda(dati: dict, id: int | None = None):
    try:
        return scheda_from_json(dati, id)
    except ValueError as e:
        raise InputError(str(e)) from None
    except (TypeError, AttributeError) as e:
        raise InputError(f"scheda non valida: {e}") from None


def _esistente(store: Store, id: int):
    try:
        return store.get_scheda(id)
    except KeyError:
        raise InputError(f"scheda {id} sconosciuta") from None


def _chiedi(store: Store, tipo: str, payload: dict, clock, wait):
    """Scrive la richiesta e aspetta il servizio; se non risponde la chiude, così non resta in coda."""
    id = store.add_richiesta(tipo, payload, clock())
    esito = wait(store, id)
    if esito is None:
        store.rispondi(id, errore="tgctl ha smesso di aspettare")
        raise NessunaRisposta("il servizio non risponde: è fermo?")
    risposta, errore = esito
    if errore is not None:
        raise NessunaRisposta(f"il servizio ha risposto con un errore: {errore}")
    return risposta or {}


def _riga_scheda(s, nomi: Mapping[int, str]) -> str:
    prezzo = "nessun prezzo massimo" if s.prezzo_max is None else f"{format(s.prezzo_max, 'f')} €"
    canali = "tutti i canali" if s.canali is None else ", ".join(nomi.get(c, str(c)) for c in s.canali)
    return f"{s.id} · {'attiva' if s.attiva else 'spenta'} · {s.nome} · {prezzo} · {canali}"


def _canali(store: Store, args, clock, wait, out) -> None:
    if args.salva is None:
        risposta = _chiedi(store, "canali", {}, clock, wait)
        store.set_meta(META_CANALI, json.dumps(risposta))
        seguiti = set(risposta.get("seguiti", []))
        for c in risposta.get("canali", []):
            out(f"{c['id']} · {c['nome']} · {'privato' if c['privato'] else 'pubblico'} · "
                f"{'seguito' if c['id'] in seguiti else 'non seguito'}")
        return
    try:
        ids = [int(x) for x in args.salva.split(",")]
    except ValueError:
        raise InputError(f"«{args.salva}» non è un elenco di id numerici separati da virgola") from None
    ricordata = store.get_meta(META_CANALI)
    if ricordata is None:
        raise InputError("nessuna risposta ricordata: lancia prima `tgctl canali`")
    noti = {c["id"]: c for c in json.loads(ricordata).get("canali", [])}
    ignoti = [i for i in ids if i not in noti]
    if ignoti:
        raise InputError("canali non presenti nell'ultima risposta: " + ", ".join(map(str, ignoti)))
    store.set_canali([Canale(i, noti[i]["nome"], noti[i].get("username"), bool(noti[i]["privato"]))
                      for i in dict.fromkeys(ids)])
    out(f"canali seguiti: {len(set(ids))}")


def _prova(store: Store, args, stdin, clock, wait, out) -> None:
    if args.limit < 1:
        raise InputError('"--limit" deve essere un intero positivo')
    if args.limit > LIMITE_PROVA:
        raise InputError(f"--limit massimo {LIMITE_PROVA}")
    scheda = _scheda(_leggi_json(stdin))  # prima si valida in locale: una scheda sbagliata non arriva al servizio
    risposta = _chiedi(store, "prova", {"scheda": scheda_to_json(scheda), "limit": args.limit}, clock, wait)
    match = risposta.get("match", [])
    for e in risposta.get("errori", []):
        out(f"canale {e['canale']} non leggibile: {e['errore']}")
    for m in match:
        prezzo = "prezzo non trovato" if m["prezzo"] is None else f"{m['prezzo']} €"
        out(f"{m['canale']} · #{m['msg_id']} · {prezzo} · {' '.join(m['testo'].split())}")
    out(f"letti {risposta.get('letti', 0)} post, {len(match)} corrispondenze")


def _stato(store: Store, out) -> None:
    for c in store.list_canali():
        visto = store.last_seen_at(c.id)
        ultimo = store.last_msg_id(c.id)
        out(f"{c.nome} · ultimo post {'nessuno' if ultimo is None else ultimo} · "
            f"visto {'mai' if visto is None else visto.isoformat()}")
    out(f"connesso_alle: {store.get_meta('connesso_alle') or 'mai'}")
    out(f"sessione: {store.get_meta('sessione') or 'sconosciuta'}")
    out(f"modalita_prova: {'sì' if Config.from_env(os.environ).modalita_prova else 'no'}")
    out(f"schede attive: {len(store.list_schede(only_active=True))}")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tgctl", description="Schede del servizio telegram")
    sub = p.add_subparsers(dest="cmd", required=True)
    for nome, aiuto in (("elenco", "elenca le schede"), ("nuova", "crea una scheda (JSON da stdin)"),
                        ("stato", "stato del servizio e dei canali")):
        sub.add_parser(nome, help=aiuto)
    for nome, aiuto in (("mostra", "mostra la scheda"), ("modifica", "modifica (JSON da stdin)"),
                        ("spegni", "spegne la scheda"), ("riattiva", "riattiva la scheda")):
        sub.add_parser(nome, help=aiuto).add_argument("id", type=int)
    canali = sub.add_parser("canali", help="elenca le chat o sceglie i canali da seguire")
    canali.add_argument("--salva", metavar="ID[,ID…]", help="segue esattamente questi canali")
    prova = sub.add_parser("prova", help="prova una scheda (JSON da stdin) sui post recenti")
    prova.add_argument("--limit", type=int, default=200,
                       help=f"post letti per canale (default 200, massimo {LIMITE_PROVA})")
    return p


def _unisci_salva(argv: list[str]) -> list[str]:
    """`--salva -1001,-1002`: argparse prende l'id negativo per un'opzione, quindi lo si unisce a `--salva=`."""
    res = []
    for i, a in enumerate(argv):
        if i > 0 and argv[i - 1] == "--salva":
            res[-1] = f"--salva={a}"
        else:
            res.append(a)
    return res


def main(argv: list[str], stdin=sys.stdin, out=sys.stdout, store: Store | None = None,
         clock: Callable[[], datetime] = _ora,
         wait: Callable[[Store, int], tuple[dict | None, str | None] | None] = _attendi) -> int:
    try:
        args = parser().parse_args(_unisci_salva(argv))
    except SystemExit as e:  # argparse ha già scritto l'errore su stderr
        return e.code if isinstance(e.code, int) else 2
    store = store or Store(percorso_db(os.environ))

    def stampa(testo: str) -> None:
        print(testo, file=out)

    try:
        if args.cmd == "elenco":
            nomi = {c.id: c.nome for c in store.list_canali()}
            schede = store.list_schede()
            for s in schede:
                stampa(_riga_scheda(s, nomi))
            if not schede:
                stampa("nessuna scheda")
        elif args.cmd == "mostra":
            stampa(json.dumps(scheda_to_json(_esistente(store, args.id)), ensure_ascii=False, indent=2))
        elif args.cmd == "nuova":
            stampa(str(store.add_scheda(_scheda(_leggi_json(stdin)), clock())))
        elif args.cmd == "modifica":
            vecchia = _esistente(store, args.id)
            nuova = _scheda(_leggi_json(stdin), args.id)
            store.update_scheda(replace(nuova, attiva=vecchia.attiva, creata=vecchia.creata))
        elif args.cmd in ("spegni", "riattiva"):
            _esistente(store, args.id)
            store.set_attiva(args.id, args.cmd == "riattiva")
        elif args.cmd == "canali":
            _canali(store, args, clock, wait, stampa)
        elif args.cmd == "prova":
            _prova(store, args, stdin, clock, wait, stampa)
        else:
            _stato(store, stampa)
    except InputError as e:
        stampa(str(e))
        return 2
    except NessunaRisposta as e:
        stampa(str(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
