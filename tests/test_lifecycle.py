"""Vòng đời một nhân viên, 17 tháng, đủ các vai trò: xem tests/lifecycle/scenario.py. Chạy khoảng một phút."""

import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent / "lifecycle"
sys.path.insert(0, str(HERE))
from stack import missing  # noqa: E402


@pytest.mark.skipif(missing() is not None, reason=missing() or "")
def test_lifecycle():
    r = subprocess.run([sys.executable, HERE / "run.py"], capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, (r.stdout[-1500:] + r.stderr[-3000:])
