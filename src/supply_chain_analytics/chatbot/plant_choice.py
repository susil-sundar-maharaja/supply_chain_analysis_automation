"""CHAT-FIX-2: the dispatch plant is the one detail a carrier question may need from the user.

Each customer has one destination but is shipped from several of our plants, and cost/kg differs by
plant (PRD §16.3 compares carriers on one customer route). Code asks for the plant; the LLM never asks
for destination, product or priority.
"""
from __future__ import annotations

import re

MAX_REPLY_WORDS = 6
ROUTE_TOOLS = frozenset({"recommend_carrier", "compare_carriers"})


def plant_question(plants: tuple[str, ...]) -> str:
    return f"Which plant are you sending from? {', '.join(sorted(plants))}. Reply with the plant name."


def match_plant_reply(reply: str, plants: tuple[str, ...]) -> str | None:
    """The one plant a short reply names (whole word, any case), else None: a longer text is a new question."""
    if len(reply.split()) > MAX_REPLY_WORDS:
        return None
    named = {plant for plant in plants if re.search(rf"\b{re.escape(plant)}\b", reply, re.IGNORECASE)}
    return named.pop() if len(named) == 1 else None
