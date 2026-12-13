"""Client Telegram finto per i test: implementa `TgPort` senza rete e senza Telethon."""

from post import Post
from store import Canale


class FakePort:
    """Post e dialoghi iniettabili; un canale può essere configurato per sollevare un'eccezione in `recent`."""

    def __init__(self, dialoghi: list[Canale] | None = None):
        self.dialoghi = list(dialoghi or [])
        self.posts: dict[int, list[Post]] = {}
        self.errori: dict[int, Exception] = {}
        self.handler = None
        self.connessioni = 0
        self.letture: list[tuple[int, int]] = []  # (canale, limit) di ogni `recent`
        self.durante: dict[int, object] = {}  # canale -> coroutine function eseguita dentro `recent` (update live in mezzo)
        self.errori_connect: list[Exception] = []  # sollevati in ordine, uno per ogni `connect`
        self.connesso = False
        self.disconnessioni = 0

    def metti(self, *posts: Post) -> None:
        for p in posts:
            self.posts.setdefault(p.channel_id, []).append(p)

    async def connect(self) -> None:
        self.connessioni += 1
        if self.errori_connect:
            raise self.errori_connect.pop(0)
        self.connesso = True

    def is_connected(self) -> bool:
        return self.connesso

    async def disconnect(self) -> None:
        self.disconnessioni += 1
        self.connesso = False

    def on_post(self, handler) -> None:
        self.handler = handler

    async def recent(self, channel_id: int, limit: int) -> list[Post]:
        self.letture.append((channel_id, limit))
        if channel_id in self.durante:
            await self.durante[channel_id]()
        if channel_id in self.errori:
            raise self.errori[channel_id]
        return sorted(self.posts.get(channel_id, []), key=lambda p: p.msg_id, reverse=True)[:limit]

    async def dialogs(self) -> list[Canale]:
        return list(self.dialoghi)

    async def run_forever(self) -> None:
        return None


class FakeNotify:
    """Registra le chiamate; `result` decide se Bark «consegna»."""

    def __init__(self, result: bool = True):
        self.result = result
        self.calls: list[dict] = []

    def __call__(self, title, body, **kw):
        self.calls.append({"title": title, "body": body, **kw})
        return self.result
