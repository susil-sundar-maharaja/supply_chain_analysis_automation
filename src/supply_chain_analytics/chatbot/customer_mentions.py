"""CHAT-FIX-1: resolve customer mentions that omit the catalog code, in code and before any LLM call.

Catalog names look like "Omega Engineering C038 Pvt Ltd"; people type "omega engineering pvt ltd",
"omega engineering c038" or "CUS0038". The core name is the catalog name without its code and legal
suffix. Matching is whole-word and case-insensitive; IDs are never guessed (PRD §16.4: code resolves,
an ambiguous customer gets code-built candidates).
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping

MAX_CANDIDATES = 5
MAX_REPLY_WORDS = 6
_CODE = re.compile(r"\bC\d{2,}\b", re.IGNORECASE)
_SUFFIX = r"(?:\s+(?:pvt\.?\s+ltd\.?|private\s+limited|ltd\.?|limited))?"


@dataclass(frozen=True, slots=True)
class CustomerMention:
    customer_ids: tuple[str, ...] = ()
    phrase: str = ""
    explicit: bool = False  # Every match was named by ID or code: never ambiguous, never a "which one?".


def _core(name: str) -> str:
    without_code = _CODE.sub(" ", name)
    without_suffix = re.sub(_SUFFIX + r"\s*$", "", " ".join(without_code.split()), flags=re.IGNORECASE)
    return without_suffix.strip()


def _code(name: str) -> str | None:
    found = _CODE.search(name)
    return found.group(0).casefold() if found else None


def match_customer_mention(question: str, customers: Mapping[str, str]) -> CustomerMention:
    """Customers the question names by core name, code or ID (sorted IDs) and the matched phrase."""
    by_id = [cid for cid in customers if re.search(rf"\b{re.escape(cid)}\b", question, re.IGNORECASE)]
    if by_id:
        return CustomerMention(tuple(sorted(by_id)), by_id[0], explicit=True)
    hits: dict[str, str] = {}
    for cid, name in customers.items():
        core = _core(name)
        if not core:
            continue
        pattern = re.compile(rf"\b{re.escape(core)}(?:\s+{_CODE.pattern})?{_SUFFIX}\b", re.IGNORECASE)
        found = pattern.search(question)
        if found:
            hits[cid] = found.group(0)
    codes = {cid for cid in hits if _code(customers[cid]) and re.search(
        rf"\b{re.escape(_code(customers[cid]))}\b", question, re.IGNORECASE)}
    chosen = codes or set(hits)
    if not chosen:
        return CustomerMention()
    phrase = max((hits[cid] for cid in chosen), key=len)
    return CustomerMention(tuple(sorted(chosen)), phrase, explicit=bool(codes))


def match_reply_to_candidates(reply: str, candidates: tuple[str, ...], customers: Mapping[str, str]) -> str | None:
    """The one candidate a short clarification reply names by code or ID, else None.

    A longer message is a new question (advisor F1): it must not re-run the old one.
    """
    if len(reply.split()) > MAX_REPLY_WORDS:
        return None
    picked = {cid for cid in candidates if cid in customers and (
        re.search(rf"\b{re.escape(cid)}\b", reply, re.IGNORECASE)
        or (_code(customers[cid]) and re.search(rf"\b{re.escape(_code(customers[cid]))}\b", reply, re.IGNORECASE)))}
    return picked.pop() if len(picked) == 1 else None


def candidates_message(phrase: str, candidate_ids: tuple[str, ...], customers: Mapping[str, str]) -> str:
    if len(candidate_ids) > MAX_CANDIDATES:
        return (f'Many customers match "{phrase}". Please give the full customer name or its code '
                '(for example C038).')
    names = ', '.join(customers[cid] for cid in candidate_ids)
    example = _code(customers[candidate_ids[0]]) or candidate_ids[0]
    return (f'More than one customer matches "{phrase}": {names}. Which one? '
            f'Reply with the code, for example {example.upper()}.')
