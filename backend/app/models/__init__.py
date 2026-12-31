"""Register only the V1 foreign-key graph on the memory-constrained preview."""

from app.core.config import settings as _settings
from app.models.base import Base as Base, BaseModel as BaseModel

if _settings.north_preview:
    # V1 route imports add their own tables. These also supply indirectly referenced FKs.
    from app.models import (  # noqa: F401
        agent, audit, business, client, communication_policy, contact, contract, conversation,
        dnc, document, estimate, lead, message, outreach, outreach_event, project, proposal,
        qualification, recommendation, requirements, research, response, risk, score, search,
        security, service, solution, support, system_log, user,
    )
else:
    # Preserve normal registration order and the package's legacy public imports.
    from app.models import _catalog

    __all__ = _catalog.__all__

    def __getattr__(name: str):
        return getattr(_catalog, name)
