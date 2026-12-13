"""Porta verso Telegram: il servizio conosce solo questo protocollo, non Telethon (solo stdlib).

L'implementazione reale sta in `tg_client.py`; i test usano un client finto. La porta **legge soltanto**.
"""

from collections.abc import Awaitable, Callable
from typing import Protocol

from post import Post
from store import Canale


class SessionInvalid(Exception):
    """La sessione è stata revocata o l'account disattivato: serve rifare il login."""


class FloodWait(Exception):
    """Telegram chiede di aspettare `seconds` secondi prima di altre richieste."""

    def __init__(self, seconds: int):
        super().__init__(f"FloodWait di {seconds} s")
        self.seconds = seconds


class TgPort(Protocol):
    async def connect(self) -> None:
        """Apre la connessione; `SessionInvalid` se la sessione è revocata."""

    def on_post(self, handler: Callable[[Post], Awaitable[None]]) -> None:
        """Registra il gestore dei post nuovi e modificati di TUTTI i canali: il filtro è nel servizio."""

    async def recent(self, channel_id: int, limit: int) -> list[Post]:
        """Gli ultimi `limit` post del canale, dal più recente."""

    async def dialogs(self) -> list[Canale]:
        """Le chat dell'account."""

    async def run_forever(self) -> None:
        """Resta in ascolto finché la connessione cade."""

    def is_connected(self) -> bool:
        """Vero se la connessione a Telegram è aperta."""

    async def disconnect(self) -> None:
        """Chiude la connessione (prima di restare fermi con la sessione non valida)."""
