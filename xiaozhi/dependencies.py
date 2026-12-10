import secrets
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from fastapi import HTTPException, Header, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired

from xiaozhi.config import (
    CSRF_MAX_AGE,
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    csrf_serializer,
    session_serializer,
)
from xiaozhi.core.security import extract_bearer_token, validate_access_token, verify_password
from xiaozhi.core.request_timing import measure

# Templates will be set by main.py after app creation
templates: Optional[Jinja2Templates] = None
_store = None


def init_dependencies(templates_instance: Jinja2Templates, store) -> None:
    global templates, _store
    templates = templates_instance
    _store = store
    if templates and hasattr(templates, "env"):
        def _default_ser(o):
            if hasattr(o, "isoformat"):
                return o.isoformat()
            return str(o)
        templates.env.policies["json.dumps_kwargs"] = {"default": _default_ser}


def get_current_user(request: Request) -> Optional[Dict[str, Any]]:
    """Get current user from session cookie OR JWT token."""
    # Try JWT token first (for mobile/API)
    auth_header = request.headers.get("Authorization")
    if auth_header:
        token = extract_bearer_token(auth_header)
        if token:
            user_info, error = validate_access_token(token)
            if user_info and not error:
                with measure(request, "db"):
                    user = _store.get_user(user_info["user_id"])
                if user and user.get("username") == user_info.get("username"):
                    return user

    # Try session cookie (for web)
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        payload = session_serializer.loads(token, max_age=SESSION_MAX_AGE)
        with measure(request, "db"):
            user = _store.get_user(int(payload["id"]))
        if (
            user
            and user["username"] == payload.get("username")
            and max(1, int(user.get("session_version", 1) or 1)) == max(1, int(payload.get("session_version", 1) or 1))
        ):
            return user
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        return None
    return None


def make_csrf_token(user: Optional[Dict[str, Any]]) -> str:
    return csrf_serializer.dumps(
        {
            "uid": int(user["id"]) if user else None,
            "nonce": secrets.token_urlsafe(16),
        }
    )


def validate_csrf(request: Request, token: str, user: Optional[Dict[str, Any]]) -> None:
    try:
        payload = csrf_serializer.loads(token, max_age=CSRF_MAX_AGE)
    except SignatureExpired as exc:
        raise HTTPException(status_code=403, detail="Form sudah kedaluwarsa. Muat ulang halaman.") from exc
    except BadSignature as exc:
        raise HTTPException(status_code=403, detail="Token keamanan form tidak valid.") from exc
    expected_uid = int(user["id"]) if user else None
    token_uid = payload.get("uid")
    # The token's subject must match the caller exactly. A token minted for an
    # anonymous visitor (uid=None) is only valid for anonymous submissions, and an
    # authenticated session must present a token bound to its own user id.
    if token_uid != expected_uid:
        raise HTTPException(status_code=403, detail="Token keamanan form tidak cocok dengan sesi.")


def is_api_request(request: Request) -> bool:
    """Check if request is targeting an API endpoint or expects JSON response."""
    path = request.url.path
    if path.startswith("/api/") or path.startswith("/ws/"):
        return True
    accept = request.headers.get("accept", "")
    if "application/json" in accept and "text/html" not in accept:
        return True
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    return False


def require_mcp_connected_if_not_admin(request: Request, user: Dict[str, Any]) -> None:
    """
    Enforce that non-admin users must have an active MCP WebSocket connection.
    Admin users bypass this check unconditionally.
    """
    role = str(user.get("role") or "user").lower()
    if role == "admin":
        return

    from xiaozhi.services.mcp_service import is_mcp_connected
    if not is_mcp_connected(int(user["id"])):
        if is_api_request(request):
            raise HTTPException(
                status_code=403,
                detail={
                    "success": False,
                    "mcp_required": True,
                    "mcp_connected": False,
                    "message": "Koneksi MCP wajib untuk akun non-admin. Silakan hubungkan endpoint WebSocket MCP."
                }
            )
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            raise HTTPException(
                status_code=303,
                headers={"Location": "/login?mode=mcp_gating&message=Endpoint+MCP+wajib+dihubungkan+terlebih+dahulu."}
            )
        raise HTTPException(
            status_code=403,
            detail={
                "success": False,
                "mcp_required": True,
                "mcp_connected": False,
                "message": "Koneksi MCP wajib untuk akun non-admin. Silakan hubungkan endpoint WebSocket MCP."
            }
        )


