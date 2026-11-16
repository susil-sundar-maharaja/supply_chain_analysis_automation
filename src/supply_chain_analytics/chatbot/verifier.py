"""Deterministic code FinalVerifier for the chatbot runtime harness.

Governed by PRD §16.2 and §16.5 item 7:
- Final verification (code, no LLM). Before any answer is returned to the user:
  1. Evidence IDs valid and owned by the turn.
  2. Every rendered number exactly equals its evidence value.
  3. Entity and period match the question.
  4. No name or token leak.
  5. No SQL, path, secret, or raw error text.
  6. Every part of the question is covered or flagged as a limitation.
- A failure returns reason code to the LLM as feedback (answer retry budget 2).
- After retries exhausted: verified statements returned with 'information not available in data'
  for the rest; if none verified, the fixed 'cannot confirm' fallback is returned.
- Reason codes go to the audit record only, never to the user.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
import logging
import re
from typing import Any, Mapping, Sequence

from supply_chain_analytics.chatbot.answer import AnswerStatement
from supply_chain_analytics.chatbot.answer_templates import (
    StatementCode,
    render_statement,
)
from supply_chain_analytics.chatbot.evidence import (
    CandidateClaim,
    EvidenceStore,
    EvidenceValidationInput,
    EvidenceValidator,
    TurnEvidenceRecord,
)
from supply_chain_analytics.chatbot.tool_capabilities import CUSTOMER_SCOPABLE_TOOLS, METADATA_TOOLS
from supply_chain_analytics.chatbot.gateway import TurnContext
from supply_chain_analytics.chatbot.planner import CANNOT_CONFIRM_FALLBACK
from supply_chain_analytics.chatbot.tokenization import (
    EntityLeakError,
    TokenCatalog,
    assert_no_entity_leak,
    find_unknown_tokens,
    scan_forbidden_content,
)

logger = logging.getLogger(__name__)

ENTITY_SCOPE_UNAVAILABLE = "Information not available in data for the requested entity."

PARTIAL_DATA_LIMITATION = (
    "Information not available in data for the remaining requested items."
)

_NUMBER_PATTERN = re.compile(r"\b\d+(?:\.\d+)?\b")
_EVIDENCE_ID_RE = re.compile(r"^E\d{1,4}$")
# Numbers the deterministic templates print themselves (not taken from evidence): none. Counts, date ranges and the
# stale-months setting are carried on the evidence records, so every printed number is grounded by its record.
_TEMPLATE_LITERAL_NUMBERS: dict[StatementCode, tuple[str, ...]] = {}
# Statements that report a limitation instead of a fact: they never cover an answerable question part.
_NOTICE_CODES = frozenset({
    StatementCode.NO_DATA,
    StatementCode.DATA_LIMITATION,
    StatementCode.TRUNCATED_EVIDENCE,
    StatementCode.CARRIER_VEHICLE_NOTE,
    StatementCode.CARRIER_STALE_WARNING,
    StatementCode.CARRIER_EXCLUDED_NOTICE,
})
_QUESTION_PART_CODE = "QUESTION_PART_NOT_COVERED"
_MAX_UNCOVERED_IDS_IN_FEEDBACK = 5
_FORBIDDEN_FEEDBACK = {
    "SQL": "Raw SQL statements detected in output.",
    "PATH": "Internal filesystem paths detected in output.",
    "SECRET": "Credential or secret pattern detected in output.",
    "ERROR": "Internal traceback/stack trace detected in output.",
}


@dataclass(frozen=True, slots=True)
class FinalVerificationRequest:
    """Input payload for deterministic code FinalVerifier."""

    statements: Sequence[AnswerStatement]
    raw_text: str
    final_text: str
    evidence_store: EvidenceStore
    token_catalog: TokenCatalog
    turn_context: TurnContext
    expected_customer_id: str | None = None
    expected_period_label: str | None = None
    expected_period_start: date | None = None
    expected_period_end: date | None = None


@dataclass(frozen=True, slots=True)
class FinalVerificationResult:
    """Outcome of deterministic code FinalVerifier evaluation."""

    is_valid: bool
    verified_statements: tuple[AnswerStatement, ...]
    rejected_statements: tuple[AnswerStatement, ...]
    reason_codes: tuple[str, ...]
    feedback_for_model: str | None
    safe_rendered_text: str


def _normalize_entity(value: Any, catalog: TokenCatalog) -> Any:
    """Translate an opaque entity token (CUST_1) to its resolved id; other values pass through."""
    if isinstance(value, str):
        resolved = catalog.get_id(value.strip())
        if resolved:
            return resolved
    return value


def _normalize_store_entities(store: EvidenceStore, catalog: TokenCatalog) -> EvidenceStore:
    """Return a store whose customer/carrier filters are in the resolved-id form (evidence filters are executor args)."""
    changed = False
    records: list[TurnEvidenceRecord] = []
    for rec in store.records:
        filters = dict(rec.filters or {})
        updated = dict(filters)
        for key in ("customer", "carrier"):
            if key in updated:
                updated[key] = _normalize_entity(updated[key], catalog)
        dim_value = rec.dimension_value
        if rec.dimension in ("customer", "carrier") and dim_value is not None:
            dim_value = _normalize_entity(dim_value, catalog)
        if updated != filters or dim_value != rec.dimension_value:
            changed = True
            rec = replace(rec, filters=updated, dimension_value=dim_value)
        records.append(rec)
    return replace(store, records=tuple(records)) if changed else store


_ISO_DATE = r"\d{4}-\d{2}-\d{2}"
_ISO_DATE_RE = re.compile(_ISO_DATE)


def _evidence_dates(store: EvidenceStore) -> set[str]:
    """Every ISO date present in evidence fields: period bounds, dimension values and details (nested)."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str):
            found.update(_ISO_DATE_RE.findall(value))
        elif isinstance(value, date):
            found.add(value.isoformat())
        elif isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple, set)):
            for item in value:
                walk(item)

    for rec in store.records:
        walk(rec.period_start)
        walk(rec.period_end)
        walk(rec.dimension_value)
        walk(rec.value)
        walk(rec.details)
    return found


