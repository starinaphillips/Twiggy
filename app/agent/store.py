"""In-memory conversations, one per signed-in user. Lost on restart on purpose (orders and carts are in the database;
chat history is not worth a table). A per-conversation lock means only one turn runs at a time."""
import asyncio
import time
from dataclasses import dataclass, field

from .. import config
from .gate import GateState

IDLE_SECONDS = 2 * 60 * 60


@dataclass
class Conversation:
    messages: list[dict] = field(default_factory=list)     # OpenAI-format history, without the system message
    gate: GateState = field(default_factory=GateState)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    touched: float = field(default_factory=time.monotonic)

    def trim(self) -> None:
        """Drop the oldest whole turns when the history is long (never leave a tool result without its call)."""
        while len(self.messages) > config.AGENT_HISTORY_MESSAGES:
            nxt = next((i for i, m in enumerate(self.messages) if i > 0 and m["role"] == "user"), None)
            if nxt is None:
                break
            del self.messages[:nxt]


class ConversationStore:
    def __init__(self):
        self._items: dict[int, Conversation] = {}

    def get(self, user_id: int) -> Conversation:
        now = time.monotonic()
        for uid in [u for u, c in self._items.items() if now - c.touched > IDLE_SECONDS and not c.lock.locked()]:
            del self._items[uid]
        conv = self._items.get(user_id)
        if conv is None:
            conv = self._items[user_id] = Conversation()
        conv.touched = now
        return conv

    def reset(self, user_id: int) -> None:
        conv = self._items.get(user_id)
        if conv is not None and not conv.lock.locked():
            del self._items[user_id]

    def clear_all(self) -> None:
        self._items.clear()
