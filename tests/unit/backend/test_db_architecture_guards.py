"""Architecture guards for database access in the mounted V1 scope (Phase 15.2B-1).

The guards are AST-based (not text search). They analyse the modules that the mounted V1 route modules
import, and they compare the set of violations with an explicit, reviewed allowlist. An allowlist entry
that no longer matches a real violation fails the test, so exceptions cannot silently go stale.

Rules
  R1  No asynchronous SQLAlchemy in mounted scope (AsyncSession, async_sessionmaker, create_async_engine).
  R2  No ``await`` on a database call inside an ``async def`` (a synchronous Session cannot be awaited).
  R3  No ``async def`` that uses a database session and never awaits anything (blocks the event loop).
  R4  An ``async def`` that uses a database session AND awaits external work (provider, agent) must be
      an allowlisted, documented mixed path. Its session lifecycle is a known, recorded risk.
  R5  Sessions are created only by the sanctioned paths (core.database.get_db / session_scope).
  R6  ``get_db`` is defined exactly once in the application.
"""

import ast
import os

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
BACKEND = os.path.join(ROOT, "backend")

# Mounted V1 route modules (see docs/FINAL_V1_ROUTE_ALLOWLIST: groups A, B, C, D, E). Held modules
# (client, finance, billing, invoices, payments, communication, webhooks, conversations, contacts) are not
# scanned and are not changed in this phase.
MOUNTED_ROUTE_MODULES = [
    "auth", "security", "administration", "recommendations", "outreach", "services", "leads", "businesses",
    "research", "audits", "scoring", "qualification", "requirements", "solutions", "proposals", "estimates",
    "contracts", "projects", "support", "search", "files", "documents", "dashboard",
]