def _scrub_evidence_dates(text: str, store: EvidenceStore) -> str:
    """Remove ISO dates that appear in evidence so their digits are not read as ungrounded numbers.

    A date present in the text but absent from evidence is left in place and flagged by the numeric check.
    """
    allowed = _evidence_dates(store)
    return _ISO_DATE_RE.sub(lambda m: " " if m.group(0) in allowed else m.group(0), text)


def _numeric_variants(value: Any) -> set[Decimal]:
    """Decimal value of a number-like input plus the rounded forms templates print (.1f/.2f) and its magnitude."""
    if value is None or isinstance(value, bool):
        return set()
    try:
        number = Decimal(str(value).strip())
    except Exception:
        return set()
    if not number.is_finite():
        return set()
    variants = {number, abs(number)}
    for fmt in (".1f", ".2f"):
        variants.add(Decimal(format(number, fmt)))
        variants.add(abs(Decimal(format(number, fmt))))
        try:
            variants.add(abs(Decimal(format(float(number), fmt))))
        except (ValueError, OverflowError):
            pass
    return variants


def _text_numbers(text: str) -> set[str]:
    return set(_NUMBER_PATTERN.findall(text))


def _record_numbers(rec: TurnEvidenceRecord) -> set[Decimal]:
    """Every number a template may legitimately print from this record (value, metric, dimension and nested details)."""
    found: set[Decimal] = set()

    def walk(value: Any) -> None:
        if value is None or isinstance(value, (bool, date)):
            return
        if isinstance(value, (int, float, Decimal)):
            found.update(_numeric_variants(value))
            for match in _NUMBER_PATTERN.findall(str(value)):  # digits of a printed scientific-notation form
                found.update(_numeric_variants(match))
        elif isinstance(value, str):
            found.update(_numeric_variants(value))
            for match in _NUMBER_PATTERN.findall(value):
                found.update(_numeric_variants(match))
        elif isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk(item)

    for field_value in (rec.value, rec.metric_name, rec.dimension_value, rec.details):
        walk(field_value)
    return found


def _safe_evidence_ids(ids: Sequence[str]) -> str:
    """Cited evidence IDs for feedback: only code-shaped IDs are echoed; anything else is summarised."""
    shown = [i for i in ids if isinstance(i, str) and _EVIDENCE_ID_RE.fullmatch(i)]
    parts = list(shown)
    if len(shown) != len(ids):
        parts.append("an invalid evidence ID")
    return ", ".join(parts) or "none"


