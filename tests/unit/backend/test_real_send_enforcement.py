"""Phase 13.7 — REAL_SEND enforcement boundary tests.

These tests are intentionally isolated from the application's database and
FastAPI app: they import only integrations.email.* (no app.* modules), so
collecting and running this file makes no database connection and no real
network call of any kind. A fake "real" provider is defined locally purely
to prove it is never invoked unless explicitly supported and REAL_SEND=true.
"""

import os
from typing import Tuple

import pytest

from integrations.email.base import BaseEmailProvider
from integrations.email.models import EmailMessagePayload
from integrations.email.providers.mock import MockEmailProvider
from integrations.email.service import EmailProviderService


class FakeRealProvider(BaseEmailProvider):
    """Stand-in for a real (non-mock) provider. Never registered as supported.

    Raises if send() is ever actually invoked, so any test that accidentally
    lets a real send through fails loudly instead of silently "working".
    """

    def __init__(self):
        self.send_called = False

    async def send(self, payload: EmailMessagePayload):
        self.send_called = True
        raise AssertionError("FakeRealProvider.send() must never be invoked in tests.")

    def validate(self, payload: EmailMessagePayload) -> Tuple[bool, str]:
        return True, ""

    def health_check(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Ensure no ambient REAL_SEND/MOCK_EMAIL_PROVIDER_MODE leaks between tests."""
    monkeypatch.delenv("REAL_SEND", raising=False)
    monkeypatch.delenv("MOCK_EMAIL_PROVIDER_MODE", raising=False)
    yield


def test_missing_real_send_defaults_to_false():
    """Requirement 1: missing REAL_SEND defaults to false (mock provider, real_send flag False)."""
    service = EmailProviderService()
    assert service.real_send is False
    assert isinstance(service.provider, MockEmailProvider)


@pytest.mark.parametrize("value", ["false", "False", "FALSE", "", "no", "0", "garbage"])
def test_real_send_false_or_invalid_always_selects_mock(monkeypatch, value):
    """Requirement 2 (+ fail-closed on invalid values): anything other than exactly
    'true' selects the mock provider and leaves real_send False."""
    monkeypatch.setenv("REAL_SEND", value)
    service = EmailProviderService()
    assert service.real_send is False
    assert isinstance(service.provider, MockEmailProvider)


def test_injecting_real_provider_cannot_bypass_false_setting(monkeypatch):
    """Requirement 3: explicit provider injection must not bypass REAL_SEND=false."""
    monkeypatch.setenv("REAL_SEND", "false")
    fake = FakeRealProvider()
    service = EmailProviderService(provider=fake)
    assert service.real_send is False
    assert isinstance(service.provider, MockEmailProvider)
    assert service.provider is not fake
    assert fake.send_called is False


def test_real_send_true_without_supported_provider_does_not_enable_sending(monkeypatch):
    """Requirement 4: REAL_SEND=true alone, or with an unapproved injected provider,
    must not result in a real/unapproved provider being selected."""
    monkeypatch.setenv("REAL_SEND", "true")

    # No provider injected at all -> still mock.
    service_no_provider = EmailProviderService()
    assert service_no_provider.real_send is True
    assert isinstance(service_no_provider.provider, MockEmailProvider)

    # An injected provider that is not in SUPPORTED_REAL_EMAIL_PROVIDERS -> still mock.
    fake = FakeRealProvider()
    service_with_fake = EmailProviderService(provider=fake)
    assert isinstance(service_with_fake.provider, MockEmailProvider)
    assert service_with_fake.provider is not fake
    assert fake.send_called is False


def test_supported_real_provider_registry_is_currently_empty():
    """No real provider has been implemented/approved yet, so REAL_SEND=true can
    never select anything other than mock in the current codebase."""
    from integrations.email.service import SUPPORTED_REAL_EMAIL_PROVIDERS

    assert SUPPORTED_REAL_EMAIL_PROVIDERS == ()


@pytest.mark.asyncio
async def test_no_real_network_calls_occur_when_real_send_true_with_injected_provider(monkeypatch):
    """Requirement 8 (for this module): even with REAL_SEND=true and a real-looking
    provider injected, sending an email never reaches FakeRealProvider.send()."""
    monkeypatch.setenv("REAL_SEND", "true")
    fake = FakeRealProvider()
    service = EmailProviderService(provider=fake)

    payload = EmailMessagePayload(recipient_email="test@example.com", subject="Test", body="Hello")
    response = await service.send_email(payload)

    assert fake.send_called is False
    assert response.provider_name == "mock"
    assert response.status == "ACCEPTED"


@pytest.mark.asyncio
async def test_real_send_false_mock_mode_configurable_without_network(monkeypatch):
    """Sanity check: MOCK_EMAIL_PROVIDER_MODE still works end to end under the new
    selection logic, entirely without network access."""
    monkeypatch.setenv("REAL_SEND", "false")
    monkeypatch.setenv("MOCK_EMAIL_PROVIDER_MODE", "bounce")
    service = EmailProviderService()
    payload = EmailMessagePayload(recipient_email="test@example.com", subject="Test", body="Hello")
    response = await service.send_email(payload)
    assert response.status == "BOUNCED"
    assert response.provider_name == "mock"