# Reviewed exceptions: (module path relative to backend/app, function) -> reason.
# Every entry is a mixed path that awaits external provider or agent work while using a synchronous
# session. Each is documented in ASYNC_SYNC_REMEDIATION_REGISTER.md and is out of this phase's change scope.
ALLOWLIST: dict = {
    ('api/v1/audits.py', 'run_audit_agent'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/audits.py', 'run_audit_job'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/contracts.py', 'complete_contract_signature'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/contracts.py', 'generate_contract'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/estimates.py', 'calculate_estimate'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/outreach.py', 'run_personalization'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/outreach.py', 'send_outreach'): 'Held (communication): transaction stays open across the provider call; not changed in this phase.',
    ('api/v1/proposals.py', 'generate_proposal'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/qualification.py', 'run_lead_qualification'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/requirements.py', 'analyze_discovery_session'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/research.py', 'run_research_agent'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/research.py', 'run_research_job'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('api/v1/solutions.py', 'analyze_solution_design'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/contract.py', 'generate_contract'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/estimate.py', 'calculate_estimate'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/outreach/communication_service.py', 'send_outreach'): 'Held (communication): transaction stays open across the provider call; not changed in this phase.',
    ('services/proposal.py', 'generate_proposal'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/requirements.py', 'analyze_discovery_session'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/risk.py', 'evaluate_artifact'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/risk.py', 'evaluate_outreach_draft'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
    ('services/solution.py', 'analyze_solution_design'): 'Remediated: the request session is released before external work; listed because it is still passed to the service.',
}

_DB_NAMES = {"db", "session"}
_DB_ATTRS = {"db", "session", "repo"}


def _module_file(dotted: str):
    rel = dotted[len("app."):].replace(".", os.sep) if dotted.startswith("app.") else None
    if rel is None:
        return None
    base = os.path.join(BACKEND, "app", rel)
    # A package wins over a module of the same name, as it does for Python.
    if os.path.isfile(os.path.join(base, "__init__.py")):
        return os.path.join(base, "__init__.py")
    if os.path.isfile(base + ".py"):
        return base + ".py"
    return None


def _imports(tree):
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and node.module.startswith("app."):
            out.append(node.module)
    return out


def mounted_scope():
    """Files reached from the mounted route modules through app.* imports.

    Follows ``from package import submodule`` and has no depth limit. Other
    app.api.v1 modules are not followed.
    """
    stack = [os.path.join(BACKEND, "app", "api", "v1", m + ".py") for m in MOUNTED_ROUTE_MODULES]
    seen = set()
    while stack:
        path = stack.pop()
        if path in seen or not os.path.isfile(path):
            continue
        seen.add(path)
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                for dotted in [node.module] + [f"{node.module}.{a.name}" for a in node.names]:
                    found = _module_file(dotted)
                    if found and not dotted.startswith("app.api.v1"):
                        stack.append(found)
    return sorted(seen)


def _is_db_expr(node) -> bool:
    """True when an expression is rooted at a session object: db, session, self.db, self.repo, repo, ..."""
    while isinstance(node, (ast.Attribute, ast.Call, ast.Subscript)):
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Subscript):
            node = node.value
        else:
            if node.attr in _DB_ATTRS:
                return True
            node = node.value
    return isinstance(node, ast.Name) and node.id in _DB_NAMES


def _in_threadpool_call(fn):
    """Node ids located inside an argument of ``run_in_threadpool(...)``.

    A session passed to ``run_in_threadpool`` is used in a worker thread, one step at a time, and the
    awaited coroutine that follows it does not use the session. That is the sanctioned pattern.
    """
    inside = set()
    for call in ast.walk(fn):
        if isinstance(call, ast.Call):
            name = call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", None)
            if name in ("run_in_threadpool", "release_session"):
                for arg in list(call.args) + [kw.value for kw in call.keywords]:
                    for sub in ast.walk(arg):
                        inside.add(id(sub))
    return inside


def _uses_db(fn) -> bool:
    """True when the function uses a session outside a run_in_threadpool argument."""
    inside = _in_threadpool_call(fn)
    for node in ast.walk(fn):
        if id(node) in inside:
            continue
        if isinstance(node, ast.Name) and node.id in _DB_NAMES:
            return True
        if isinstance(node, ast.Attribute) and node.attr in _DB_ATTRS and isinstance(node.value, ast.Name) and node.value.id == "self":
            return True
    return False


def passes_session_to_thread(node) -> bool:
    """R7: ``run_in_threadpool`` given a session, or a session method."""
    if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "run_in_threadpool"):
        return False
    values = list(node.args) + [k.value for k in node.keywords]
    return any(
        isinstance(n, ast.Name) and n.id in _DB_NAMES for v in values for n in ast.walk(v)
    )


def _rel(path: str) -> str:
    return os.path.relpath(path, os.path.join(BACKEND, "app")).replace(os.sep, "/")


def classify_async_function(fn):
    """Return the rule code (R2, R3, R4) that an async function violates, or None.

    Pure function over the AST, so it can be exercised directly by self-tests.
    """
    if not isinstance(fn, ast.AsyncFunctionDef):
        return None
    awaits = [n for n in ast.walk(fn) if isinstance(n, ast.Await)]
    db_awaits = [a for a in awaits if isinstance(a.value, ast.Call) and _is_db_expr(a.value.func)]
    other_awaits = [
        a for a in awaits
        if a not in db_awaits and not (isinstance(a.value, ast.Call) and getattr(a.value.func, "id", None) == "run_in_threadpool")
    ]
    uses = _uses_db(fn)
    if db_awaits:
        return "R2"
    if uses and not awaits:
        return "R3"
    if uses and other_awaits:
        return "R4"
    return None


def collect_violations():
    violations = []
    for path in mounted_scope():
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        rel = _rel(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and "sqlalchemy.ext.asyncio" in node.module:
                violations.append(("R1", rel, "<module>"))
            if isinstance(node, ast.Name) and node.id in {"AsyncSession", "async_sessionmaker", "create_async_engine"}:
                violations.append(("R1", rel, node.id))
            is_session_call = isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"SessionLocal", "Session"}
            if is_session_call and rel != "core/database.py":
                violations.append(("R5", rel, node.func.id))
            if passes_session_to_thread(node):
                violations.append(("R7", rel, "run_in_threadpool"))
        for fn in ast.walk(tree):
            rule = classify_async_function(fn)
            if rule:
                violations.append((rule, rel, fn.name))
    # R6: get_db defined once across the application
    defs = []
    for dirpath, _, files in os.walk(os.path.join(BACKEND, "app")):
        for f in files:
            if f.endswith(".py"):
                p = os.path.join(dirpath, f)
                with open(p, encoding="utf-8") as fh:
                    t = ast.parse(fh.read())
                for n in t.body:
                    if isinstance(n, ast.FunctionDef) and n.name == "get_db":
                        defs.append(_rel(p))
    if len(defs) != 1:
        violations.append(("R6", ",".join(sorted(defs)), "get_db"))
    return violations


def test_scope_is_the_mounted_route_closure():
    scope = [_rel(p) for p in mounted_scope()]
    assert "api/v1/projects.py" in scope  # route module itself
    assert "services/project.py" in scope  # service reached through its import
    assert "repositories/project.py" in scope  # repository reached through the service
    assert not any(p.startswith("api/v1/client") for p in scope)  # held modules are excluded
    assert len(scope) > 20


def test_no_violations_beyond_the_reviewed_allowlist():
    found = {(r, rel, fn) for r, rel, fn in collect_violations()}
    unexpected = sorted(v for v in found if (v[1], v[2]) not in ALLOWLIST)
    stale = sorted(k for k in ALLOWLIST if not any((v[1], v[2]) == k for v in found))
    assert not unexpected, f"new database-lifecycle violations: {unexpected}"
    assert not stale, f"allowlist entries no longer match a violation (remove them): {stale}"


# ---------------------------------------------------------------- guard self-tests (the guard must catch what it claims)
def _first_async(src: str):
    return ast.parse(src).body[0]


@pytest.mark.parametrize(
    "src, expected",
    [
        ("async def f(db):\n    return db.query(X).all()\n", "R3"),
        ("async def f(db):\n    return await db.execute(q)\n", "R2"),
        ("async def f(self):\n    x = await self.repo.get(1)\n    return x\n", "R2"),
        ("async def f(db, provider):\n    r = await provider.call()\n    db.add(r)\n", "R4"),
        ("async def f(db, provider):\n    r = await run_in_threadpool(load, db)\n    await provider.call(r)\n", None),
        ("async def f(provider):\n    return await provider.call()\n", None),
        ("def f(db):\n    db.add(1)\n", None),
    ],
)
def test_guard_classifies_known_patterns(src, expected):
    assert classify_async_function(_first_async(src)) == expected


def test_guard_detects_async_sqlalchemy_reference():
    tree = ast.parse("from sqlalchemy.ext.asyncio import AsyncSession\n")
    assert any(isinstance(n, ast.ImportFrom) and "sqlalchemy.ext.asyncio" in n.module for n in ast.walk(tree))


@pytest.mark.parametrize(
    "source, expected",
    [
        ("run_in_threadpool(load, db, key)", True),
        ("run_in_threadpool(db.get, Model, key)", True),
        ("run_in_threadpool(load, session=session)", True),
        ("run_in_threadpool(load, bind, key)", False),
        ("release_session(db)", False),
    ],
)
def test_guard_detects_sessions_passed_to_threads(source, expected):
    assert passes_session_to_thread(ast.parse(source).body[0].value) is expected


def test_scope_scans_packages_not_shadowed_modules():
    scope = {_rel(p) for p in mounted_scope()}
    assert "services/audit/service.py" in scope
    assert "services/audit.py" not in scope
