"""Regenerate docs/security/api_access_matrix.csv from the live FastAPI route table.

Read-only: imports the application against a throw-away SQLite file, never touches a configured database.

    python scripts/generate_api_access_matrix.py

Columns: method, path, module, access, requirement, sensitivity.
  access        anonymous (allowlisted) | authenticated | role | permission
  requirement   the role / permission name for role/permission routes, otherwise empty
  sensitivity   PROPOSED class used for owner review (it does not enforce anything):
                role-management | user-management | api-key | admin | financial | outreach-send | member
"""
import csv
import inspect
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["DATABASE_URL"] = "sqlite:///" + (Path(tempfile.mkdtemp()) / "matrix.db").as_posix()
os.environ.setdefault("APP_ENV", "testing")
os.environ.setdefault("SECRET_KEY", "matrix-generator-only-secret-key-0000000000")
os.environ["RATE_LIMIT_ENABLED"] = "false"
for p in (ROOT / "backend", ROOT):
    sys.path.insert(0, str(p))

from fastapi.routing import APIRoute  # noqa: E402

from app.api.deps import PUBLIC_API_ROUTES  # noqa: E402
from app.main import app  # noqa: E402

# Proposed sensitivity by module. This is a review aid, not enforcement.
ADMIN_MODULES = {"administration", "disaster_recovery", "reliability", "operations", "orchestration", "governance",
                 "grc", "security_ops", "webhooks", "it_operations", "trust_os", "autonomous_cybersecurity_zero_trust",
                 "cyber_defense", "cyber_physical", "autonomous_devsecops_software_factory",
                 "autonomous_infrastructure_cloud_os", "global_infrastructure", "data", "enterprise_data_os",
                 "data_platform", "autonomous_data_knowledge_os"}
FINANCIAL_MODULES = {"payments", "billing", "invoices", "finance", "finance_os", "contracts", "estimates",
                     "proposals", "revenue_growth", "global_ai_economic_network"}
OUTREACH_MODULES = {"outreach", "communication", "conversations"}


def _requirement(call):
    if not inspect.isfunction(call) or not call.__closure__:
        return None
    nonlocal_vars = inspect.getclosurevars(call).nonlocals
    for key in ("permission", "role"):
        if key in nonlocal_vars:
            return key, nonlocal_vars[key]
    return None


def _walk_deps(dep, out):
    for d in dep.dependencies:
        out.append(d.call)
        _walk_deps(d, out)


def _sensitivity(module: str, path: str) -> str:
    if module == "security":
        if "/roles" in path or "/permissions" in path:
            return "role-management"
        if "/api-keys" in path:
            return "api-key"
        if "/users" in path:
            return "user-management"
        return "admin"
    if module in ADMIN_MODULES:
        return "admin"
    if module in FINANCIAL_MODULES:
        return "financial"
    if module in OUTREACH_MODULES:
        return "outreach-send"
    return "member"


def _routes(routes, prefix=""):
    for r in routes:
        if type(r).__name__ == "_IncludedRouter":
            yield from _routes(r.original_router.routes, prefix + (getattr(r.include_context, "prefix", "") or ""))
        elif isinstance(r, APIRoute):
            yield prefix + r.path, sorted(r.methods - {"HEAD", "OPTIONS"}), r
        elif hasattr(r, "path"):
            yield prefix + r.path, sorted(getattr(r, "methods", None) or ["WEBSOCKET"]), r


def build_rows():
    rows = []
    for path, methods, route in _routes(app.routes):
        module = getattr(route, "endpoint", None).__module__.split(".")[-1] if getattr(route, "endpoint", None) else ""
        is_api = path.startswith("/api/v1/")
        calls = []
        if isinstance(route, APIRoute):
            _walk_deps(route.dependant, calls)
        for method in methods:
            if method == "HEAD":
                continue
            req = next((x for x in (_requirement(c) for c in calls) if x), None)
            if not is_api and not req:
                access, requirement = "anonymous (infrastructure route)", ""
            elif is_api and (method, path) in PUBLIC_API_ROUTES:
                access, requirement = "anonymous (allowlisted)", ""
            elif req:
                access, requirement = ("permission" if req[0] == "permission" else "role"), req[1]
            else:
                access, requirement = "authenticated", ""
            rows.append([method, path, module, access, requirement, _sensitivity(module, path) if is_api else "infra"])
    return sorted(rows, key=lambda r: (r[1], r[0]))


def main() -> None:
    rows = build_rows()
    out = ROOT / "docs" / "security" / "api_access_matrix.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["method", "path", "module", "access", "requirement", "sensitivity"])
        w.writerows(rows)
    print(f"{len(rows)} rows written to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
