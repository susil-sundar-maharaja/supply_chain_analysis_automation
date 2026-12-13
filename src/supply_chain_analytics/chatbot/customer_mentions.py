"""CHAT-FIX-1: resolve customer mentions that omit the catalog code, in code and before any LLM call.

Catalog names look like "Omega Engineering C038 Pvt Ltd"; people type "omega engineering pvt ltd",
"omega engineering c038" or "CUS0038". The core name is the catalog name without its code and legal
suffix. Matching is whole-word and case-insensitive; IDs are never guessed (PRD §16.4: code resolves,
an ambiguous customer gets code-built candidates).
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Mapping

MAX_CANDIDATES = 5
MAX_REPLY_WORDS = 6
_CODE = re.compile(r"\bC\d{2,}\b", re.IGNORECASE)
_SUFFIX = r"(?:\s+(?:pvt\.?\s+ltd\.?|private\s+limited|ltd\.?|limited))?"
# CHAT-FIX-2: a typo ("unit engineering" for "Unity Engineering") is only ever a suggestion.
FUZZY_CUTOFF = 0.85
_FUZZY_BAND = 0.03
_MIN_FUZZY_CORE = 6
_WORD = re.compile(r"[A-Za-z0-9&.'-]+")
_YES = {"yes", "y", "yeah", "yep", "ok", "okay", "correct", "right"}


@dataclass(frozen=True, slots=True)
class CustomerMention:
    customer_ids: tuple[str, ...] = ()
    phrase: str = ""
    explicit: bool = False  # Every match was named by ID or code: never ambiguous, never a "which one?".
    fuzzy: bool = False  # Close spelling only (CHAT-FIX-2): always confirmed by the user, never used silently.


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
        return _fuzzy_mention(question, customers)
    phrase = max((hits[cid] for cid in chosen), key=len)
    return CustomerMention(tuple(sorted(chosen)), phrase, explicit=bool(codes))


def _fuzzy_mention(question: str, customers: Mapping[str, str]) -> CustomerMention:
    """Customers whose core name is spelled closely (not exactly) by a run of words in the question."""
    words = list(_WORD.finditer(question))
    scores: dict[str, tuple[float, int, int]] = {}
    for cid, name in customers.items():
        core = _core(name).casefold()
        size = len(core.split())
        if len(core) < _MIN_FUZZY_CORE or not size:
            continue
        for start in range(len(words) - size + 1):
            window = words[start:start + size]
            text = " ".join(w.group(0).casefold() for w in window)
            ratio = SequenceMatcher(None, text, core).ratio()
            if ratio >= FUZZY_CUTOFF and ratio > scores.get(cid, (0.0, 0, 0))[0]:
                scores[cid] = (ratio, window[0].start(), window[-1].end())
    if not scores:
        return CustomerMention()
    best = max(score for score, _, _ in scores.values())
    chosen = sorted(cid for cid, (score, _, _) in scores.items() if score >= best - _FUZZY_BAND)
    _, start, end = scores[chosen[0]]
    suffix = re.match(_SUFFIX, question[end:], re.IGNORECASE)
    phrase = question[start:end + (suffix.end() if suffix else 0)]
    return CustomerMention(tuple(chosen), phrase, explicit=False, fuzzy=True)


def match_reply_to_candidates(reply: str, candidates: tuple[str, ...], customers: Mapping[str, str]) -> str | None:
    """The one candidate a short clarification reply names by code or ID, else None.

    A longer message is a new question (advisor F1): it must not re-run the old one.
    """
    if len(reply.split()) > MAX_REPLY_WORDS:
        return None
    if len(candidates) == 1 and reply.strip().strip(".!").casefold() in _YES:
        return candidates[0] if candidates[0] in customers else None
    picked = {cid for cid in candidates if cid in customers and (
        re.search(rf"\b{re.escape(cid)}\b", reply, re.IGNORECASE)
        or (_code(customers[cid]) and re.search(rf"\b{re.escape(_code(customers[cid]))}\b", reply, re.IGNORECASE)))}
    return picked.pop() if len(picked) == 1 else None


def candidates_message(phrase: str, candidate_ids: tuple[str, ...], customers: Mapping[str, str],
                       *, fuzzy: bool = False) -> str:
    if len(candidate_ids) > MAX_CANDIDATES:
        return (f'Many customers match "{phrase}". Please give the full customer name or its code '
                '(for example C038).')
    names = ', '.join(customers[cid] for cid in candidate_ids)
    example = _code(customers[candidate_ids[0]]) or candidate_ids[0]
    if fuzzy:
        options = names if len(candidate_ids) == 1 else f"one of {names}"
        return (f'No customer is named exactly "{phrase}". Did you mean {options}? '
                f'Reply with the code, for example {example.upper()}.')
    return (f'More than one customer matches "{phrase}": {names}. Which one? '
            f'Reply with the code, for example {example.upper()}.')
