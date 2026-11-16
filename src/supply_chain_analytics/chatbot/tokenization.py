"""Entity name tokenization and anti-leak detection for chatbot turns.

PRD §16.4:
"A local pre-pass tokenizes catalog-matched customer/carrier names before any LLM call;
these names never reach the LLM. Unmatched mentions are scrubbed of secrets/PII and
sent as-is, and the Planner asks for clarification."

PRD §16.5:
"An unknown token or a real name in LLM output is rejected as a leak."
"The LLM sees tokens (CUST_1, SUP_2); code detokenizes only at the final render step,
after verification."
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Mapping


class EntityLeakError(ValueError):
    """Raised when real customer or carrier names leak into LLM-bound prompts or outputs."""


# Opaque entity tokens (single source of truth for every module that scans for tokens).
TOKEN_PATTERN = re.compile(r"\b(?:CUST|CARR|SUP|PROD|PLANT|WH)_\d+\b")

# One select-list item: names, functions, quoted strings and arithmetic/comparison combinations, optional alias.
_SELECT_ATOM = r"(?:[\w.\"`\[\]*]++(?:\((?:[^()\n]|\([^()\n]*\))*\))?|'[^'\n]*')"
_SELECT_ITEM = _SELECT_ATOM + r"(?:\s*[-+/%<>=|]\s*" + _SELECT_ATOM + r")*+(?:\s+AS\s+\w+)?"
_SELECT_LIST = r"(?:\*|" + _SELECT_ITEM + r"(?:\s*,\s*" + _SELECT_ITEM + r")*)"

_SQL_PATTERNS = (
    # A select list (columns, functions, aliases) followed by FROM <identifier>; prose such as
    # "select a customer from the list" has neither a comma list nor a bare column and is not flagged.
    re.compile(
        r"\bSELECT\s+(?:(?:DISTINCT|ALL)\s+)?"
        + _SELECT_LIST
        + r"\s+FROM\s+(?!(?:the|a|an|this|that|these|those|my|our|your|each|any|all|one)\b)[\w\"\[`(]",
        re.IGNORECASE,
    ),
    # A CASE expression as the select list.
    re.compile(
        r"\bSELECT\s+(?:(?:DISTINCT|ALL)\s+)?CASE\b[^\n]{0,200}?\bEND\b(?:\s+AS\s+\w+)?"
        r"\s+FROM\s+(?!(?:the|a|an|this|that|these|those|my|our|your|each|any|all|one)\b)[\w\"\[`(]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bSELECT\b[^\n]{0,200}?\bFROM\s+[\w.\"\[\]`]+\s+(?:WHERE|JOIN|GROUP\s+BY|ORDER\s+BY|LIMIT|UNION)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+[\w.\"\[\]`]+\s*(?:\(|VALUES\b|SELECT\b|DEFAULT\b)", re.IGNORECASE),
    re.compile(r"\bUPDATE\s+(?:OR\s+\w+\s+)?[\w.\"\[\]`]+\s+SET\s+[\w.\"\[\]`]+\s*=", re.IGNORECASE),
    re.compile(r"\bDELETE\s+FROM\s+[\w.\"\[\]`]+(?:\s+WHERE\b|\s*;|\s*$)", re.IGNORECASE),
    re.compile(
        r"\b(?:DROP|CREATE|ALTER)\s+(?:TEMP(?:ORARY)?\s+|VIRTUAL\s+|UNIQUE\s+)?"
        r"(?:TABLE|VIEW|INDEX|TRIGGER|DATABASE|SCHEMA)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bUNION\s+(?:ALL\s+)?SELECT\b", re.IGNORECASE),
    re.compile(r"\bPRAGMA\b", re.IGNORECASE),
    re.compile(r"\bATTACH\s+DATABASE\b", re.IGNORECASE),
    re.compile(r";\s*(?:SELECT|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|PRAGMA|ATTACH)\b", re.IGNORECASE),
    re.compile(r"\bsqlite_(?:master|schema|sequence)\b", re.IGNORECASE),
)

_PATH_PATTERNS = (
    re.compile(r"(?<![\w/.~-])/(?:[\w.-]+/)+[\w.-]*"),
    re.compile(r"(?<![\w/])/(?:etc|home|root|tmp|var|usr|proc|opt|mnt|srv|dev|sys|bin|boot)\b"),
    re.compile(r"(?<![\w/])~/[\w.-]+"),
    re.compile(r"\b[A-Za-z]:(?:\\|/[\w.$-]{2,})"),
    re.compile(r"\\\\[\w.$-]+\\[\w.$-]+"),
    re.compile(r"\bfile://"),
    re.compile(r"(?<![\w-])[\w-]++\.(?:sqlite3?|db|py|pyc|jsonl|env|toml|ini|pem)\b"),
    re.compile(r"(?<![\w.])\.env\b"),
)

_SECRET_PATTERNS = (
    re.compile(r"\bgsk_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}"),
    re.compile(r"\b(?:postgres(?:ql)?|mysql|mariadb|mssql|sqlite|redis|mongodb(?:\+srv)?)(?:\+\w+)?://\S+"),
    re.compile(
        r"\b(?:api[_-]?key|secret|passw(?:or)?d|access[_-]?token|auth[_-]?token|client[_-]?secret)\b\s*[:=]\s*\S{6,}",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:DATABASE_URL|GROQ_API_KEY|LANGSMITH_API_KEY|LANGCHAIN_API_KEY)\b"),
    re.compile(r"\bSecretStr\b"),
)

_ERROR_PATTERNS = (
    re.compile(r"Traceback \(most recent call last\):"),
    re.compile(r'\bFile "[^"]+", line \d+'),
    re.compile(r"\b[A-Z][A-Za-z]*(?:Error|Exception):"),
    re.compile(r"\b(?:sqlite3\.)?(?:Operational|Integrity|Programming|Interface|Database)Error\b"),
    re.compile(r"\bno such (?:table|column)\b", re.IGNORECASE),
)

_FORBIDDEN_CATEGORIES = (
    ("SQL", _SQL_PATTERNS),
    ("PATH", _PATH_PATTERNS),
    ("SECRET", _SECRET_PATTERNS),
    ("ERROR", _ERROR_PATTERNS),
)


def scan_forbidden_content(text: str) -> tuple[str, ...]:
    """Return the categories (SQL, PATH, SECRET, ERROR) of forbidden content found in text (PRD §16.5 item 7)."""
    return tuple(
        category
        for category, patterns in _FORBIDDEN_CATEGORIES
        if any(pattern.search(text) for pattern in patterns)
    )


_PII_PATTERNS = [
    # Secret keys / API tokens
    re.compile(r"\b(?:sk-[a-zA-Z0-9_-]{10,}|gsk_[a-zA-Z0-9_-]{10,})\b"),
    *_SECRET_PATTERNS,
    # Emails
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),
    # Phone numbers
    re.compile(r"\b(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
]


@dataclass(slots=True)
class TokenCatalog:
    """Bidirectional mapping between real entities and opaque tokens."""

    _customer_to_token: dict[str, str] = field(default_factory=dict)
    _carrier_to_token: dict[str, str] = field(default_factory=dict)
    _token_to_name: dict[str, str] = field(default_factory=dict)
    _token_to_id: dict[str, str] = field(default_factory=dict)
    _cust_counter: int = 0
    _carr_counter: int = 0

    def register_customer(self, customer_id: str, display_name: str) -> str:
        """Register or retrieve an existing opaque token for a customer."""
        if customer_id in self._customer_to_token:
            return self._customer_to_token[customer_id]
        self._cust_counter += 1
        token = f"CUST_{self._cust_counter}"
        self._customer_to_token[customer_id] = token
        self._token_to_name[token] = display_name
        self._token_to_id[token] = customer_id
        return token

    def register_carrier(self, carrier_id: str, display_name: str) -> str:
        """Register or retrieve an existing opaque token for a carrier."""
        if carrier_id in self._carrier_to_token:
            return self._carrier_to_token[carrier_id]
        self._carr_counter += 1
        token = f"CARR_{self._carr_counter}"
        self._carrier_to_token[carrier_id] = token
        self._token_to_name[token] = display_name
        self._token_to_id[token] = carrier_id
        return token

    def get_carrier_token(self, carrier_id: str) -> str | None:
        """Existing opaque token for a carrier ID, or None when the carrier was never registered."""
        return self._carrier_to_token.get(carrier_id)

    def get_customer_token(self, customer_id: str) -> str | None:
        """Existing opaque token for a customer ID, or None when the customer was never registered."""
        return self._customer_to_token.get(customer_id)

    def get_name(self, token: str) -> str | None:
        """Lookup original display name by opaque token."""
        return self._token_to_name.get(token)

    def get_id(self, token: str) -> str | None:
        """Lookup entity ID by opaque token."""
        return self._token_to_id.get(token)

    def has_token(self, token: str) -> bool:
        """Check if token is recognized in this turn's catalog."""
        return token in self._token_to_name

    def all_tokens(self) -> list[str]:
        """Return list of all registered tokens."""
        return list(self._token_to_name.keys())

    def all_names(self) -> list[str]:
        """Return list of all registered real names."""
        return list(self._token_to_name.values())

    def all_ids(self) -> list[str]:
        """Return list of all registered entity IDs."""
        return list(self._token_to_id.values())


