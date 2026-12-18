from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import UserRole
from app.core.exceptions import AuthenticationError, AuthorizationError
from app.core.logging import logger
from app.core.rate_limit import (
    check_login_lockout,
    clear_login_failures,
    enforce_rate_limit,
    record_login_failure,
)
from app.core.security import create_access_token, verify_password
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import LoginRequest, TokenResponse

_MAX_FAILED_ATTEMPTS = 5
_LOCKOUT_DURATION_SECONDS = 300  # 5 minutes


class AuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = AuthRepository(db)

    async def login(
        self,
        credentials: LoginRequest,
        *,
        expected_role: UserRole | None = None,
        redis=None,
        client_ip: str | None = None,
    ) -> TokenResponse:
        if client_ip:
            await enforce_rate_limit(
                redis,
                bucket="staff_login_ip",
                key=client_ip,
                max_requests=25,
                window_seconds=300,
            )

        username_key = credentials.username.lower()
        lockout_key = f"staff_login:{username_key}"

        # Check if account is temporarily locked
        remaining = await check_login_lockout(redis, lockout_key)
        if remaining > 0:
            logger.warning(f"Login blocked: account '{credentials.username}' is temporarily locked for {remaining}s")
            raise AuthenticationError(
                f"Account temporarily locked due to repeated failed login attempts. Try again in {remaining} seconds."
            )

        user = await self.repo.get_user_by_username(credentials.username)
        if user is None and expected_role == UserRole.DELIVERY and credentials.username != username_key:
            user = await self.repo.get_user_by_username(username_key)

        if not user:
            logger.warning(f"Login attempt failed: user '{credentials.username}' not found")
            await record_login_failure(
                redis, lockout_key, max_attempts=_MAX_FAILED_ATTEMPTS, lockout_seconds=_LOCKOUT_DURATION_SECONDS
            )
            raise AuthenticationError("Invalid username or password")

        if not user.is_active:
            logger.warning(f"Login attempt by inactive user: '{credentials.username}'")
            raise AuthenticationError("Account is deactivated. Contact administrator.")

        if not verify_password(credentials.password, user.hashed_password):
            logger.warning(f"Login attempt failed: wrong password for '{credentials.username}'")
            await record_login_failure(
                redis, lockout_key, max_attempts=_MAX_FAILED_ATTEMPTS, lockout_seconds=_LOCKOUT_DURATION_SECONDS
            )
            raise AuthenticationError("Invalid username or password")

        # Successful login — reset failed attempts
        await clear_login_failures(redis, lockout_key)

        if expected_role is not None and user.role != expected_role:
            raise AuthorizationError("Account cannot sign in to this application")

        token_data = {
            "sub": user.username,
            "user_id": user.id,
            "role": user.role.value,
        }
        access_token = create_access_token(data=token_data)

        response = TokenResponse(
            access_token=access_token,
            token_type="bearer",
            user_id=user.id,
            username=user.username,
            role=user.role,
        )
        if expected_role == UserRole.DELIVERY:
            if not await self.repo.mark_captain_online(response.user_id):
                raise AuthorizationError("Account cannot sign in to this application")
            await self.db.commit()

        logger.info("User login succeeded user_id=%s role=%s", response.user_id, response.role.value)
        return response
