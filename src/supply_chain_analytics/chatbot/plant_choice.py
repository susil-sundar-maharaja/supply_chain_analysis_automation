"""CHAT-FIX-2: the dispatch plant is the one detail a carrier question may need from the user.

Each customer has one destination but is shipped from several of our plants, and cost/kg differs by
plant (PRD §16.3 compares carriers on one customer route). Code asks for the plant; the LLM never asks
for destination, product or priority.
"""
from __future__ import annotations

import re

MAX_REPLY_WORDS = 6
ROUTE_TOOLS = frozenset({"recommend_carrier", "compare_carriers"})
# CHAT-FIX-3: common names people type for the cities the data spells differently.
CITY_ALIASES = {
    "Bengaluru": ("bangalore", "banglore", "bengalore"),
    "Mumbai": ("bombay",),
    "Chennai": ("madras",),
    "Kolkata": ("calcutta",),
    "Delhi": ("new delhi",),
    "Gurugram": ("gurgaon",),
    "Vadodara": ("baroda",),
    "Thiruvananthapuram": ("trivandrum",),
    "Kochi": ("cochin",),
    "Mysuru": ("mysore",),
    "Puducherry": ("pondicherry",),
}
_ALIAS_TO_CITY = {alias: city for city, aliases in CITY_ALIASES.items() for alias in aliases}


_PLACE_WORDS = re.compile(
    r"^(?:(?:their|our|the|my|his|her)\s+)+|\s+(?:plant|factory|warehouse|depot|facility|unit|site|hub|office)$",
    re.IGNORECASE)


def canonical_city(name: str) -> str:
    """The data's spelling for a city as people (or the model) write it: "their Bangalore plant" -> "Bengaluru".

    Leading "their/our/the" and a trailing place word ("plant", "factory", ...) are dropped (caught live).
    """
    cleaned = " ".join(name.split())
    while (stripped := _PLACE_WORDS.sub("", cleaned).strip()) != cleaned and stripped:
        cleaned = stripped
    return _ALIAS_TO_CITY.get(cleaned.casefold(), cleaned)


def city_pattern(city: str) -> str:
    """Regex alternation for a city and its common names (whole words, use with re.IGNORECASE)."""
    names = (city, *CITY_ALIASES.get(city, ()))
    return r"(?:" + "|".join(r"\b" + r"\s+".join(map(re.escape, n.split())) + r"\b" for n in names) + r")"


def plant_question(plants: tuple[str, ...]) -> str:
    return f"Which plant are you sending from? {', '.join(sorted(plants))}. Reply with the plant name."


def match_plant_reply(reply: str, plants: tuple[str, ...]) -> str | None:
    """The one plant a short reply names (whole word, any case), else None: a longer text is a new question."""
    if len(reply.split()) > MAX_REPLY_WORDS:
        return None
    named = {plant for plant in plants if re.search(city_pattern(plant), reply, re.IGNORECASE)}
    return named.pop() if len(named) == 1 else None
