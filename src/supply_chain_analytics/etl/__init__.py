"""M4 ETL and data-quality public API."""

from supply_chain_analytics.etl.models import (
    Action,
    BatchStatus,
    DQEvent,
    ETLBatchError,
    ETLResult,
    ETLTechnicalError,
    QuarantineRecord,
    ReasonCode,
    Reconciliation,
    Severity,
)

__all__ = [
    "Action",
    "BatchStatus",
    "DQEvent",
    "ETLBatchError",
    "ETLPipeline",
    "ETLResult",
    "ETLTechnicalError",
    "QuarantineRecord",
    "ReasonCode",
    "Reconciliation",
    "Severity",
]

_LAZY_EXPORTS = {
    'ETLPipeline': 'supply_chain_analytics.etl.pipeline',
}


def __getattr__(name: str):
    """Resolve public implementations only when explicitly requested."""
    if name not in _LAZY_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(_LAZY_EXPORTS[name]), name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