def _required_steps(
    store: EvidenceStore, answerable: Sequence[TurnEvidenceRecord], turn_id: str
) -> dict[tuple, list[str]]:
    """Answerable evidence IDs per distinct executed step; identical duplicate steps share one signature."""
    answerable_ids = {rec.evidence_id for rec in answerable}
    by_step: dict[int, list[TurnEvidenceRecord]] = {}
    for rec in store.records:
        if rec.turn_id == turn_id:
            by_step.setdefault(rec.source_step, []).append(rec)
    required: dict[tuple, list[str]] = {}
    for recs in by_step.values():
        ids = sorted(rec.evidence_id for rec in recs if rec.evidence_id in answerable_ids)
        if not ids:
            continue
        signature = tuple(sorted(
            (rec.source_tool, rec.metric_name, str(rec.value), rec.unit, str(rec.kpi_key), str(rec.period_start),
             str(rec.period_end), str(rec.dimension), str(rec.dimension_value),
             tuple(sorted((str(k), str(v)) for k, v in (rec.filters or {}).items() if v is not None)))
            for rec in recs
        ))
        required.setdefault(signature, []).extend(ids)
    return required


class FinalVerifier:
    """Deterministic, code-only verifier enforcing PRD §16.5 item 7 invariants."""

    def verify(self, request: FinalVerificationRequest) -> FinalVerificationResult:
        catalog = request.token_catalog
        turn = request.turn_context
        raw_store = request.evidence_store
        store = _normalize_store_entities(raw_store, catalog)

        reason_codes: list[str] = []
        model_feedback_items: list[str] = []

        def add_reason(code: str) -> None:
            if code not in reason_codes:
                reason_codes.append(code)

        # Pre-pass: turn-owned records cited by each statement and the numbers each may legitimately render.
        stmt_records_by_idx: dict[int, list[TurnEvidenceRecord]] = {}
        stmt_allowed_by_idx: dict[int, set[Decimal]] = {}
        allowed_all: set[Decimal] = set()
        for idx, stmt in enumerate(request.statements):
            cited: list[TurnEvidenceRecord] = []
            for eid in stmt.evidence_ids:
                rec = store.get(eid)
                if rec is not None and rec.turn_id == turn.turn_id:
                    cited.append(rec)
            stmt_records_by_idx[idx] = cited
            allowed: set[Decimal] = set()
            for rec in cited:
                allowed |= _record_numbers(rec)
            if isinstance(stmt.statement_code, StatementCode):
                for literal in _TEMPLATE_LITERAL_NUMBERS.get(stmt.statement_code, ()):
                    allowed |= _numeric_variants(literal)
            stmt_allowed_by_idx[idx] = allowed
            allowed_all |= allowed
        for lim in store.limitations:
            for match in _NUMBER_PATTERN.findall(lim.description):
                allowed_all |= _numeric_variants(match)

        # 1. Check forbidden content across both raw and final texts (whole text)
        for text in (request.raw_text, request.final_text):
            for category in scan_forbidden_content(text):
                add_reason("FORBIDDEN_CONTENT_DETECTED")
                model_feedback_items.append(_FORBIDDEN_FEEDBACK[category])

        # 2. Check anti-leak before detokenization and unmapped token leaks
        try:
            assert_no_entity_leak(request.raw_text, catalog)
        except EntityLeakError:
            add_reason("ENTITY_LEAK_DETECTED")
            # Never echo the leaked name back to the model (PRD §16.5): code only.
            model_feedback_items.append("Output contained real entity names. Use opaque tokens only.")

        if find_unknown_tokens(request.raw_text, catalog) or find_unknown_tokens(request.final_text, catalog):
            add_reason("UNKNOWN_TOKEN_LEAK")
            model_feedback_items.append("UNKNOWN_TOKEN_LEAK: output referenced unregistered entity tokens.")

        # Check all numbers appearing in raw_text and final_text against the numbers of the cited evidence
        raw_final_numbers = _text_numbers(_scrub_evidence_dates(request.raw_text, raw_store)) | _text_numbers(
            _scrub_evidence_dates(request.final_text, raw_store)
        )
        ungrounded_in_text = {n for n in raw_final_numbers if Decimal(n) not in allowed_all}
        if ungrounded_in_text:
            add_reason("NUMERIC_MISMATCH")
            model_feedback_items.append(
                f"Rendered text contains ungrounded numbers {sorted(ungrounded_in_text)}."
            )

        # 3. Statement-level verification
        verified: list[AnswerStatement] = []
        rejected: list[AnswerStatement] = []

        # 3a. Grounding (evidence ids, turn ownership, entity, period, KPI, causal, action) is delegated
        # to EvidenceValidator; one claim per cited statement (PRD §16.5 item 3).
        claims: list[CandidateClaim] = []
        for idx, stmt in enumerate(request.statements):
            if not isinstance(stmt.statement_code, StatementCode):
                continue
            if stmt.statement_code == StatementCode.NO_DATA or not stmt.evidence_ids:
                continue
            claims.append(
                CandidateClaim(
                    claim_id=f"S{idx}",
                    evidence_ids=tuple(stmt.evidence_ids),
                    statement_code=stmt.statement_code.value,
                    claim_type="ACTION" if stmt.statement_code == StatementCode.DIAGNOSTIC_ACTION else "FACT",
                    is_causal=stmt.statement_code == StatementCode.DIAGNOSTIC_FACT,
                )
            )
        expected_entities: dict[str, Any] = {}
        if request.expected_customer_id:
            expected_entities["customer"] = _normalize_entity(request.expected_customer_id, catalog)

        def validate(claims_to_check: list[CandidateClaim]):
            return EvidenceValidator().validate(
                EvidenceValidationInput(
                    claims=claims_to_check,
                    evidence_store=store,
                    turn_context=turn,
                    expected_entities=expected_entities,
                    expected_period_start=request.expected_period_start,
                    expected_period_end=request.expected_period_end,
                )
            )

        grounding = validate(claims)
        rejected_by_claim = {claim.claim_id: code for claim, code in grounding.rejected_claims}

        scope_unavailable_only = True  # every rejection is an entity mismatch on a non-scopable tool
        for idx, stmt in enumerate(request.statements):
            stmt_reasons: list[str] = []

            if not isinstance(stmt.statement_code, StatementCode):
                # Never echo the LLM-supplied code string back (PRD §16.5).
                add_reason("UNKNOWN_STATEMENT_CODE")
                model_feedback_items.append("UNKNOWN_STATEMENT_CODE: select statement_code from the catalog only.")
                rejected.append(stmt)
                scope_unavailable_only = False
                continue
            code_value = stmt.statement_code.value

            # Check NO_DATA statement (always allowed when store is empty or partial)
            if stmt.statement_code == StatementCode.NO_DATA:
                verified.append(stmt)
                continue

            if not stmt.evidence_ids:
                stmt_reasons.append("MISSING_EVIDENCE_CITATION")
                model_feedback_items.append(f"Statement {code_value} cited no evidence IDs.")

            grounding_code = rejected_by_claim.get(f"S{idx}")
            if grounding_code is not None:
                stmt_reasons.append(grounding_code)
                # Codes and code-shaped evidence ids only: never entity names, filter values, resolved ids or LLM text.
                model_feedback_items.append(
                    f"Statement {code_value} rejected: {grounding_code} "
                    f"(cited evidence {_safe_evidence_ids(stmt.evidence_ids)})."
                )

            stmt_records = stmt_records_by_idx[idx]
            if grounding_code is not None and not (
                grounding_code == "ENTITY_MISMATCH"
                and stmt_records
                and all(r.source_tool not in CUSTOMER_SCOPABLE_TOOLS and not r.filters.get("customer") for r in stmt_records)
            ):
                scope_unavailable_only = False

            # The statement's own rendering (tokenized store) is what the partial path would show the user.
            rendered = render_statement(stmt, raw_store)
            if scan_forbidden_content(rendered):
                stmt_reasons.append("FORBIDDEN_CONTENT_DETECTED")
                model_feedback_items.append(f"Statement {code_value} rejected: FORBIDDEN_CONTENT_DETECTED.")
            if find_unknown_tokens(rendered, catalog):
                stmt_reasons.append("UNKNOWN_TOKEN_LEAK")
                model_feedback_items.append(f"Statement {code_value} rejected: UNKNOWN_TOKEN_LEAK.")

            # Numeric integrity: every number the statement renders must come from its own cited records.
            stmt_numbers = _text_numbers(_scrub_evidence_dates(rendered, raw_store))
            fabricated_numbers = {n for n in stmt_numbers if Decimal(n) not in stmt_allowed_by_idx[idx]}
            if fabricated_numbers:
                stmt_reasons.append("NUMERIC_MISMATCH")
                model_feedback_items.append(
                    f"Statement {code_value} contains ungrounded numbers {sorted(fabricated_numbers)}."
                )

            for code in stmt_reasons:
                add_reason(code)

            if not stmt_reasons:
                verified.append(stmt)
            else:
                rejected.append(stmt)

        # Records of the turn that answer the requested entity/period (shared by 3b and 3c), computed once.
        answerable_cache: list[list[TurnEvidenceRecord]] = []

        def answerable_records() -> list[TurnEvidenceRecord]:
            if not answerable_cache:
                candidates = [
                    rec
                    for rec in store.records
                    if rec.source_tool not in METADATA_TOOLS
                    and rec.turn_id == turn.turn_id
                    # A no-data record (no value, or zero eligible rows) is what a correct NO_DATA answer rests on.
                    and rec.value is not None
                    and rec.details.get("eligible_rows") != 0
                ]
                probes = [
                    CandidateClaim(
                        claim_id=f"N{i}",
                        evidence_ids=(rec.evidence_id,),
                        statement_code=StatementCode.KPI_VALUE.value,
                        claim_type="FACT",
                    )
                    for i, rec in enumerate(candidates)
                ]
                ok = {c.claim_id for c in validate(probes).validated_claims} if probes else set()
                answerable_cache.append([rec for i, rec in enumerate(candidates) if f"N{i}" in ok])
            return answerable_cache[0]

        # 3b. A lone NO_DATA answer is only acceptable when no evidence of the turn answers the same entity/period.
        no_data_with_evidence = False
        if (
            verified
            and not rejected
            and all(s.statement_code == StatementCode.NO_DATA for s in verified)
        ):
            if answerable_records():
                no_data_with_evidence = True
                add_reason("NO_DATA_WITH_EVIDENCE")
                model_feedback_items.append(
                    "NO_DATA_WITH_EVIDENCE: evidence exists for the requested entity and period; "
                    "answer from it with approved statement codes."
                )
                rejected.extend(verified)
                verified = []

        # 3c. Every executed step that has answerable evidence must be cited by a verified fact-bearing statement.
        if not no_data_with_evidence and not rejected:
            required = _required_steps(store, answerable_records(), turn.turn_id)
            cited = {
                eid
                for stmt in verified
                if isinstance(stmt.statement_code, StatementCode) and stmt.statement_code not in _NOTICE_CODES
                for eid in stmt.evidence_ids
            }
            uncovered_ids: list[str] = []
            for ids in required.values():
                if not cited.intersection(ids):
                    uncovered_ids.extend(ids[:_MAX_UNCOVERED_IDS_IN_FEEDBACK])
            if uncovered_ids:
                add_reason(_QUESTION_PART_CODE)
                model_feedback_items.append(
                    f"{_QUESTION_PART_CODE}: no statement cites evidence "
                    f"{_safe_evidence_ids(uncovered_ids[:_MAX_UNCOVERED_IDS_IN_FEEDBACK])} from an executed step; "
                    "cite at least one of them with an approved statement code."
                )

        # 4. Synthesize final safe text
        if not reason_codes and len(rejected) == 0:
            is_valid = True
            safe_text = request.final_text
            feedback = None
        else:
            is_valid = False
            feedback = "; ".join(dict.fromkeys(model_feedback_items))
            if verified:
                # Partial answer: render verified statements, append limitation for remainder
                # Rendered from the original (tokenized) store; the harness render step detokenizes once.
                verified_raw_parts = list(dict.fromkeys(render_statement(s, raw_store) for s in verified))
                safe_text = "\n".join(verified_raw_parts) + f"\n{PARTIAL_DATA_LIMITATION}"
                if scan_forbidden_content(safe_text) or find_unknown_tokens(safe_text, catalog):
                    safe_text = CANNOT_CONFIRM_FALLBACK
                elif reason_codes == [_QUESTION_PART_CODE] and all(
                    isinstance(v.statement_code, StatementCode) and v.statement_code in _NOTICE_CODES
                    for v in verified
                ):
                    safe_text = CANNOT_CONFIRM_FALLBACK  # a notice alone never answers the question
            elif reason_codes == ["ENTITY_MISMATCH"] and rejected and scope_unavailable_only:
                # The cited tool cannot be filtered to the requested entity: report it as unavailable data.
                safe_text = ENTITY_SCOPE_UNAVAILABLE
            else:
                safe_text = CANNOT_CONFIRM_FALLBACK

        return FinalVerificationResult(
            is_valid=is_valid,
            verified_statements=tuple(verified),
            rejected_statements=tuple(rejected),
            reason_codes=tuple(reason_codes),
            feedback_for_model=feedback,
            safe_rendered_text=safe_text,
        )