def find_unknown_tokens(text: str, catalog: TokenCatalog) -> tuple[str, ...]:
    """Return sorted entity-token-shaped strings in text that are not registered in the catalog."""
    registered = set(catalog.all_tokens())
    return tuple(sorted(set(TOKEN_PATTERN.findall(text)) - registered))


_FEEDBACK_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_COMPACT_STRIP_RE = re.compile(r"[\s\-_./]+")
_DIGIT_RUN_RE = re.compile(r"\d{4,}")
GENERIC_MODEL_FEEDBACK = "Tool arguments were rejected. Use only approved tools, valid tokens and schema values."


def _compact(value: str) -> str:
    return _COMPACT_STRIP_RE.sub("", value.casefold())


def _feedback_mentions_entity(text: str, catalog: TokenCatalog) -> bool:
    registered = set(catalog.all_tokens())
    scan = TOKEN_PATTERN.sub(lambda m: " " if m.group(0) in registered else m.group(0), text)
    compact_scan = _compact(scan)
    for value in (*catalog.all_names(), *catalog.all_ids()):
        stripped = value.strip()
        compact = _compact(stripped)
        if not compact:
            continue
        if len(compact) >= 3:
            if compact in compact_scan:
                return True
        elif re.search(rf"(?<!\w){re.escape(stripped)}(?!\w)", scan, re.IGNORECASE):
            return True
    for entity_id in catalog.all_ids():
        for run in _DIGIT_RUN_RE.findall(entity_id):
            if re.search(rf"(?<!\d){re.escape(run)}(?!\d)", scan):
                return True
    return False


