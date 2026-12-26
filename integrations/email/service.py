"""Email Provider Router Service enforcing REAL_SEND=false mock provider defaults."""

import logging
import os
from typing import Optional, Tuple, Type

from integrations.email.base import BaseEmailProvider
from integrations.email.models import EmailMessagePayload, EmailSendResponse
from integrations.email.providers.mock import MockEmailProvider

logger = logging.getLogger("integrations.email.service")

# Real (non-mock) provider classes explicitly approved for live sending.
# Intentionally empty: no real email provider has been implemented or security
# reviewed yet. REAL_SEND=true has no effect until a provider class is added
# here, which is a deliberate, reviewable code change -- never something an
# environment variable alone can turn on.
SUPPORTED_REAL_EMAIL_PROVIDERS: Tuple[Type[BaseEmailProvider], ...] = ()


def _env_flag_true(name: str, default: bool = False) -> bool:
    """Parse a boolean environment flag, failing closed on any missing/invalid value."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() == "true"


class EmailProviderService:
    """Service routing email delivery to MockEmailProvider or an explicitly supported
    real provider.

    REAL_SEND is enforced here as the hard safety boundary:
    - Missing or unparseable REAL_SEND -> mock (fail closed).
    - REAL_SEND=false -> always mock, regardless of what provider is injected.
    - REAL_SEND=true -> only a provider instance whose class is explicitly listed in
      SUPPORTED_REAL_EMAIL_PROVIDERS is used; any other injected provider (including
      one not yet reviewed/approved) falls back to mock.
    """

    def __init__(self, provider: Optional[BaseEmailProvider] = None):
        self.real_send = _env_flag_true("REAL_SEND", default=False)
        self.provider = self._select_provider(provider)

    def _select_provider(self, provider: Optional[BaseEmailProvider]) -> BaseEmailProvider:
        mock_mode = os.getenv("MOCK_EMAIL_PROVIDER_MODE", "success")

        if provider is None:
            return MockEmailProvider(mode=mock_mode)

        if not self.real_send:
            logger.warning(
                "EmailProviderService: REAL_SEND is false; ignoring injected provider "
                "%s and using MockEmailProvider.",
                type(provider).__name__,
            )
            return MockEmailProvider(mode=mock_mode)

        if not isinstance(provider, SUPPORTED_REAL_EMAIL_PROVIDERS):
            logger.warning(
                "EmailProviderService: REAL_SEND is true but %s is not an explicitly "
                "supported real provider; falling back to MockEmailProvider.",
                type(provider).__name__,
            )
            return MockEmailProvider(mode=mock_mode)

        return provider

    async def send_email(self, payload: EmailMessagePayload) -> EmailSendResponse:
        return await self.provider.send(payload)
