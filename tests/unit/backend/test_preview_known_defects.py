"""The private preview must refuse handlers that are known to crash, instead of returning 500.

The defects themselves belong to Stage 2 (tenancy, T1) and Stage 3 (service signatures) and are not fixed here.
No users or tenants are created: authentication is replaced in memory.
"""
import ast
import asyncio
import importlib
import inspect
import json

import pytest
from app.api import deps
from app import main
from app.api.v1.preview import PREVIEW_MODULES
from app.core.config import settings
from app.security.preview_unavailable import BROKEN_HANDLERS
from fastapi.testclient import TestClient
from sqlalchemy.exc import ProgrammingError
from starlette.requests import Request


def _known_broken():
    """(module, handler) pairs that read a tenant off User, or call a service that cannot accept the call."""
    found = set()
    for name in PREVIEW_MODULES:
        module = importlib.import_module(f"app.api.v1.{name}")
        tree = ast.parse(inspect.getsource(module))
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            local = {
                n.targets[0].id: n.value.func.id
                for n in ast.walk(fn)
                if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Name) and isinstance(n.targets[0], ast.Name)
            }
            for n in ast.walk(fn):
                if (isinstance(n, ast.Attribute) and n.attr == "tenant_id"
                        and isinstance(n.value, ast.Name) and n.value.id == "current_user"):
                    found.add((name, fn.name))
                if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)):
                    continue
                owner = getattr(module, local.get(n.func.value.id, n.func.value.id), None)
                if not inspect.isclass(owner) or not owner.__module__.startswith("app."):
                    continue
                method = getattr(owner, n.func.attr, None)
                if method is None:
                    found.add((name, fn.name))
                    continue
                params = inspect.signature(method).parameters
                if any(p.kind == p.VAR_KEYWORD for p in params.values()):
                    continue
                if any(k.arg and k.arg not in params for k in n.keywords):
                    found.add((name, fn.name))
    return found


def test_blocked_list_matches_the_code():
    listed = {(module, handler) for module, handlers in BROKEN_HANDLERS.items() for handler in handlers}
    assert listed == _known_broken()


REAL_AUTH_GATE = True  # keep the default-deny gate on for the wiring test below


class _Route:
    def __init__(self, endpoint):
        self.endpoint = endpoint


def _handler(module, name):
    return getattr(importlib.import_module(f"app.api.v1.{module}"), name)


@pytest.mark.parametrize("preview,module,name,blocked", [
    (True, "support", "list_warranties", True),
    (True, "documents", "list_documents", True),
    (True, "support", "list_incidents", False),
    (False, "support", "list_warranties", False),
])
def test_guard_only_refuses_broken_handlers_in_preview(monkeypatch, preview, module, name, blocked):
    monkeypatch.setattr(settings, "north_preview", preview)
    route = _Route(_handler(module, name))
    if blocked:
        with pytest.raises(deps.AppError) as error:
            deps.refuse_broken_preview_handler(route)
        assert (error.value.status_code, error.value.code) == (503, "FEATURE_UNAVAILABLE")
    else:
        deps.refuse_broken_preview_handler(route)


class _DbError(Exception):
    def __init__(self, sqlstate):
        self.sqlstate = sqlstate


@pytest.mark.parametrize("preview,sqlstate,status,code", [
    (True, "42501", 503, "FEATURE_UNAVAILABLE"),   # the restricted preview role may not read this table
    (True, "42P01", 500, "INTERNAL_ERROR"),  # a missing table is a real fault
    (False, "42501", 500, "INTERNAL_ERROR"),
])
def test_permission_denied_is_reported_as_unavailable_only_in_preview(monkeypatch, preview, sqlstate, status, code):
    monkeypatch.setattr(settings, "north_preview", preview)
    request = Request({"type": "http", "method": "GET", "path": "/x", "headers": []})
    error = ProgrammingError("SELECT 1", {}, _DbError(sqlstate))
    response = asyncio.run(main.database_programming_error(request, error))
    assert response.status_code == status
    assert json.loads(response.body)["error"]["code"] == code


@pytest.mark.parametrize("path,refused", [
    ("/api/v1/support/warranties", True),
    ("/api/v1/documents", True),
    ("/api/v1/search/pins", True),
    ("/api/v1/support/incidents", False),
])
def test_real_auth_gate_refuses_broken_routes(monkeypatch, path, refused):
    """Runs the real default-deny gate and routing; only the user lookup is replaced (no rows written)."""
    monkeypatch.setattr(settings, "north_preview", True)
    monkeypatch.setattr(deps, "_user_from_bearer_token", lambda db, token: object())
    monkeypatch.setattr(deps, "enforce_claimed_tenants", lambda *args: None)
    response = TestClient(main.app, raise_server_exceptions=False).get(path, headers={"Authorization": "Bearer x"})
    assert (response.status_code == 503) is refused, response.text
    if refused:
        assert response.json()["error"]["code"] == "FEATURE_UNAVAILABLE"
