"""Local API authentication helpers."""

import hmac

from fastapi import Depends, HTTPException, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings

_bearer_scheme = HTTPBearer(auto_error=False)


def _auth_bypass_allowed(settings: Settings) -> bool:
    return settings.allow_unauthenticated and settings.environment != "production"


def is_token_valid(provided: str | None, expected: str | None) -> bool:
    """Validate a provided token against the expected token using constant-time UTF-8 comparison.

    Fails closed: empty or missing expected tokens never validate.
    """
    if not expected or not expected.strip():
        return False
    if not provided or not provided.strip():
        return False
    try:
        return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def require_api_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce bearer token authentication on REST endpoints."""
    if _auth_bypass_allowed(settings):
        return

    provided = credentials.credentials if credentials else None
    if not is_token_valid(provided, settings.api_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def validate_ws_token(
    websocket: WebSocket,
    settings: Settings = Depends(get_settings),
) -> bool:
    """Validate WebSocket authentication via Authorization: Bearer header."""
    if _auth_bypass_allowed(settings):
        return True

    header_auth = websocket.headers.get("authorization", "")
    header_token: str | None = None
    if header_auth.lower().startswith("bearer "):
        header_token = header_auth[7:].strip()

    if is_token_valid(header_token, settings.api_token):
        return True

    await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
    return False
