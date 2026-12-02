"""Bearer authentication and role-based authorization for API v1 routes."""

import hashlib
import hmac
import ipaddress
from dataclasses import dataclass
from typing import Annotated, Callable

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import ApiCredential, Role, settings

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    """Authenticated API identity resolved from a configured credential."""

    user_id: str
    role: Role


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "code": "AUTHENTICATION_REQUIRED",
            "message": "A valid bearer token is required.",
        },
        headers={"WWW-Authenticate": "Bearer"},
    )


def _is_direct_loopback(request: Request) -> bool:
    """Return whether the TCP peer itself is loopback; forwarded headers are never trusted."""
    if request.client is None:
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def get_current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> Principal:
    """Resolve a principal from a configured token digest or explicit local bypass."""
    if (
        settings.ENV == "development"
        and settings.AUTH_DEV_BYPASS
        and settings.AUTH_DEV_USER_ID.strip()
        and settings.AUTH_DEV_ROLE is not None
        and _is_direct_loopback(request)
    ):
        return Principal(settings.AUTH_DEV_USER_ID.strip(), settings.AUTH_DEV_ROLE)

    if credentials is None:
        raise _unauthorized()

    token = credentials.credentials
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    matched_credential: ApiCredential | None = None
    for credential in settings.API_CREDENTIALS_JSON:
        if hmac.compare_digest(token_digest, credential.token_sha256):
            matched_credential = credential

    if matched_credential is None:
        raise _unauthorized()
    return Principal(matched_credential.user_id, matched_credential.role)


def require_roles(*allowed_roles: Role) -> Callable[..., Principal]:
    """Create a dependency that requires an authenticated principal with an allowed role."""
    if not allowed_roles:
        raise ValueError("At least one role must be allowed.")

    def check_role(principal: Annotated[Principal, Depends(get_current_principal)]) -> Principal:
        if principal.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "FORBIDDEN",
                    "message": "Your role does not have permission to perform this operation.",
                },
            )
        return principal

    return check_role
