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
    InvalidCurrentPasswordError,
    InvalidSetupCodeError,
    PasswordChangedConcurrentlyError,
    SetupAlreadyDoneError,
    TooManyLoginAttemptsError,
    UnauthorizedError,
)
from app.domain.auth import CorruptCredentialsError, StoredCredentials, is_valid_password_hash
from app.ports.auth import AuthRepository

logger = logging.getLogger(__name__)

SESSION_COOKIE = "txat_session"
SESSION_COOKIE_PATH = "/api"
_SESSION_SALT = "txat-session"
# Failed attempts after which the first-run setup code stops working until a restart.
SETUP_CODE_MAX_FAILURES = 5
# Fixed prefix of the only log line that carries the setup code.
SETUP_CODE_LOG_PREFIX = "SETUP CODE:"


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
        # In memory only, so it assumes a single uvicorn process: with several workers each one
        # would have its own code (ADR-026).
        self._setup_code: str | None = None
        # Own counter, independent of the login limiter: a successful login doesn't reset it.
        self._setup_code_failures = 0

    @property
    def session_max_age(self) -> int:
        """Lifetime of a session cookie, in seconds."""
        return self._settings.session_ttl_hours * 3600

    async def _check(self, log: bool = True) -> tuple[AuthStatus, StoredCredentials | None]:
        if self._serializer is None:
            return AuthStatus.MISCONFIGURED, None
        try:
            credentials = await self._repository.get_credentials()
        except CorruptCredentialsError:
            if log:
                logger.error("The stored login user can't be read: protected endpoints answer 503")
            return AuthStatus.MISCONFIGURED, None
        if credentials is None:
            status = AuthStatus.MISCONFIGURED if self._env_invalid else AuthStatus.NEEDS_SETUP
            return status, None
        if not is_valid_password_hash(credentials.password_hash):
            if log:
                logger.error("The stored password hash is not a valid argon2id hash: answering 503")
            return AuthStatus.MISCONFIGURED, None
        return AuthStatus.CONFIGURED, credentials

    async def status(self, *, log: bool = False) -> AuthStatus:
        """Whether login works now, needs the first-run setup or must be fixed by hand.

        Args:
            log: Log why it is misconfigured. Off by default because GET /api/auth/status is
                public and could fill the logs; startup, login and authenticated requests log.
        """
        status, _ = await self._check(log=log)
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
        return self._issue_token(serializer, credentials.username, credentials.password_hash)

    def open_setup(self) -> str:
        """Generate the one-time code of the first-run setup (~128 bits) and return it.

        Called once, at startup, only when status() is NEEDS_SETUP.
        """
        self._setup_code = secrets.token_urlsafe(16)
        self._setup_code_failures = 0
        return self._setup_code

    def _issue_token(
        self, serializer: URLSafeTimedSerializer, username: str, password_hash: str
    ) -> str:
        return serializer.dumps(
            {"u": username, "p": self._fingerprint(password_hash), "iat": self._clock()}
        )

    async def _has_user(self) -> bool:
        try:
            return await self._repository.get_credentials() is not None
        except CorruptCredentialsError:
            return True  # there is a row, just unreadable: never create one over it

    def _check_setup_code(self, candidate: str) -> bool:
        """Compare the code and count a failure. Sync on purpose: no await between the two."""
        expected = self._setup_code
        if expected is None:  # burned, used, or never generated: nothing is compared
            return False
        # Digests of equal length, so the comparison doesn't leak the code's length.
        if hmac.compare_digest(
            hashlib.sha256(candidate.encode()).digest(),
            hashlib.sha256(expected.encode()).digest(),
        ):
            return True
        self._setup_code_failures += 1
        if self._setup_code_failures >= SETUP_CODE_MAX_FAILURES:
            self._setup_code = None
            logger.warning(
                "Setup code disabled after %d failed attempts: restart the backend to get a new"
                " one",
                SETUP_CODE_MAX_FAILURES,
            )
        return False

    async def setup(self, code: str, username: str, password: str) -> str:
        """Create the first user with the one-time code and return a signed session token.

        Args:
            code: The one-time code printed in the startup log.
            username: The new username, already checked and normalized to NFC.
            password: The new password (length already checked).

        Returns:
            A session token for the new user, like the one login() returns.

        Raises:
            TooManyLoginAttemptsError: The global attempt limiter is full.
            SetupAlreadyDoneError: There is a user already (also if another setup won the race).
            InvalidSetupCodeError: Wrong code, or no active code (burned, used, or not generated).
        """
        self._limiter.acquire()
        if await self._has_user():
            raise SetupAlreadyDoneError
        if not self._check_setup_code(code):
            logger.warning("Failed setup code attempt")
            raise InvalidSetupCodeError
        # Same slot as the login check: one argon2 computation at a time.
        async with self._hash_slot:
            password_hash = await asyncio.to_thread(self._hasher.hash, password)
        if self._serializer is None:  # no code is generated without a secret; fail closed anyway
            raise AuthNotConfiguredError
        if not await self._repository.create_credentials(username, password_hash):
            raise SetupAlreadyDoneError
        self._setup_code = None
        self._limiter.reset()
        logger.warning("Login user created with the first-run setup")
        return self._issue_token(self._serializer, username, password_hash)

    async def change_password(self, current_password: str, new_password: str) -> str:
        """Replace the password of the logged-in user and return a new session token.

        Every other session stops working: the new hash has a new salt, so their fingerprint no
        longer matches (ADR-026). The caller must already hold a valid session.

        Args:
            current_password: The password in use now; a wrong one counts as a failed login.
            new_password: The new password (length already checked). It may equal the current one.

        Returns:
            A session token for the new hash, so the session making the change stays in.

        Raises:
            TooManyLoginAttemptsError: The global attempt limiter is full.
            InvalidCurrentPasswordError: `current_password` is wrong.
            PasswordChangedConcurrentlyError: The hash changed after it was verified.
            AuthNotConfiguredError: There is no usable user (also if it was removed meanwhile).
        """
        self._limiter.acquire()
        serializer, credentials = await self._load()
        # Same slot as the login: one argon2 computation at a time.
        async with self._hash_slot:
            password_ok = await asyncio.to_thread(
                self._verify_password, credentials.password_hash, current_password
            )
        if not password_ok:
            logger.warning("Failed password change attempt: wrong current password")
            raise InvalidCurrentPasswordError
        async with self._hash_slot:
            password_hash = await asyncio.to_thread(self._hasher.hash, new_password)
        # Only if the hash is still the one just verified: a concurrent change (another request
        # or the CLI) must not be overwritten nor answered with a cookie that no longer works.
        if not await self._repository.update_credentials(
            password_hash, expected_hash=credentials.password_hash
        ):
            _, current = await self._check()
            if current is None:  # the user was removed (or broken) meanwhile
                raise AuthNotConfiguredError
            # The attempt stays counted: reset() is only for a completed change.
            logger.warning("Password change rejected: the password changed meanwhile")
            raise PasswordChangedConcurrentlyError
        self._limiter.reset()
        logger.warning("Password changed: every other session is closed")
        return self._issue_token(serializer, credentials.username, password_hash)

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
                " (ADR-026). They can be removed from .env once you won't go back to v0.1.0 or"
                " earlier (before database migration 8)"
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
            " won't go back to v0.1.0 or earlier (before database migration 8)"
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
    status = await service.status(log=True)
    if status is AuthStatus.NEEDS_SETUP:
        code = service.open_setup()
        logger.warning(
            "Login not configured: there is no user yet. Open the app and create it with the"
            " setup code below; until then protected endpoints answer 503"
        )
        # The only place the code is ever logged: one line, fixed prefix, once per startup.
        logger.warning("%s %s", SETUP_CODE_LOG_PREFIX, code)
    elif status is AuthStatus.MISCONFIGURED:
        logger.warning("Login not configured: protected endpoints will answer 503")
    return service
