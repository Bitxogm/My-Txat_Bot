"""Login, logout, the current user (httpOnly session cookie, docs/security.md), the first-run
setup and the password change (ADR-026)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, Field

from app.api.dependencies import get_app_settings, get_auth_service, require_session
from app.core.auth import SESSION_COOKIE, SESSION_COOKIE_PATH, AuthService, AuthStatus, Session
from app.core.config import Settings
from app.domain.auth import USERNAME_MAX_LENGTH, normalize_username

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    # Bounded so huge payloads can't be used to burn CPU in the hash check.
    password: str = Field(min_length=1, max_length=1024)


class MeResponse(BaseModel):
    username: str


class StatusResponse(BaseModel):
    needs_setup: bool


class SetupRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    # max_length caps the payload before the character checks; the rule itself is in the domain.
    username: Annotated[
        str, Field(min_length=1, max_length=USERNAME_MAX_LENGTH), AfterValidator(normalize_username)
    ]
    # Not stripped, like the login: spaces are part of the password.
    password: str = Field(min_length=12, max_length=1024)


class ChangePasswordRequest(BaseModel):
    # Not stripped, like the login and the setup: spaces are part of the password.
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=12, max_length=1024)


def _set_session_cookie(
    response: Response, token: str, auth: AuthService, settings: Settings
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=auth.session_max_age,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


@router.post("/login", status_code=204)
async def login(
    body: LoginRequest,
    response: Response,
    auth: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Check the credentials and set the httpOnly session cookie."""
    token = await auth.login(body.username, body.password)
    _set_session_cookie(response, token, auth, settings)


@router.get("/status")
async def status(auth: Annotated[AuthService, Depends(get_auth_service)]) -> StatusResponse:
    """Public: whether the first-run setup is needed. Never says anything about the user."""
    return StatusResponse(needs_setup=await auth.status() is AuthStatus.NEEDS_SETUP)


@router.post("/setup", status_code=204)
async def setup(
    body: SetupRequest,
    response: Response,
    auth: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Public: create the first user with the one-time code and log in (sets the cookie)."""
    token = await auth.setup(body.code, body.username, body.password)
    _set_session_cookie(response, token, auth, settings)


@router.post("/password", status_code=204)
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    _session: Annotated[Session, Depends(require_session)],
    auth: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Change the password and renew this session's cookie; every other session is closed."""
    token = await auth.change_password(body.current_password, body.new_password)
    _set_session_cookie(response, token, auth, settings)


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    _session: Annotated[Session, Depends(require_session)],
    auth: Annotated[AuthService, Depends(get_auth_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> None:
    """Clear the session cookie and end every open session."""
    auth.logout()
    # Empties the browser's HTTP cache for this origin (only over HTTPS; not "storage", which
    # would also drop the PWA's service worker and the theme preference).
    response.headers["Clear-Site-Data"] = '"cache"'
    response.delete_cookie(
        SESSION_COOKIE,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


@router.get("/me")
async def me(session: Annotated[Session, Depends(require_session)]) -> MeResponse:
    """The logged-in user (the frontend's session check)."""
    return MeResponse(username=session.username)