def sanitize_model_feedback(
    code: str,
    text: str,
    catalog: TokenCatalog | None,
    *,
    max_chars: int,
    overflow: str = "generic",
    generic: str = GENERIC_MODEL_FEEDBACK,
) -> str:
    """Build model-bound feedback that never carries real entity names or resolved IDs (PRD §16.5).

    Matching is normalisation-insensitive (case, whitespace, ``-_./``) so reformatted names still match.
    ``overflow`` is "generic" (replace long text) or "truncate" (cut at the last "; " within ``max_chars``).
    """
    safe_code = code if isinstance(code, str) and _FEEDBACK_CODE_RE.fullmatch(code) else "LLM_FAULT"
    body = text or ""
    if catalog is not None and _feedback_mentions_entity(body, catalog):
        return f"{safe_code}: {generic}"
    result = f"{safe_code}: {body}"
    if len(result) <= max_chars:
        return result
    if overflow == "truncate":
        cut = result[:max_chars]
        idx = cut.rfind("; ")
        if idx > len(safe_code) + 1:
            return cut[:idx]
        return f"{safe_code}: {generic}"[:max_chars]
    return f"{safe_code}: {generic}"


def scrub_pii(text: str) -> str:
    """Scrub common secrets, API keys, emails, and phone numbers from raw user input."""
    scrubbed = text
    for pattern in _PII_PATTERNS:
        scrubbed = pattern.sub("[REDACTED]", scrubbed)
    return scrubbed


