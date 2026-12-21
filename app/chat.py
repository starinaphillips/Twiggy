"""POST /api/chat: send one message, get the agent's work back as a Server-Sent Events stream.

Each event looks like:   event: tool_call
                         data: {"id": "...", "name": "search_restaurants", "label": "Searching ...", ...}
"""
import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import config
from .agent import llm as llm_mod
from .agent.loop import run_turn
from .agent.store import ConversationStore
from .agent.tools import ToolBridge
from .api import current_user, limited
from .errors import TwiggyError

router = APIRouter(prefix="/api/chat")
store = ConversationStore()
_bridge: ToolBridge | None = None


def get_bridge() -> ToolBridge:
    global _bridge
    if _bridge is None:
        _bridge = ToolBridge()
    return _bridge


def get_llm():
    """A dependency so tests can swap in a scripted model with app.dependency_overrides[get_llm]."""
    return llm_mod.OpenAICompatibleLLM()


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=config.AGENT_MAX_MESSAGE_CHARS)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("", dependencies=[Depends(limited("chat", "RATE_CHAT_PER_MIN"))])
async def chat(body: ChatIn, user_id: int = Depends(current_user), llm=Depends(get_llm), bridge=Depends(get_bridge)):
    text = body.message.strip()
    if not text:
        raise TwiggyError("invalid_request", "message: write something first.")
    conv = store.get(user_id)
    if conv.lock.locked():
        raise TwiggyError("turn_in_progress", "Genie is still answering your last message. Wait a moment.")

    async def stream():
        async with conv.lock:
            async for ev in run_turn(llm, bridge, conv, user_id, text):
                yield sse(ev["event"], ev["data"])

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/reset")
async def reset(user_id: int = Depends(current_user)):
    """Forget the conversation (the cart and orders are untouched)."""
    store.reset(user_id)
    return {"status": "ok"}
