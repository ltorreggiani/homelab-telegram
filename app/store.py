"""Memoria del servizio telegram: schede, avvisi già inviati, canali, stato di lettura, richieste di tgctl (SQLite, solo stdlib).

Il file è aperto in contemporanea dal servizio e da tgctl (un secondo processo lanciato con `docker exec`):
WAL e busy_timeout evitano «database is locked». Le scritture sono istruzioni singole (upsert), senza
leggere e poi scrivere nella stessa transazione. I prezzi Decimal sono salvati come testo.
Le date sono stringhe ISO 8601 in UTC; i datetime in ingresso e in uscita hanno sempre il fuso.
"""

import json
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from scheda import Scheda, scheda_from_json, scheda_to_json

SCHEMA = """
CREATE TABLE IF NOT EXISTS schede (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT NOT NULL,
    attiva INTEGER NOT NULL DEFAULT 1,
    creata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notified (
    scheda_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    price TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (scheda_id, key)
);
CREATE TABLE IF NOT EXISTS canali (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    username TEXT,
    privato INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS stato_canali (
    channel_id INTEGER PRIMARY KEY,
    last_msg_id INTEGER,
    seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS richieste (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,
    payload TEXT NOT NULL,
    creata TEXT NOT NULL,
    risposta TEXT,
    errore TEXT,
    fatta INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class Canale:
    id: int
    nome: str
    username: str | None
    privato: bool


@dataclass(frozen=True)
class Notified:
    price: Decimal | None
    at: datetime


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("serve un datetime con fuso orario")
    # microsecondi sempre presenti: stringhe a larghezza fissa, confrontabili anche come testo (MAX in SQL)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _dt(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


class Store:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # schede

    def _scheda(self, row) -> Scheda:
        s = scheda_from_json(json.loads(row[1]), row[0])
        return replace(s, attiva=bool(row[2]), creata=_dt(row[3]))

    def add_scheda(self, s: Scheda, now: datetime) -> int:
        creata = _iso(now)
        s = replace(s, creata=_dt(creata))
        with self.db:
            cur = self.db.execute(
                "INSERT INTO schede (data, attiva, creata) VALUES (?, ?, ?)",
                (json.dumps(scheda_to_json(s)), int(s.attiva), creata))
        return cur.lastrowid

    def update_scheda(self, s: Scheda) -> None:
        if s.id is None:
            raise KeyError("scheda senza id")
        with self.db:
            cur = self.db.execute("UPDATE schede SET data=?, attiva=? WHERE id=?",
                                  (json.dumps(scheda_to_json(s)), int(s.attiva), s.id))
        if cur.rowcount == 0:
            raise KeyError(s.id)

    def get_scheda(self, id: int) -> Scheda:
        row = self.db.execute("SELECT id, data, attiva, creata FROM schede WHERE id=?", (id,)).fetchone()
        if row is None:
            raise KeyError(id)
        return self._scheda(row)

    def list_schede(self, only_active: bool = False) -> list[Scheda]:
        sql = "SELECT id, data, attiva, creata FROM schede"
        if only_active:
            sql += " WHERE attiva=1"
        return [self._scheda(r) for r in self.db.execute(sql + " ORDER BY id")]

    def set_attiva(self, id: int, attiva: bool) -> None:
        with self.db:
            cur = self.db.execute("UPDATE schede SET attiva=? WHERE id=?", (int(attiva), id))
        if cur.rowcount == 0:
            raise KeyError(id)

    # deduplica

    def get_notified(self, scheda_id: int, key: str) -> Notified | None:
        row = self.db.execute("SELECT price, at FROM notified WHERE scheda_id=? AND key=?",
                              (scheda_id, key)).fetchone()
        if row is None:
            return None
        return Notified(None if row[0] is None else Decimal(row[0]), _dt(row[1]))

    def mark_notified(self, scheda_id: int, key: str, price: Decimal | None, at: datetime) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO notified (scheda_id, key, price, at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(scheda_id, key) DO UPDATE SET price=excluded.price, at=excluded.at",
                (scheda_id, key, None if price is None else format(price, "f"), _iso(at)))

    # canali seguiti

    def set_canali(self, canali: list[Canale]) -> None:
        with self.db:
            self.db.execute("DELETE FROM canali")
            self.db.executemany(
                "INSERT INTO canali (id, nome, username, privato) VALUES (?, ?, ?, ?)",
                [(c.id, c.nome, c.username, int(c.privato)) for c in canali])

    def list_canali(self) -> list[Canale]:
        rows = self.db.execute("SELECT id, nome, username, privato FROM canali ORDER BY rowid")
        return [Canale(r[0], r[1], r[2], bool(r[3])) for r in rows]

    # stato di lettura

    def last_msg_id(self, channel_id: int) -> int | None:
        row = self.db.execute("SELECT last_msg_id FROM stato_canali WHERE channel_id=?",
                              (channel_id,)).fetchone()
        return None if row is None else row[0]

    def set_last_msg_id(self, channel_id: int, msg_id: int, at: datetime) -> None:
        """Alza l'ultimo id letto, mai lo abbassa; `at` è la data dell'ultimo post visto e non scende mai."""
        with self.db:
            self.db.execute(
                "INSERT INTO stato_canali (channel_id, last_msg_id, seen_at) VALUES (?, ?, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET "
                "last_msg_id=COALESCE(MAX(last_msg_id, excluded.last_msg_id), excluded.last_msg_id), "
                "seen_at=MAX(seen_at, excluded.seen_at)",
                (channel_id, msg_id, _iso(at)))

    def touch_seen(self, channel_id: int, at: datetime) -> None:
        """Registra la data dell'ultimo post visto (mai all'indietro), senza creare né cambiare l'ultimo id letto."""
        with self.db:
            self.db.execute(
                "INSERT INTO stato_canali (channel_id, last_msg_id, seen_at) VALUES (?, NULL, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET seen_at=MAX(seen_at, excluded.seen_at)",
                (channel_id, _iso(at)))

    def last_seen_at(self, channel_id: int) -> datetime | None:
        row = self.db.execute("SELECT seen_at FROM stato_canali WHERE channel_id=?",
                              (channel_id,)).fetchone()
        return None if row is None else _dt(row[0])

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_meta(self, key: str, value: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # richieste di tgctl al servizio

    def add_richiesta(self, tipo: str, payload: dict, now: datetime) -> int:
        with self.db:
            cur = self.db.execute("INSERT INTO richieste (tipo, payload, creata) VALUES (?, ?, ?)",
                                  (tipo, json.dumps(payload), _iso(now)))
        return cur.lastrowid

    def next_richiesta(self) -> tuple[int, str, dict] | None:
        row = self.db.execute(
            "SELECT id, tipo, payload FROM richieste WHERE fatta=0 ORDER BY id LIMIT 1").fetchone()
        return None if row is None else (row[0], row[1], json.loads(row[2]))

    def rispondi(self, id: int, risposta: dict | None = None, errore: str | None = None) -> None:
        with self.db:
            cur = self.db.execute(
                "UPDATE richieste SET risposta=?, errore=?, fatta=1 WHERE id=?",
                (None if risposta is None else json.dumps(risposta), errore, id))
        if cur.rowcount == 0:
            raise KeyError(id)

    def get_risposta(self, id: int) -> tuple[dict | None, str | None] | None:
        row = self.db.execute("SELECT risposta, errore, fatta FROM richieste WHERE id=?", (id,)).fetchone()
        if row is None or not row[2]:
            return None
        return (None if row[0] is None else json.loads(row[0]), row[1])