def tokenize_entities(
    question: str,
    catalog: TokenCatalog,
    known_customers: Mapping[str, str],
    known_carriers: Mapping[str, str],
) -> str:
    """Tokenize catalog-matched customer and carrier names in user input.

    Replaces matched real entity names with opaque tokens (CUST_1, CARR_1).
    Scrubs secrets and PII.
    """
    cleaned = scrub_pii(question)

    # Sort candidates by name length descending so longer phrases match first
    candidates: list[tuple[str, str, str]] = []
    for c_id, c_name in known_customers.items():
        if c_name.strip():
            candidates.append((c_name.strip(), c_id, "customer"))
    for cr_id, cr_name in known_carriers.items():
        if cr_name.strip():
            candidates.append((cr_name.strip(), cr_id, "carrier"))

    candidates.sort(key=lambda item: len(item[0]), reverse=True)

    result = cleaned
    for name, entity_id, kind in candidates:
        # Match as whole phrase (word-boundary safe)
        pattern = re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE)
        if pattern.search(result):
            if kind == "customer":
                token = catalog.register_customer(entity_id, name)
            else:
                token = catalog.register_carrier(entity_id, name)
            result = pattern.sub(token, result)

    return result


def assert_no_entity_leak(text: str, catalog: TokenCatalog) -> None:
    """Assert that no real cataloged entity names appear in the given text.

    Raises:
        EntityLeakError: If any real customer or carrier name from catalog appears in text.
    """
    # Exclude structural JSON property keys (e.g. "customer": ) to avoid false positive leaks
    # when an entity in test fixtures is named "Customer" or "Carrier"
    scan_text = re.sub(r'"[A-Za-z0-9_]+"\s*:', '"" :', text)
    for real_name in catalog.all_names():
        stripped = real_name.strip()
        if len(stripped) >= 3:
            pattern = re.compile(rf"\b{re.escape(stripped)}\b", re.IGNORECASE)
            if pattern.search(scan_text):
                raise EntityLeakError(f"Real entity name leaked: '{stripped}'")


def mentions_catalog_entity(text: str, catalog: TokenCatalog) -> bool:
    """True when text holds a registered entity ID or name as a whole word (registered tokens are masked first)."""
    registered = set(catalog.all_tokens())
    scan = TOKEN_PATTERN.sub(lambda m: " " if m.group(0) in registered else m.group(0), text)
    for entity_id in catalog.all_ids():
        stripped = entity_id.strip()
        if stripped and re.search(rf"(?<![\w-]){re.escape(stripped)}(?![\w-])", scan):
            return True
    for name in catalog.all_names():
        stripped = name.strip()
        if len(stripped) >= 3 and re.search(rf"\b{re.escape(stripped)}\b", scan, re.IGNORECASE):
            return True
    return False


def detokenize_text(text: str, catalog: TokenCatalog) -> str:
    """Restore opaque tokens in text to real entity display names for UI display."""
    result = text
    for token in catalog.all_tokens():
        name = catalog.get_name(token)
        if name:
            result = re.sub(rf"\b{re.escape(token)}\b", lambda _m, n=name: n, result)
    return result
