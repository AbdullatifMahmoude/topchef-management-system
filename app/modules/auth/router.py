from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.enums import UserRole
from app.core.exceptions import AuthenticationError, AuthenticationServiceUnavailable
from app.core.rate_limit import extract_client_ip
from app.core.redis import get_redis
from app.core.security import decode_token
from app.core.token_blacklist import TokenBlacklist
from app.modules.auth.dependencies import get_current_user, security_scheme
from app.modules.auth.schemas import LoginRequest, MessageResponse, TokenResponse
from app.modules.auth.service import AuthService
from app.modules.infrastructure.delivery import require_delivery_app

router = APIRouter(prefix="/auth", tags=["auth"])

@router.post("/login", response_model=TokenResponse)
async def login(
    login_data: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis = Depends(get_redis),
    role: UserRole | None = None,
):
    if role == UserRole.DELIVERY:
        require_delivery_app()
    auth_service = AuthService(db)
    client_ip = extract_client_ip(request)
    response = (
        await auth_service.login(login_data, expected_role=role, redis=redis, client_ip=client_ip)
        if role
        else await auth_service.login(login_data, redis=redis, client_ip=client_ip)
    )
    
    # Start shift only if the user is a cashier
    if response.role == UserRole.CASHIER:
        from app.modules.shifts.service import ShiftsService
        shifts_service = ShiftsService(db, redis)
        await shifts_service.start_shift(response.user_id, sync_web_orders=True)
    
    
    return response


@router.post("/logout", response_model=MessageResponse)
async def logout(
    close_shift: bool = True,
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
    _current_user = Depends(get_current_user),
    redis = Depends(get_redis),
):
    """Revoke JWT token (Logout)."""
    token = credentials.credentials
    payload = decode_token(token)
    if payload:
        exp = payload.get("exp")
        user_id = payload.get("user_id")
        if not isinstance(exp, int):
            raise AuthenticationError("Token payload is malformed")
        # A cashier must be able to correct a missing cash count before the
        # token is revoked; otherwise logout could strand an open shift.
        if user_id and close_shift:
            from app.core.enums import UserRole
            if payload.get("role") == UserRole.CASHIER.value:
                from app.core.database import AsyncSessionLocal
                from app.modules.shifts.service import ShiftsService
                async with AsyncSessionLocal() as db:
                    shifts_service = ShiftsService(db, redis)
                    await shifts_service.end_shift(user_id, sync_web_orders=True)
        if not await TokenBlacklist().revoke_token(token, exp):
            raise AuthenticationServiceUnavailable()
    
    return {"message": "Logged out successfully"}
