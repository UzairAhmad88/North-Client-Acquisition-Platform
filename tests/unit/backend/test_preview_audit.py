"""The private preview records sign-in, refused sign-in and logout, without any credential."""

import pyotp
from app.core.config import settings
from app.models.security import SecurityEvent
from preview_env import OWNER_EMAIL, start_preview
from sqlalchemy import select


def events(preview, event_type):
    with preview.session() as db:
        return list(db.scalars(select(SecurityEvent).where(SecurityEvent.event_type == event_type)))


def everything_in(event):
    return " ".join(str(getattr(event, column.key)) for column in SecurityEvent.__table__.columns)


def test_successful_sign_in_is_recorded(tmp_path, monkeypatch):
    preview = start_preview(tmp_path, monkeypatch)
    [event] = events(preview, "LOGIN_SUCCESS")
    assert (event.principal_id, event.tenant_id, event.result) == (str(preview.owner), str(preview.tenant), "ALLOW")
    assert preview.token not in everything_in(event)
    assert OWNER_EMAIL not in everything_in(event)


def test_refused_sign_in_is_recorded_without_what_was_typed(tmp_path, monkeypatch):
    preview = start_preview(tmp_path, monkeypatch)
    wrong_password = "wrong-password-typed-by-someone"
    code = pyotp.TOTP(settings.north_totp_secret).now()
    for email in (OWNER_EMAIL, "nobody@example.com"):
        refused = preview.client.post(
            "/api/v1/auth/login", json={"email": email, "password": wrong_password, "otp": code})
        assert refused.status_code == 401

    recorded = events(preview, "LOGIN_FAILURE")
    assert sorted(e.principal_id for e in recorded) == sorted([str(preview.owner), "anonymous"])
    for event in recorded:
        assert (event.tenant_id, event.result) == (str(preview.tenant), "DENY")
        for typed in (wrong_password, code, email, OWNER_EMAIL):
            assert typed not in everything_in(event)


def test_logout_is_recorded_once(tmp_path, monkeypatch):
    preview = start_preview(tmp_path, monkeypatch)
    assert preview.client.post("/api/v1/auth/logout").status_code == 200
    assert preview.client.post("/api/v1/auth/logout").status_code == 200  # already revoked

    [event] = events(preview, "LOGOUT")
    assert (event.principal_id, event.tenant_id) == (str(preview.owner), str(preview.tenant))
    assert preview.token not in everything_in(event)
