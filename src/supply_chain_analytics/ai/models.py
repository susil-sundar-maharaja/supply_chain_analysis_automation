"""Immutable evidence and persistence contracts for M8-A."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
import hashlib
import json
import re
from typing import Any, Mapping
from uuid import UUID


EVIDENCE_SCHEMA_VERSION = "m8-evidence-v1"
MAX_EVIDENCE_BYTES = 16_384
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class EvidenceContractError(ValueError):
    """Raised for invalid, empty, or oversized analytical evidence."""


class GenerationContractError(ValueError):
    """Raised for an invalid generation request or state transition."""


class GenerationStatus(StrEnum):
    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class SafeErrorCode(StrEnum):
    LEASE_EXPIRED = "LEASE_EXPIRED"
    AUTHENTICATION = "AUTHENTICATION"
    RATE_LIMIT = "RATE_LIMIT"
    TIMEOUT = "TIMEOUT"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    INVALID_OUTPUT = "INVALID_OUTPUT"
    PROVIDER_ERROR = "PROVIDER_ERROR"


class ClaimDisposition(StrEnum):
    CREATED = "CREATED"
    REUSED_SUCCESS = "REUSED_SUCCESS"
    REUSED_PENDING = "REUSED_PENDING"
    REUSED_FAILURE = "REUSED_FAILURE"
    FILTER_LIMIT_REACHED = "FILTER_LIMIT_REACHED"


def canonical_json(value: Any) -> str:
    """Serialize JSON evidence deterministically without lossy float conversion."""
    def default(item: Any) -> str:
        if isinstance(item, (date, datetime, UUID)):
            return str(item) if isinstance(item, UUID) else item.isoformat()
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(f"unsupported evidence type: {type(item).__name__}")

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=default, allow_nan=False)


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def jsonb_text_bytes(value: Any) -> int:
    """Conservative JSONB text-size guard for the matching database check."""
    return len(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8"))


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    evidence_id: str
    kind: str
    facts_json: str

    @classmethod
    def from_facts(cls, evidence_id: str, kind: str, facts: Mapping[str, Any]) -> "EvidenceItem":
        return cls(evidence_id, kind, canonical_json(dict(facts)))

    def __post_init__(self) -> None:
        if not self.evidence_id or not self.kind or not isinstance(json.loads(self.facts_json), dict):
            raise EvidenceContractError("evidence item requires an ID, kind, and JSON object")

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.evidence_id, "kind": self.kind, "facts": json.loads(self.facts_json)}


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    associated_run_id: UUID
    captured_at: datetime
    requested_filters_json: str
    filter_scopes_json: str
    items: tuple[EvidenceItem, ...]
    schema_version: str = EVIDENCE_SCHEMA_VERSION
    scope: str = "cumulative_analytics_at_capture"

    def __post_init__(self) -> None:
        if self.captured_at.tzinfo is None or self.captured_at.utcoffset() is None:
            raise EvidenceContractError("snapshot time must be timezone-aware")
        if self.scope != "cumulative_analytics_at_capture" or self.schema_version != EVIDENCE_SCHEMA_VERSION:
            raise EvidenceContractError("unsupported evidence scope or version")
        if not self.items or len({item.evidence_id for item in self.items}) != len(self.items):
            raise EvidenceContractError("evidence IDs must be nonempty and unique")
        if not isinstance(json.loads(self.requested_filters_json), dict):
            raise EvidenceContractError("requested filters must be a JSON object")
        if not isinstance(json.loads(self.filter_scopes_json), dict):
            raise EvidenceContractError("filter scopes must be a JSON object")
        if len(self.canonical_bytes) > MAX_EVIDENCE_BYTES:
            raise EvidenceContractError("evidence exceeds the 16 KiB limit")
        if jsonb_text_bytes(self.as_dict()) > MAX_EVIDENCE_BYTES:
            raise EvidenceContractError("database evidence exceeds the 16 KiB limit")

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "associated_run_id": str(self.associated_run_id),
            "captured_at": self.captured_at.isoformat(),
            "scope": self.scope,
            "requested_filters": json.loads(self.requested_filters_json),
            "filter_scopes": json.loads(self.filter_scopes_json),
            "items": [item.as_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "EvidenceSnapshot":
        return cls(
            associated_run_id=UUID(str(value["associated_run_id"])),
            captured_at=datetime.fromisoformat(value["captured_at"]),
            requested_filters_json=canonical_json(value["requested_filters"]),
            filter_scopes_json=canonical_json(value["filter_scopes"]),
            items=tuple(
                EvidenceItem.from_facts(item["id"], item["kind"], item["facts"])
                for item in value["items"]
            ),
            schema_version=value["schema_version"],
            scope=value["scope"],
        )

    @property
    def canonical_bytes(self) -> bytes:
        return canonical_json(self.as_dict()).encode("utf-8")

    @property
    def evidence_hash(self) -> str:
        identity = self.as_dict()
        del identity["captured_at"]
        return sha256_json(identity)

    @property
    def filter_hash(self) -> str:
        return sha256_json(json.loads(self.requested_filters_json))

    def provider_dict(self) -> dict[str, Any]:
        """Return a minimized view; raw selected identifiers stay local."""
        value = self.as_dict()
        value.pop("associated_run_id")
        for name in ("requested_filters",):
            value[name] = _minimized_filters(value[name])
        value["filter_scopes"] = {
            key: _minimized_filters(filters)
            for key, filters in value["filter_scopes"].items()
        }
        for item in value["items"]:
            item["facts"].pop("dimension_value", None)
        return value


def _minimized_filters(filters: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "start_date": filters.get("start_date"),
        "end_date": filters.get("end_date"),
        "selected_counts": {
            key: len(filters.get(key, ()))
            for key in ("plant_ids", "warehouse_ids", "customer_ids", "product_categories", "carrier_ids")
        },
        "selection_hash": sha256_json(filters),
    }


@dataclass(frozen=True, slots=True)
class GenerationRequestIdentity:
    run_id: UUID
    filter_hash: str
    evidence_hash: str
    model_id: str
    prompt_version: str
    schema_version: str

    def __post_init__(self) -> None:
        if not SHA256_RE.fullmatch(self.filter_hash) or not SHA256_RE.fullmatch(self.evidence_hash):
            raise GenerationContractError("request hashes must be SHA-256 hex")
        if any(not value.strip() for value in (self.model_id, self.prompt_version, self.schema_version)):
            raise GenerationContractError("request identifiers cannot be blank")

    @classmethod
    def for_snapshot(
        cls, snapshot: EvidenceSnapshot, *, model_id: str, prompt_version: str, schema_version: str
    ) -> "GenerationRequestIdentity":
        return cls(snapshot.associated_run_id, snapshot.filter_hash, snapshot.evidence_hash, model_id, prompt_version, schema_version)

    @property
    def request_key(self) -> str:
        return sha256_json({
            "run_id": str(self.run_id), "filter_hash": self.filter_hash,
            "evidence_hash": self.evidence_hash, "model_id": self.model_id,
            "prompt_version": self.prompt_version, "schema_version": self.schema_version,
        })


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int

    def __post_init__(self) -> None:
        if min(self.prompt_tokens, self.completion_tokens, self.total_tokens) < 0:
            raise GenerationContractError("token counts cannot be negative")
        if self.prompt_tokens + self.completion_tokens != self.total_tokens:
            raise GenerationContractError("token total must match component counts")


@dataclass(frozen=True, slots=True)
class InsightFinding:
    title: str
    observation: str
    evidence_ids: tuple[str, ...]
    uncertainty: str = ""
    suggested_check: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"title": self.title, "observation": self.observation,
                "evidence_ids": list(self.evidence_ids), "uncertainty": self.uncertainty,
                "suggested_check": self.suggested_check}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "InsightFinding":
        if set(value) != {"title", "observation", "evidence_ids", "uncertainty", "suggested_check"}:
            raise GenerationContractError("insight finding has unexpected fields")
        return cls(value["title"], value["observation"], tuple(value["evidence_ids"]),
                   value["uncertainty"], value["suggested_check"])


@dataclass(frozen=True, slots=True)
class ValidatedInsight:
    executive_summary: InsightFinding
    positive_signals: tuple[InsightFinding, ...] = ()
    risks: tuple[InsightFinding, ...] = ()
    possible_drivers: tuple[InsightFinding, ...] = ()
    recommended_checks: tuple[InsightFinding, ...] = ()
    data_quality_caveats: tuple[InsightFinding, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "executive_summary": self.executive_summary.as_dict(),
            **{name: [finding.as_dict() for finding in getattr(self, name)] for name in
               ("positive_signals", "risks", "possible_drivers", "recommended_checks", "data_quality_caveats")},
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ValidatedInsight":
        names = ("positive_signals", "risks", "possible_drivers", "recommended_checks", "data_quality_caveats")
        if set(value) != {"executive_summary", *names}:
            raise GenerationContractError("insight output has unexpected fields")
        return cls(
            executive_summary=InsightFinding.from_dict(value["executive_summary"]),
            **{name: tuple(InsightFinding.from_dict(item) for item in value[name]) for name in names},
        )

    def validate_for(self, snapshot: EvidenceSnapshot) -> None:
        known = {item.evidence_id for item in snapshot.items}
        for name, findings in self.as_dict().items():
            group = [findings] if name == "executive_summary" else findings
            if len(group) > 5:
                raise GenerationContractError("too many insight findings")
            for finding in group:
                if not finding["title"].strip() or not finding["observation"].strip():
                    raise GenerationContractError("insight finding cannot be blank")
                if not finding["evidence_ids"] or not set(finding["evidence_ids"]) <= known:
                    raise GenerationContractError("insight cites unknown or missing evidence")
                if name == "possible_drivers" and not finding["uncertainty"].strip():
                    raise GenerationContractError("possible drivers require uncertainty")
                if len(canonical_json(finding).encode("utf-8")) > 2_048:
                    raise GenerationContractError("insight finding is too long")
        if len(canonical_json(self.as_dict()).encode("utf-8")) > MAX_EVIDENCE_BYTES:
            raise GenerationContractError("insight output exceeds 16 KiB")


@dataclass(frozen=True, slots=True)
class PersistedGenerationRecord:
    generation_id: UUID
    identity: GenerationRequestIdentity
    generation_no: int
    status: GenerationStatus
    evidence_snapshot: EvidenceSnapshot
    validated_output: ValidatedInsight | None
    created_at: datetime
    started_at: datetime
    lease_expires_at: datetime
    finished_at: datetime | None
    token_usage: TokenUsage | None
    safe_error_code: SafeErrorCode | None


@dataclass(frozen=True, slots=True)
class ClaimResult:
    disposition: ClaimDisposition
    record: PersistedGenerationRecord | None = field(default=None)
