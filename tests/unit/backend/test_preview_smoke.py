"""Run the offline preview smoke check in CI: sign-in, replay, tenant, logout and expiry."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_preview_end_to_end_in_a_fresh_process():
    # A fresh process: the preview profile is fixed when the application is imported.
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_north_preview.py")],
                            cwd=ROOT, capture_output=True, text=True, timeout=170)
    assert result.returncode == 0, result.stdout[-2000:]
