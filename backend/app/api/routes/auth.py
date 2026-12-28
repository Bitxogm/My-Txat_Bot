"""Accounts (ADR-032, docs/security.md): sign up, sign in, recovery code, password and sessions.

The session goes in an httpOnly cookie. What the user must fix in a form is never a 401: the
client takes those as a session that has ended.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, Path, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.api.dependencies import CurrentSession, get_app_settings, get_auth_service
from app.core.auth import SESSION_COOKIE, SESSION_COOKIE_PATH, AuthService, SignedIn
from app.core.config import Settings
from app.domain.user import (
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    device_label,
    normalize_username,
)

router = APIRouter(prefix="/auth", tags=["auth"])

Auth = Annotated[AuthService, Depends(get_auth_service)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]

# Bounded so huge payloads can't be used to burn CPU in the hash. Never stripped: spaces are part
# of the password.
Password = Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX_LENGTH)]
NewPassword = Annotated[str, Field(min_length=PASSWORD_MIN_LENGTH, max_length=PASSWORD_MAX_LENGTH)]
# The one of a sign-in isn't checked further, so the answer doesn't tell which names can exist.
Username = Annotated[str, Field(min_length=1, max_length=100)]


def _device(user_agent: Annotated[str, Header()] = "") -> str:
    return device_label(user_agent)


Device = Annotated[str, Depends(_device)]


# The session the browser already had, if any: opening another one closes it.
OldToken = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignUpRequest(_Body):
    # max_length caps the payload before the character checks; the rule itself is in the domain.
    username: Annotated[str, Field(max_length=100), AfterValidator(normalize_username)]
    password: NewPassword
    remember: bool = False


class SignInRequest(_Body):
    username: Username
    password: Password
    remember: bool = False


class RecoverRequest(_Body):
    username: Username
    recovery_code: str = Field(min_length=1, max_length=100)
    new_password: NewPassword


class ChangePasswordRequest(_Body):
    current_password: Password
    new_password: NewPassword


class NewRecoveryCodeRequest(_Body):
    current_password: Password


class StatusResponse(BaseModel):
    has_accounts: bool


class MeResponse(BaseModel):
    id: str
    username: str


class RecoveryCodeResponse(BaseModel):
    """The account and its recovery code: the only time it is shown."""

    username: str
    recovery_code: str


class SessionOut(BaseModel):
    id: str
    device: str
    created_at: datetime
    last_used_at: datetime
    current: bool


class SessionList(BaseModel):
    sessions: list[SessionOut]


def _set_cookie(response: Response, signed_in: SignedIn, settings: Settings) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        signed_in.token,
        max_age=signed_in.max_age,
        path=SESSION_COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
    )


@router.get("/status")
async def status(auth: Auth) -> StatusResponse:
    """Public: whether there is any account, to open the sign-up form when there is none."""
    return StatusResponse(has_accounts=await auth.has_accounts())


@router.post("/sign-up", status_code=201)
async def sign_up(
    body: SignUpRequest,
    response: Response,
    auth: Auth,
    settings: AppSettings,
    device: Device,
    old: OldToken = None,
) -> RecoveryCodeResponse:
    """Public: create an account and sign in. 409 USERNAME_TAKEN, 429 TOO_MANY_SIGN_UPS."""
    signed_in = await auth.sign_up(
        body.username, body.password, device=device, remember=body.remember
    )
    _set_cookie(response, signed_in, settings)
    await auth.replace(old)
    return RecoveryCodeResponse(username=body.username, recovery_code=signed_in.recovery_code or "")


@router.post("/sign-in", status_code=204)
async def sign_in(
    body: SignInRequest,
    response: Response,
    auth: Auth,
    settings: AppSettings,
    device: Device,
    old: OldToken = None,
) -> None:
    """Public: check the password and open a session."""
    signed_in = await auth.sign_in(
        body.username, body.password, device=device, remember=body.remember
    )
    _set_cookie(response, signed_in, settings)
    await auth.replace(old)


@router.post("/recover")
async def recover(
    body: RecoverRequest,
    response: Response,
    auth: Auth,
    settings: AppSettings,
    device: Device,
    old: OldToken = None,
) -> RecoveryCodeResponse:
    """Public: set a new password with the recovery code and sign in. The code works once: the
    answer has the next one. 403 INVALID_RECOVERY_CODE."""
    signed_in = await auth.recover(
        body.username, body.recovery_code, body.new_password, device=device
    )
    _set_cookie(response, signed_in, settings)
    await auth.replace(old)
    session = await auth.authenticate(signed_in.token)
    return RecoveryCodeResponse(
        username=session.username, recovery_code=signed_in.recovery_code or ""
    )


@router.get("/me")
async def me(session: CurrentSession) -> MeResponse:
    """The signed-in user (the frontend's session check)."""
    return MeResponse(id=session.user_id, username=session.username)


@router.post("/sign-out", status_code=204)
async def sign_out(
    response: Response, session: CurrentSession, auth: Auth, settings: AppSettings
) -> None:
    """Close this session and clear its cookie. The other ones stay open."""
    await auth.sign_out(session)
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


@router.post("/password", status_code=204)
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    session: CurrentSession,
    auth: Auth,
    settings: AppSettings,
    device: Device,
) -> None:
    """Change the password and renew this session; every other one is closed."""
    signed_in = await auth.change_password(
        session, body.current_password, body.new_password, device=device
    )
    _set_cookie(response, signed_in, settings)


@router.post("/recovery-code")
async def replace_recovery_code(
    body: NewRecoveryCodeRequest, session: CurrentSession, auth: Auth
) -> RecoveryCodeResponse:
    """A new recovery code, confirming the password. The previous one stops working."""
    code = await auth.replace_recovery_code(session, body.current_password)
    return RecoveryCodeResponse(username=session.username, recovery_code=code)


@router.get("/sessions")
async def list_sessions(session: CurrentSession, auth: Auth) -> SessionList:
    """The open sessions of the user, most recently used first."""
    return SessionList(
        sessions=[
            SessionOut(
                id=s.id,
                device=s.device,
                created_at=s.created_at,
                last_used_at=s.last_used_at,
                current=s.id == session.id,
            )
            for s in await auth.list_sessions(session)
        ]
    )


@router.delete("/sessions", status_code=204)
async def close_other_sessions(session: CurrentSession, auth: Auth) -> None:
    """Close every session of the user but this one."""
    await auth.close_other_sessions(session)


@router.delete("/sessions/{session_id}", status_code=204)
async def close_session(
    session_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")], session: CurrentSession, auth: Auth
) -> None:
    """Close one session of the user."""
    await auth.close_session(session, session_id)
