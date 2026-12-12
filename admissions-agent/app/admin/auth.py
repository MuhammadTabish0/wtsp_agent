"""Shared staff authentication for /staff, /api/staff/*, /api/analytics/* and /admin."""

from __future__ import annotations

import base64
import hmac

from fastapi import HTTPException, Request, WebSocket

from app.config import get_settings


def staff_users() -> dict[str, tuple[str, str]]:
    """Return username -> (password, role).

    Each role has its own password. The counsellor and viewer accounts exist only
    when their password is set, so an unset password never opens an account.
    """
    settings = get_settings()
    users: dict[str, tuple[str, str]] = {}
    if settings.ADMIN_PASSWORD:
        users[settings.ADMIN_USERNAME] = (settings.ADMIN_PASSWORD, "admin")
    if settings.COUNSELLOR_PASSWORD:
        users[settings.COUNSELLOR_USERNAME] = (settings.COUNSELLOR_PASSWORD, "counsellor")
    if settings.VIEWER_PASSWORD:
        users[settings.VIEWER_USERNAME] = (settings.VIEWER_PASSWORD, "viewer")
    return users


def check_credentials(username: str, password: str) -> str | None:
    """Return the role for valid credentials, else None (constant-time compare)."""
    expected = staff_users().get(username)
    if expected is None:
        # Compare anyway so timing does not reveal which usernames exist.
        hmac.compare_digest(password, password)
        return None
    if not hmac.compare_digest(password.encode("utf-8"), expected[0].encode("utf-8")):
        return None
    return expected[1]


def authenticate_staff(request: Request, require_write: bool = False) -> dict[str, str]:
    """Authenticate staff via session cookie or HTTP Basic auth. Always required."""
    user: str | None = None
    role: str | None = None

    session = request.scope.get("session")
    if isinstance(session, dict) and session.get("staff_user"):
        user = str(session["staff_user"])
        role = str(session.get("staff_role", "viewer"))
        # A session for an account that no longer exists (password unset) is invalid.
        if user not in staff_users():
            user = role = None

    if user is None:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
                username, password = decoded.split(":", 1)
            except Exception as exc:
                raise HTTPException(status_code=401, detail="Malformed Authorization header") from exc
            role = check_credentials(username, password)
            if role is None:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid staff credentials",
                    headers={"WWW-Authenticate": "Basic"},
                )
            user = username

    if user is None or role is None:
        raise HTTPException(
            status_code=401,
            detail="Staff authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )

    if require_write and role == "viewer":
        raise HTTPException(status_code=403, detail="Viewer role cannot modify conversations")
    return {"username": user, "role": role}


def require_staff(request: Request) -> dict[str, str]:
    """FastAPI dependency: any authenticated staff role (read-only access)."""
    return authenticate_staff(request, require_write=False)


def authenticate_staff_websocket(websocket: WebSocket) -> dict[str, str] | None:
    """Authenticate a staff WebSocket via session cookie or HTTP Basic header."""
    session = websocket.scope.get("session")
    if isinstance(session, dict) and session.get("staff_user"):
        user = str(session["staff_user"])
        role = str(session.get("staff_role", "viewer"))
        if user in staff_users():
            return {"username": user, "role": role}

    auth_header = websocket.headers.get("authorization", "")
    if auth_header.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
            username, password = decoded.split(":", 1)
        except Exception:
            return None
        role = check_credentials(username, password)
        if role is not None:
            return {"username": username, "role": role}
    return None