def render(request: Request, name: str, context: Optional[Dict[str, Any]] = None, status_code: int = 200):
    user = context["user"] if context is not None and "user" in context else get_current_user(request)

    mcp_connected = False
    if user and isinstance(user, dict) and "id" in user:
        try:
            from xiaozhi.services.mcp_service import is_mcp_connected
            mcp_connected = bool(is_mcp_connected(int(user["id"])))
        except Exception:
            mcp_connected = False

    role = str(user.get("role") or "user").lower() if user and isinstance(user, dict) else ""
    mcp_required = (role != "admin") if user else False

    active_announcement = None
    if user:
        try:
            from xiaozhi.services.announcement_service import get_active_announcement
            active_announcement = get_active_announcement()
        except Exception:
            active_announcement = None

    sse_token = ""
    if user and isinstance(user, dict) and "id" in user:
        try:
            from xiaozhi.services.sse_service import generate_sse_stream_token
            sse_token = generate_sse_stream_token(int(user["id"]))
        except Exception:
            sse_token = ""

    merged = {
        "user": user,
        "csrf_token": make_csrf_token(user),
        "sse_stream_token": sse_token,
        "mcp_connected": mcp_connected,
        "mcp_required": mcp_required,
        "active_announcement": active_announcement,
    }
    if context:
        merged.update(context)
        if "mcp_connected" not in context:
            merged["mcp_connected"] = mcp_connected
        if "mcp_required" not in context:
            merged["mcp_required"] = mcp_required
        if "active_announcement" not in context:
            merged["active_announcement"] = active_announcement
    with measure(request, "render"):
        return templates.TemplateResponse(
            request=request,
            name=name,
            context=merged,
            status_code=status_code,
        )


def redirect_with_message(url: str, message: str, status_code: int = 303) -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url=f"{url}{sep}{urlencode({'message': message})}", status_code=status_code)


def redirect_with_error(url: str, error: str, status_code: int = 303) -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url=f"{url}{sep}{urlencode({'error': error})}", status_code=status_code)


def require_user(request: Request) -> Dict[str, Any]:
    user = get_current_user(request)
    if not user:
        if is_api_request(request):
            raise HTTPException(status_code=401, detail="Sesi login telah berakhir. Silakan masuk kembali.")
        # Check if browser page request (Accept HTML)
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            raise HTTPException(status_code=303, headers={"Location": "/login?message=Silakan+masuk+terlebih+dahulu."})
        raise HTTPException(status_code=401, detail="Login diperlukan.")
    return user


def require_admin(request: Request) -> Dict[str, Any]:
    user = get_current_user(request)
    if not user:
        if is_api_request(request):
            raise HTTPException(status_code=401, detail="Sesi login telah berakhir. Silakan masuk kembali.")
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            raise HTTPException(status_code=303, headers={"Location": "/login?message=Silakan+masuk+terlebih+dahulu."})
        raise HTTPException(status_code=401, detail="Login diperlukan.")
    if user.get("role") != "admin":
        if is_api_request(request):
            raise HTTPException(status_code=403, detail="Akses admin diperlukan.")
        accept = request.headers.get("accept", "")
        if "text/html" in accept:
            raise HTTPException(status_code=303, headers={"Location": "/dashboard"})
        raise HTTPException(status_code=403, detail="Akses admin diperlukan.")
    return user


def generate_csrf(user: Optional[Dict[str, Any]]) -> str:
    return make_csrf_token(user)


def get_store():
    global _store
    if _store is None:
        from xiaozhi.database.factory import create_store
        _store = create_store()
    return _store
