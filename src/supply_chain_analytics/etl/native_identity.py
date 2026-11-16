"""SQLite-native M4 identity. Historical identities require independent P0-D1 recovery.

The storage envelope and canonical run/mask bytes stay v2. The logic domain is
new: no PostgreSQL implementation, table metadata or driver version is trusted
as an input. Source and runtime inputs are recomputed at every boundary, never
cached or inferred from a persisted identity. This is not a history dispatcher.
"""
from __future__ import annotations

import hashlib
from importlib.metadata import version
from pathlib import Path
import re
import sqlite3
import sys
from typing import Iterable
from uuid import UUID

import numpy as np
import pandas as pd
import pandera

from supply_chain_analytics.etl.batch_checkpoint import validate_mask_order
from supply_chain_analytics.etl.checkpoint import _json
from supply_chain_analytics.etl.models import ETLRecoveryError


LOGIC_DOMAIN = b"sqlite-native-v1\n"
# Paths are package-relative, ordered and included in the hash. Include actual
# bounded ETL, canonical serializers, neutral contracts, SQLite persistence and
# load codecs/algorithms. Retained PostgreSQL repositories/tables are excluded.
LOGIC_FILES = (
    "etl/native_identity.py", "etl/contracts.py", "etl/models.py",
    "etl/schemas.py", "etl/quality.py", "etl/checkpoint.py", "etl/pipeline.py",
    "etl/spool.py", "etl/batch_quality.py", "etl/batch_checkpoint.py",
    "etl/batch_pipeline.py", "sqlite_ops/etl.py", "sqlite_ops/processing.py",
    "sqlite_ops/store.py", "sqlite_ops/reliability.py", "sqlite_ops/backup.py",
    "loading/contracts.py", "loading/models.py", "loading/mapper.py",
    "sqlite_poc_loader.py", "sqlite_poc_schema.py",
    "database/sqlite_storage.py", "database/sqlite_schema.py",
    "config/settings.py",
)


def runtime_inputs() -> dict[str, object]:
    """Pin transformation libraries and required parsing/validation runtimes."""
    return {
        "python": tuple(sys.version_info[:3]), "sqlite": sqlite3.sqlite_version,
        "pandas": pd.__version__, "numpy": np.__version__,
        "pandera": pandera.__version__,
        **{name: version(name) for name in (
            "pydantic", "pydantic-core", "pydantic-settings", "python-dotenv",
            "python-dateutil", "typeguard", "packaging", "six",
            "typing_extensions", "typing_inspect", "typing-inspection", "annotated-types",
        )},
    }


def transformation_version_native(run_id: UUID, mask_order: Iterable[str]) -> str:
    """Compute a source/runtime-bound native logic and run/mask identity."""
    if not isinstance(run_id, UUID):
        raise ValueError("Native checkpoint requires a UUID")
    order = validate_mask_order(mask_order)
    root = Path(__file__).resolve().parents[1]
    logic = hashlib.sha256(LOGIC_DOMAIN)
    for name in LOGIC_FILES:
        logic.update(name.encode("ascii") + b"\0")
        logic.update((root / name).read_bytes().replace(b"\r\n", b"\n"))
    logic.update(_json(runtime_inputs()))
    run_mask = hashlib.sha256(b"m4-mask-order-v2\n" + _json([str(run_id), order]))
    return f"m4-v2:{logic.hexdigest()}:{run_mask.hexdigest()}"


def validate_native_identity(identity: str, run_id: UUID, mask_order: Iterable[str]) -> None:
    """Reject historical, malformed, unknown and changed identities before replay."""
    if not isinstance(identity, str) or re.fullmatch(r"m4-v2:[0-9a-f]{64}:[0-9a-f]{64}", identity) is None:
        raise ETLRecoveryError("TRANSFORMATION_CHANGED", "Invalid native transformation identity")
    try:
        order = validate_mask_order(mask_order)
    except (TypeError, ValueError) as exc:
        raise ETLRecoveryError("MASK_ORDER_INVALID", "Invalid native mask order") from exc
    expected = transformation_version_native(run_id, order)
    if identity.split(":")[1] != expected.split(":")[1]:
        raise ETLRecoveryError("TRANSFORMATION_CHANGED", "Native transformation source or runtime differs")
    if identity != expected:
        raise ETLRecoveryError("MASK_ORDER_CHANGED", "Native run or mask-order identity differs")
