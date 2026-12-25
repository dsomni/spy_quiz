"""WebSocket-хаб: полномочные слепки по ролям и сессии ведущего (cookie host_session).

Каждое соединение имеет исходящую очередь в собственном цикле событий: рассылка не ждёт
медленного клиента и безопасна из любого потока (таймеры, другие соединения).
"""

import asyncio
import secrets
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field

from fastapi import WebSocket

from .state import GameState
from .views import view_for


@dataclass(eq=False)
class Conn:
    ws: WebSocket
    role: str  # tv | host | player
    player_id: int | None
    loop: asyncio.AbstractEventLoop  # цикл, в котором живёт это соединение
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    event_id: str = ""
    sender_task: asyncio.Task | None = None  # сильная ссылка: задачу нельзя терять для GC

    def push_state(self, st: GameState) -> None:
        self.push({"type": "state", **view_for(self.role, self.player_id, st)})

    def push(self, message: dict) -> None:
        """Потокобезопасно (и между циклами событий) кладёт сообщение в очередь отправки."""
        with suppress(RuntimeError):  # цикл соединения уже закрыт
            self.loop.call_soon_threadsafe(self.queue.put_nowait, message)

    def close_async(self, code: int, reason: str) -> None:
        """Закрывает websocket из любого потока."""
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(
                asyncio.ensure_future, self.ws.close(code=code, reason=reason)
            )


class HostSessions:
    """Сессии ведущих живут в памяти до перезапуска процесса."""

    def __init__(self) -> None:
        self._by_event: dict[str, set[str]] = defaultdict(set)

    def issue(self, event_id: str) -> str:
        token = secrets.token_urlsafe(32)
        self._by_event[event_id].add(token)
        return token

    def check(self, event_id: str, token: str | None) -> bool:
        return bool(token) and token in self._by_event.get(event_id, ())

    def revoke_all(self, event_id: str) -> None:
        self._by_event.pop(event_id, None)


class Hub:
    def __init__(self, games: Callable[[], dict[str, GameState]]) -> None:
        self.conns: dict[str, set[Conn]] = defaultdict(set)
        self._games = games

    def add(self, event_id: str, conn: Conn) -> None:
        self.conns[event_id].add(conn)

    def remove(self, event_id: str, conn: Conn) -> None:
        self.conns[event_id].discard(conn)
        if not self.conns[event_id]:
            self.conns.pop(event_id, None)

    def connected_players(self, event_id: str) -> set[int]:
        return {c.player_id for c in self.conns.get(event_id, ()) if c.player_id is not None}

    async def sender(self, conn: Conn) -> None:
        """Задача отправки: читает очередь соединения и шлёт клиенту."""
        try:
            while True:
                message = await conn.queue.get()
                await conn.ws.send_json(message)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — клиент недоступен: закрываем, обработчик выйдет сам
            with suppress(Exception):
                await conn.ws.close(code=4000, reason="send failed")

    def broadcast(self, event_id: str) -> None:
        """Полный слепок каждому соединению после любого изменения (без диффов).

        Вызывается из потока, изменившего состояние (в т.ч. из таймера), и безопасна между циклами.
        """

        st = self._games().get(event_id)
        if st is None:
            return
        for conn in list(self.conns.get(event_id, ())):
            conn.push_state(st)

    def close_hosts(
        self, event_id: str, code: int = 4001, reason: str = "host sessions ended"
    ) -> None:
        for conn in list(self.conns.get(event_id, ())):
            if conn.role == "host":
                conn.close_async(code, reason)
                self.remove(event_id, conn)

    def close_all(self, event_id: str) -> None:
        for conn in list(self.conns.get(event_id, ())):
            conn.close_async(4000, "event removed")
            self.remove(event_id, conn)
