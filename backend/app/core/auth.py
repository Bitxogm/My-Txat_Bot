"""Accounts (ADR-032): sign up, sign in, recovery code, password change and open sessions.

A session is a random token in an httpOnly cookie; the database keeps only its SHA-256, so
neither the database nor a backup is enough to use one. Passwords and recovery codes are argon2id.
"""

import asyncio
import hashlib
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.config import Settings
from app.core.errors import (
    AppError,
    InvalidCredentialsError,
    InvalidCurrentPasswordError,
    InvalidRecoveryCodeError,
    PasswordChangedConcurrentlyError,
    SessionNotFoundError,
    TooManyLoginAttemptsError,
    TooManySignUpsError,
    UnauthorizedError,
    UsernameTakenError,
)
from app.domain.user import (
    Session,
    SessionInfo,
    User,
    new_recovery_code,
    normalize_recovery_code,
    username_key,
)
from app.ports.users import SessionRepository, UserRepository

logger = logging.getLogger(__name__)

SESSION_COOKIE = "txat_session"
SESSION_COOKIE_PATH = "/api"
# Failures of the whole server, as a multiple of those of one account: trying many names doesn't
# get around the limit of each one, nor fill the memory with them.
GLOBAL_FACTOR = 10
# Accounts created per hour in the whole server, and tries with a name that was taken: those only
# tell which names exist, and must not use up the sign-ups of the others.
SIGN_UPS_PER_HOUR = 10
TAKEN_NAMES_PER_HOUR = 60
_HOUR = 3600


