from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.core.config import settings
from app.core.exceptions import AppError, RegistrationDisabledError
from app.core.rate_limit import auth_rate_limiter
from app.core.security import normalize_email
from app.models.user import User
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    RegisterRequest,
    UserResponse,
)
from app.schemas.common import DataResponse
from app.services.auth import AuthService

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/register", response_model=AuthResponse, status_code=201)
def register(request: Request, data: RegisterRequest, db: Session = Depends(get_db)):
    # Public registration is OFF by default in production (settings.registration_allowed).
    # Self-registered users always get the lowest default role; roles are never taken from input.
    if not settings.registration_allowed:
        raise RegistrationDisabledError()
    auth_rate_limiter.check_register(request)
    auth_data = AuthService.register_user(db, data)
    return {"data": auth_data}


@router.post("/login", response_model=AuthResponse)
def login(request: Request, data: LoginRequest, db: Session = Depends(get_db)):
    # Throttling happens before credentials are checked, so the outcome does not depend on
    # whether the email exists. Counters expire by themselves (no permanent lockout).
    _, acct_key = auth_rate_limiter.check_login(request, normalize_email(data.email))
    try:
        auth_data = AuthService.authenticate_user(db, data.email, data.password, data.otp)
    except AppError:
        auth_rate_limiter.record_login_failure(acct_key)
        raise
    auth_rate_limiter.record_login_success(acct_key)
    return {"data": auth_data}


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if settings.north_preview and scheme.lower() == "bearer" and token.strip():
        from app.security.preview import revoke_session
        revoke_session(db, token.strip())
    return {"data": {"message": "Successfully logged out"}}


@router.get("/me", response_model=DataResponse[UserResponse])
def get_me(current_user: User = Depends(get_current_user)):
    return {"data": UserResponse.model_validate(current_user)}


@router.get("/protected", response_model=DataResponse[dict])
def protected_route(current_user: User = Depends(get_current_user)):
    return {
        "data": {
            "message": f"Hello, {current_user.full_name}! You have accessed a protected resource.",
            "user_id": str(current_user.id),
            "role": current_user.role,
        }
    }
