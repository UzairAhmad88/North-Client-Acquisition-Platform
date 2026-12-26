"""Regression tests for deterministic, test-safe environment loading."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.core import config as cfg_mod
from app.core.config import Settings

REPO = Path(__file__).resolve().parents[3]


def test_default_env_file_is_anchored_to_backend_not_cwd():
    assert cfg_mod._DEFAULT_ENV_FILE == REPO / "backend" / ".env"
    assert cfg_mod._DEFAULT_ENV_FILE.is_absolute()


def test_unit_tests_run_with_controlled_non_production_settings():
    s = cfg_mod.settings
    assert s.app_env.lower() != "production"
    assert Path(cfg_mod.ENV_FILE).exists() is False, "tests must not read any dotfile"
    assert s.database_url.startswith("sqlite") or "localhost" in s.database_url or "127.0.0.1" in s.database_url
    assert s.real_send is False
    assert len(s.secret_key) >= 32


def test_explicit_env_file_override_is_honoured(tmp_path):
    env = tmp_path / "x.env"
    env.write_text("APP_NAME=from-explicit-file\n", encoding="utf-8")
    assert Settings(_env_file=str(env)).app_name == "from-explicit-file"


def test_production_validation_still_rejects_weak_config_from_a_dotfile(tmp_path, monkeypatch):
    for k in ("APP_ENV", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)  # real env vars outrank the dotfile
    env = tmp_path / "prod.env"
    env.write_text("APP_ENV=production\nSECRET_KEY=short\nDATABASE_URL=sqlite:///x.db\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        Settings(_env_file=str(env)).validate_production_safety()


def test_env_file_override_variable_applies_regardless_of_cwd(tmp_path):
    env = tmp_path / "e.env"
    env.write_text("APP_NAME=cwd-independent\n", encoding="utf-8")
    code = "from app.core.config import ENV_FILE; print(ENV_FILE)"
    proc_env = {**os.environ, "UZAII_ENV_FILE": str(env),
                "PYTHONPATH": os.pathsep.join([str(REPO / "backend"), str(REPO)])}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), env=proc_env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-300:]
    assert out.stdout.strip() == str(env)
