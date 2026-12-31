"""Bounded route set for the single-tenant preview. Avoid loading the enterprise catalog."""

from importlib import import_module

from fastapi import APIRouter

router = APIRouter()

# V1 route list from tests/postgres/v1_scope.py, plus contacts and the four API clients.
PREVIEW_MODULES = (
    "administration audits auth businesses contracts dashboard documents estimates files "
    "leads outreach projects proposals qualification recommendations requirements research "
    "scoring search security services solutions support contacts ai_model_factory "
    "autonomous_engineering_os customer_experience revenue_growth"
).split()

for name in PREVIEW_MODULES:
    module = import_module(f"app.api.v1.{name}")
    router.include_router(module.router, prefix="/support" if name == "support" else "")