class AttemptLimiter:
    """Sliding window of failed attempts, per key and in total.

    There is no limit per IP: behind nginx every client has the same one, and the header with the
    real one can be made up by whoever reaches the backend directly.
    """

    def __init__(
        self,
        max_per_key: int,
        max_total: int,
        window_seconds: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_per_key = max_per_key
        self._max_total = max_total
        self._window = window_seconds
        self._clock = clock
        # Never longer than max_total.
        self._attempts: deque[tuple[float, str]] = deque()

    def acquire(self, key: str) -> int | None:
        """Reserve an attempt, counted as a failure until ``succeed``. No await in between, so
        simultaneous requests can't all pass before the first one is counted.

        Args:
            key: What is being tried (an account).

        Returns:
            None if it may go on, or the seconds to wait.
        """
        now = self._clock()
        while self._attempts and now - self._attempts[0][0] >= self._window:
            self._attempts.popleft()
        own = [at for at, tried in self._attempts if tried == key]
        oldest: float | None = None
        if len(own) >= self._max_per_key:
            oldest = own[0]
        elif len(self._attempts) >= self._max_total:
            oldest = self._attempts[0][0]
        if oldest is not None:
            return max(math.ceil(self._window - (now - oldest)), 1)
        self._attempts.append((now, key))
        return None

    def succeed(self, key: str) -> None:
        """Forget the failures of a key. Those of the others stay."""
        self._attempts = deque(item for item in self._attempts if item[1] != key)


@dataclass(frozen=True, slots=True)
class SignedIn:
    """A session just opened.

    Attributes:
        token: Goes in the cookie; it is not stored.
        max_age: Seconds the cookie lasts, or None to last until the browser is closed.
        recovery_code: A new code to show once, when there is one.
    """

    token: str
    max_age: int | None
    recovery_code: str | None = None


def _hash_token(token: str) -> str:
    # Plain SHA-256 is enough: the token is 256 random bits, there is nothing to guess.
    return hashlib.sha256(token.encode()).hexdigest()


class AuthService:
    """Everything the account routes do."""

    def __init__(
        self,
        settings: Settings,
        users: UserRepository,
        sessions: SessionRepository,
        hasher: PasswordHasher | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Build the service.

        Args:
            settings: Session lifetimes and attempt limits.
            users: The accounts.
            sessions: The open sessions.
            hasher: argon2id parameters (the library's by default; cheaper ones in tests).
            clock: Date of the sessions.
            monotonic: Clock of the attempt limits.
        """
        self._settings = settings
        self._users = users
        self._sessions = sessions
        self._hasher = hasher or PasswordHasher()
        self._clock = clock
        per_account = settings.login_max_failures

        def limiter() -> AttemptLimiter:
            total = per_account * GLOBAL_FACTOR
            return AttemptLimiter(per_account, total, settings.login_window_seconds, monotonic)

        # One count each: what somebody without a session does at the sign-in uses up neither the
        # recovery nor the changes of who is already inside.
        self._sign_ins = limiter()
        self._recoveries = limiter()
        self._confirmations = limiter()
        self._sign_ups = AttemptLimiter(SIGN_UPS_PER_HOUR, SIGN_UPS_PER_HOUR, _HOUR, monotonic)
        self._taken_names = AttemptLimiter(
            TAKEN_NAMES_PER_HOUR, TAKEN_NAMES_PER_HOUR, _HOUR, monotonic
        )
        # One argon2 computation at a time: each one takes ~64 MiB and a CPU core.
        self._hash_slot = asyncio.Semaphore(1)
        # Checked when the account doesn't exist, so the answer takes as long as if it did.
        self._no_user_hash = self._hasher.hash(secrets.token_urlsafe(16))

    async def _hash(self, secret: str) -> str:
        async with self._hash_slot:
            return await asyncio.to_thread(self._hasher.hash, secret)

    async def _verify(self, stored: str | None, secret: str) -> bool:
        def check() -> bool:
            try:
                return self._hasher.verify(stored or self._no_user_hash, secret)
            except (VerificationError, InvalidHashError):
                return False

        async with self._hash_slot:
            return await asyncio.to_thread(check) and stored is not None

    @staticmethod
    def _reserve(limiter: AttemptLimiter, key: str) -> None:
        wait = limiter.acquire(key)
        if wait is not None:
            raise TooManyLoginAttemptsError(headers={"Retry-After": str(wait)})

    async def _open(
        self, user: User, device: str, remember: bool, recovery_code: str | None = None
    ) -> SignedIn | None:
        now = self._clock()
        lifetime = (
            timedelta(days=self._settings.session_remember_days)
            if remember
            else timedelta(hours=self._settings.session_ttl_hours)
        )
        token = secrets.token_urlsafe(32)
        await self._sessions.delete_expired(now)
        if not await self._sessions.create(
            user, _hash_token(token), device, now, now + lifetime, remember=remember
        ):
            return None
        return SignedIn(token, int(lifetime.total_seconds()) if remember else None, recovery_code)

    def _taken(self, username: str) -> AppError:
        wait = self._taken_names.acquire("")
        if wait is None:
            return UsernameTakenError()
        return TooManySignUpsError(headers={"Retry-After": str(wait)})

    async def has_accounts(self) -> bool:
        """Whether somebody has signed up already."""
        return await self._users.any()

    async def sign_up(
        self, username: str, password: str, *, device: str, remember: bool
    ) -> SignedIn:
        """Create an account and open its first session.

        Args:
            username: The new name, already checked (``normalize_username``).
            password: The password (length already checked).
            device: Label of the browser.
            remember: Whether the session outlives the browser.

        Returns:
            The session, with the recovery code to show once.

        Raises:
            TooManySignUpsError: Too many accounts in the last hour.
            UsernameTakenError: There is an account with that name.
        """
        if await self._users.by_username(username) is not None:
            raise self._taken(username)
        wait = self._sign_ups.acquire("")
        if wait is not None:
            raise TooManySignUpsError(headers={"Retry-After": str(wait)})
        code = new_recovery_code()
        user = await self._users.create(
            username, await self._hash(password), await self._hash(normalize_recovery_code(code))
        )
        if user is None:  # somebody took it while the hashes were computed
            raise self._taken(username)
        logger.info("Account created")
        signed_in = await self._open(user, device, remember, code)
        if signed_in is None:  # pragma: no cover - nobody else knows the new password yet
            raise PasswordChangedConcurrentlyError
        return signed_in

    async def sign_in(
        self, username: str, password: str, *, device: str, remember: bool
    ) -> SignedIn:
        """Check the password and open a session.

        Raises:
            TooManyLoginAttemptsError: Too many failures of this account, or of the server.
            InvalidCredentialsError: Wrong name or password, without saying which.
        """
        key = username_key(username)
        self._reserve(self._sign_ins, key)
        user = await self._users.by_username(username)
        password_ok = await self._verify(user.password_hash if user else None, password)
        signed_in = await self._open(user, device, remember) if user and password_ok else None
        if signed_in is None:
            logger.warning("Failed login attempt")
            raise InvalidCredentialsError
        self._sign_ins.succeed(key)
        logger.info("Successful login")
        return signed_in

    async def recover(
        self, username: str, code: str, new_password: str, *, device: str
    ) -> SignedIn:
        """Set a new password with the recovery code, which is replaced by another one. Every
        other session is closed.

        Raises:
            TooManyLoginAttemptsError: Too many failures of this account, or of the server.
            InvalidRecoveryCodeError: Wrong name or code, without saying which.
        """
        key = username_key(username)
        self._reserve(self._recoveries, key)
        user = await self._users.by_username(username)
        code_ok = await self._verify(
            user.recovery_hash if user else None, normalize_recovery_code(code)
        )
        if user is None or not code_ok:
            logger.warning("Failed recovery attempt")
            raise InvalidRecoveryCodeError
        new_code = new_recovery_code()
        changed = await self._users.recover(
            user.id,
            await self._hash(new_password),
            await self._hash(normalize_recovery_code(new_code)),
            expected_recovery=user.recovery_hash,
        )
        updated = await self._users.get(user.id) if changed else None
        signed_in = await self._open(updated, device, False, new_code) if updated else None
        if signed_in is None:  # the same code was used twice at once
            raise InvalidRecoveryCodeError
        self._recoveries.succeed(key)
        self._sign_ins.succeed(key)
        logger.warning("Password recovered: every other session is closed")
        return signed_in

    async def _checked(self, session: Session, password: str) -> User:
        """The user of a session, once the password is confirmed."""
        self._reserve(self._confirmations, session.user_id)
        user = await self._users.get(session.user_id)
        if user is None:
            raise UnauthorizedError
        if not await self._verify(user.password_hash, password):
            logger.warning("Wrong current password")
            raise InvalidCurrentPasswordError
        return user

    async def change_password(
        self,
        session: Session,
        current_password: str,
        new_password: str,
        *,
        device: str,
    ) -> SignedIn:
        """Change the password. Every session is closed, and a new one is opened for this browser.

        Raises:
            TooManyLoginAttemptsError: Too many failures of this account, or of the server.
            InvalidCurrentPasswordError: The current password is wrong.
            PasswordChangedConcurrentlyError: It changed in another session meanwhile.
        """
        user = await self._checked(session, current_password)
        new_hash = await self._hash(new_password)
        if not await self._users.set_password(user.id, new_hash, expected_hash=user.password_hash):
            raise PasswordChangedConcurrentlyError
        updated = await self._users.get(user.id)
        signed_in = await self._open(updated, device, session.remember) if updated else None
        if signed_in is None:
            raise PasswordChangedConcurrentlyError
        self._confirmations.succeed(session.user_id)
        logger.warning("Password changed: every other session is closed")
        return signed_in

    async def replace_recovery_code(self, session: Session, current_password: str) -> str:
        """Replace the recovery code: the previous one stops working.

        Returns:
            The new code, to show once.

        Raises:
            TooManyLoginAttemptsError: Too many failures of this account, or of the server.
            InvalidCurrentPasswordError: The password is wrong.
            PasswordChangedConcurrentlyError: It changed in another session meanwhile.
        """
        user = await self._checked(session, current_password)
        code = new_recovery_code()
        recovery_hash = await self._hash(normalize_recovery_code(code))
        if not await self._users.set_recovery(
            user.id, recovery_hash, expected_password=user.password_hash
        ):
            raise PasswordChangedConcurrentlyError
        self._confirmations.succeed(session.user_id)
        logger.info("Recovery code replaced")
        return code

    async def authenticate(self, token: str | None) -> Session:
        """The session of a cookie, or UnauthorizedError."""
        session = await self._sessions.find(_hash_token(token), self._clock()) if token else None
        if session is None:
            raise UnauthorizedError
        return session

    async def replace(self, token: str | None) -> None:
        """Close the session a browser had, once it has opened another one."""
        session = await self._sessions.find(_hash_token(token), self._clock()) if token else None
        if session is not None:
            await self._sessions.close(session.user_id, session.id)

    async def list_sessions(self, session: Session) -> list[SessionInfo]:
        """The open sessions of the user."""
        return await self._sessions.list_for(session.user_id, self._clock())

    async def close_session(self, session: Session, session_id: str) -> None:
        """Close one session of the user, or SessionNotFoundError."""
        if not await self._sessions.close(session.user_id, session_id):
            raise SessionNotFoundError

    async def close_other_sessions(self, session: Session) -> None:
        """Close every session of the user but this one."""
        await self._sessions.close_others(session.user_id, session.id)

    async def sign_out(self, session: Session) -> None:
        """Close this session; the others of the user stay open."""
        await self._sessions.close(session.user_id, session.id)
        logger.info("Logout")
