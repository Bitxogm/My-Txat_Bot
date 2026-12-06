"""Single-user login: argon2id password check, signed session cookie, global login rate limit.

The user and the hash live in the database and are read on every login and authenticated request
(ADR-026), so a change made from outside the process (the CLI) applies without a restart.
"""

import asyncio
import hashlib
import hmac
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.core.config import MIN_SESSION_SECRET_LENGTH, Settings
from app.core.errors import (
    AuthNotConfiguredError,
    InvalidCredentialsError,
    TooManyLoginAttemptsError,
    UnauthorizedError,
)
from app.domain.auth import CorruptCredentialsError, StoredCredentials, is_valid_password_hash
from app.ports.auth import AuthRepository

logger = logging.getLogger(__name__)

SESSION_COOKIE = "txat_session"
SESSION_COOKIE_PATH = "/api"
_SESSION_SALT = "txat-session"


class LoginRateLimiter:
    """Global sliding window of failed logins.

    Global (not per IP) on purpose: there is a single user and the backend port can be reached
    directly, so a client-supplied X-Forwarded-For could not be trusted to tell clients apart.
    """

    def __init__(
        self, max_failures: int, window_seconds: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._clock = clock
        self._failures: deque[float] = deque()

    def _prune(self, now: float) -> None:
        while self._failures and now - self._failures[0] >= self._window:
            self._failures.popleft()

    def acquire(self) -> None:
        """Reserve one attempt or raise TooManyLoginAttemptsError.

        The attempt counts as a failure up front (no await between the check and the append), so
        concurrent requests cannot all pass before any of them is recorded. reset() on success.
        """
        now = self._clock()
        self._prune(now)
        if len(self._failures) >= self._max:
            retry_after = math.ceil(self._window - (now - self._failures[0]))
            raise TooManyLoginAttemptsError(headers={"Retry-After": str(max(retry_after, 1))})
        self._failures.append(now)

    def reset(self) -> None:
        """Forget the failed attempts (after a successful login)."""
        self._failures.clear()


@dataclass(frozen=True, slots=True)
class Session:
    """An authenticated session."""

    username: str


class AuthStatus(StrEnum):
    """Whether login can work, and if not, whether the first-run setup applies."""

    CONFIGURED = "configured"
    # No user and nothing broken: the first-run setup can create it.
    NEEDS_SETUP = "needs_setup"
    # Must be fixed by hand, no setup, only 503: a bad SESSION_SECRET, AUTH_* set but unusable
    # (invalid hash, or only one of the two) with no user, or an unreadable user row.
    MISCONFIGURED = "misconfigured"


class AuthService:
    """Checks credentials and session tokens against the user stored in the database."""

    def __init__(
        self,
        settings: Settings,
        repository: AuthRepository,
        session_secret: str | None,
        env_invalid: bool = False,
        limiter: LoginRateLimiter | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Build the service. Use create_auth_service() at startup, which resolves the secret.

        Args:
            settings: Session lifetime and rate limit values.
            repository: Where the user is read from on every request.
            session_secret: Key that signs the cookies; None when it is too short.
            env_invalid: AUTH_* were set but unusable and there was no user to fall back on.
            limiter: Failed attempt limiter (one is built from the settings if None).
            clock: Time source for the token issue date.
        """
        self._settings = settings
        self._repository = repository
        # Only used after _load() has checked there is a secret.
        self._fingerprint_key = (session_secret or "").encode()
        self._env_invalid = env_invalid
        self._hasher = PasswordHasher()
        self._limiter = limiter or LoginRateLimiter(
            settings.login_max_failures, settings.login_window_seconds
        )
        # One argon2 check at a time: each one takes ~64 MiB and a CPU core.
        self._hash_slot = asyncio.Semaphore(1)
        self._serializer = (
            URLSafeTimedSerializer(
                session_secret, salt=_SESSION_SALT, signer_kwargs={"digest_method": hashlib.sha256}
            )
            if session_secret
            else None
        )
        self._clock = clock
        # Tokens issued before this instant are rejected. Logout moves it forward, and starting the
        # process sets it, so a restart also closes every session (there is no session store).
        self._sessions_valid_after = clock()

    @property
    def session_max_age(self) -> int:
        """Lifetime of a session cookie, in seconds."""
        return self._settings.session_ttl_hours * 3600

    async def _check(self) -> tuple[AuthStatus, StoredCredentials | None]:
        if self._serializer is None:
            return AuthStatus.MISCONFIGURED, None
        try:
            credentials = await self._repository.get_credentials()
        except CorruptCredentialsError:
            logger.error("The stored login user can't be read: protected endpoints answer 503")
            return AuthStatus.MISCONFIGURED, None
        if credentials is None:
            status = AuthStatus.MISCONFIGURED if self._env_invalid else AuthStatus.NEEDS_SETUP
            return status, None
        if not is_valid_password_hash(credentials.password_hash):
            logger.error("The stored password hash is not a valid argon2id hash: answering 503")
            return AuthStatus.MISCONFIGURED, None
        return AuthStatus.CONFIGURED, credentials

    async def status(self) -> AuthStatus:
        """Whether login works now, needs the first-run setup or must be fixed by hand."""
        status, _ = await self._check()
        return status

    async def _load(self) -> tuple[URLSafeTimedSerializer, StoredCredentials]:
        """The signer and the current user, or AuthNotConfiguredError (503).

        needs_setup and misconfigured answer the same 503; status() tells them apart.
        """
        _, credentials = await self._check()
        if self._serializer is None or credentials is None:
            raise AuthNotConfiguredError
        return self._serializer, credentials

    def _fingerprint(self, password_hash: str) -> str:
        # Ties sessions to the hash read in this request: any change (new salt every time) logs
        # everyone out, also when it is made by the CLI from outside the process (ADR-026).
        return hmac.new(self._fingerprint_key, password_hash.encode(), "sha256").hexdigest()[:32]

    async def login(self, username: str, password: str) -> str:
        """Check credentials and return a signed session token."""
        serializer, credentials = await self._load()
        self._limiter.acquire()

        # Digests of equal length, so the comparison doesn't leak the username's length either.
        username_ok = hmac.compare_digest(
            hashlib.sha256(username.encode()).digest(),
            hashlib.sha256(credentials.username.encode()).digest(),
        )
        # Always run the (slow) hash check so a wrong username takes as long as a wrong password.
        async with self._hash_slot:
            password_ok = await asyncio.to_thread(
                self._verify_password, credentials.password_hash, password
            )
        if not (username_ok and password_ok):
            logger.warning("Failed login attempt")
            raise InvalidCredentialsError

        self._limiter.reset()
        logger.info("Successful login")
        return serializer.dumps(
            {
                "u": credentials.username,
                "p": self._fingerprint(credentials.password_hash),
                "iat": self._clock(),
            }
        )

    def logout(self) -> None:
        """Invalidate every session issued so far (single user: logout is global)."""
        self._sessions_valid_after = self._clock()
        logger.info("Logout: all sessions closed")

    def _verify_password(self, password_hash: str, password: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerificationError:
            return False
        except InvalidHashError:  # _check() already rejects these; kept to fail closed anyway
            return False

    async def authenticate(self, token: str | None) -> Session:
        """Return the session for a token or raise UnauthorizedError."""
        serializer, credentials = await self._load()
        if not token:
            raise UnauthorizedError
        try:
            data = serializer.loads(token, max_age=self.session_max_age)
        except BadSignature as exc:
            raise UnauthorizedError from exc
        if (
            not isinstance(data, dict)
            or data.get("u") != credentials.username
            or data.get("p") != self._fingerprint(credentials.password_hash)
        ):
            raise UnauthorizedError
        issued_at = data.get("iat")
        if not isinstance(issued_at, int | float) or issued_at <= self._sessions_valid_after:
            raise UnauthorizedError
        return Session(username=credentials.username)


async def _session_secret(settings: Settings, repository: AuthRepository) -> str | None:
    configured = settings.session_secret.get_secret_value()
    if not configured:
        stored = await repository.get_or_create_session_secret(secrets.token_urlsafe(48))
        if len(stored) < MIN_SESSION_SECRET_LENGTH:
            logger.error(
                "The session secret stored in the database is too short: protected endpoints"
                " will answer 503"
            )
            return None
        return stored
    if len(configured) < MIN_SESSION_SECRET_LENGTH:
        # Not replaced by a generated one: a short secret is a mistake to fix, not to hide.
        logger.error(
            "SESSION_SECRET has fewer than %d characters: protected endpoints will answer 503."
            " Fix it, or remove it so the backend generates one",
            MIN_SESSION_SECRET_LENGTH,
        )
        return None
    return configured


async def _import_env_credentials(settings: Settings, repository: AuthRepository) -> bool:
    """Import AUTH_USERNAME/AUTH_PASSWORD_HASH once, if the database has no user (ADR-026).

    Returns whether AUTH_* were set but unusable (invalid hash, or only one of the two) with no
    user to fall back on: that must be fixed by hand, it doesn't open the first-run setup.
    """
    username = settings.auth_username
    password_hash = settings.auth_password_hash.get_secret_value()
    try:
        has_user = await repository.get_credentials() is not None
    except CorruptCredentialsError:
        has_user = True  # there is a row, just unreadable: never import over it
    if has_user:
        if username or password_hash:
            logger.warning(
                "AUTH_USERNAME/AUTH_PASSWORD_HASH are ignored: the user in the database is used"
                " (ADR-026). They can be removed from .env once you won't go back to a version"
                " before v8"
            )
        return False
    if not (username or password_hash):
        return False
    if not password_hash or not username:
        missing = "AUTH_PASSWORD_HASH" if not password_hash else "AUTH_USERNAME"
        logger.error(
            "%s is missing (the other AUTH_* variable is set): not imported, protected endpoints"
            " will answer 503",
            missing,
        )
        return True
    if not is_valid_password_hash(password_hash):
        logger.error(
            "AUTH_PASSWORD_HASH is not a valid argon2id hash (write it in single quotes in .env):"
            " not imported, protected endpoints will answer 503"
        )
        return True
    created = await repository.create_credentials(
        username, password_hash, created_by_dev_login=settings.dev_login
    )
    if created:
        logger.warning(
            "Login user imported from .env into the database (ADR-026). AUTH_USERNAME and"
            " AUTH_PASSWORD_HASH can now be removed from .env, but not until you are sure you"
            " won't go back to a version before v8"
        )
    return False


async def create_auth_service(
    settings: Settings, repository: AuthRepository, limiter: LoginRateLimiter | None = None
) -> AuthService:
    """Startup step, after the migrations and before serving: import .env, resolve the secret.

    Args:
        settings: SESSION_SECRET, AUTH_USERNAME, AUTH_PASSWORD_HASH, DEV_LOGIN and the limits.
        repository: The database user and the stored session secret.
        limiter: Failed attempt limiter (one is built from the settings if None).

    Returns:
        The service the app uses for login and every authenticated request.
    """
    env_invalid = await _import_env_credentials(settings, repository)
    secret = await _session_secret(settings, repository)
    service = AuthService(settings, repository, secret, env_invalid, limiter)
    status = await service.status()
    if status is AuthStatus.NEEDS_SETUP:
        logger.warning(
            "Login not configured: there is no user yet (set AUTH_USERNAME and a valid argon2id"
            " AUTH_PASSWORD_HASH in single quotes): protected endpoints will answer 503"
        )
    elif status is AuthStatus.MISCONFIGURED:
        logger.warning("Login not configured: protected endpoints will answer 503")
    return service
