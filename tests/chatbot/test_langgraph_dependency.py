"""AGENT-FIX-P0: langgraph must be a declared, hash-locked dependency."""
from __future__ import annotations

from importlib import metadata
from pathlib import Path
import re
import tomllib

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def test_pyproject_declares_pinned_langgraph() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "langgraph==1.2.22" in data["project"]["dependencies"]


def _lock_entries() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in (ROOT / "linux-py312-runtime.lock").read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9._-]+)==(\S+)\s+--hash=sha256:([0-9a-f]{64})", line)
        if match:
            entries[_norm(match.group(1))] = match.group(2)
    return entries


def _closure(root: str) -> dict[str, str]:
    seen: dict[str, str] = {}
    todo = [root]
    while todo:
        name = _norm(todo.pop())
        if name in seen:
            continue
        dist = metadata.distribution(name)
        seen[name] = dist.version
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            todo.append(req.name)
    return seen


def test_langgraph_closure_is_hash_locked_with_matching_versions() -> None:
    lock = _lock_entries()
    closure = _closure("langgraph")
    assert closure["langgraph"] == "1.2.22"
    problems = {n: v for n, v in closure.items() if lock.get(n) != v}
    assert problems == {}
