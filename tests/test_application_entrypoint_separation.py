"""Fresh interpreters prove SQLite entry points never load legacy dependencies."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("target", [
    "ingestion.folder_watcher", "dashboard.queries", "dashboard.ai_adapter",
    "dashboard.components", "exercise",
])
def test_entrypoints_with_postgresql_imports_blocked(target):
    if not os.environ.get("P0_D2_3_PRIVATE_ROOT"):
        pytest.skip("P0_D2_3_PRIVATE_ROOT not set; the probe needs that private test root")
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-I", "-B",
        str(root/"tests/p0_d2_4_entrypoint_probe.py"), target],
        cwd=root, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verified" in result.stdout
