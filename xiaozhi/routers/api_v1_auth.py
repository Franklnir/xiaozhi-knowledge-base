"""
API v1 Authentication endpoints for mobile and API clients.
Uses JWT tokens instead of session cookies.
"""
import requests
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from xiaozhi.config import DEFAULT_UI_THEME, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET
from xiaozhi.core.security import (
    create_token_pair,
    validate_access_token,
    validate_refresh_token,
    verify_password,
)
from xiaozhi.core.rate_limiter import enforce_predefined_limit
from xiaozhi.dependencies import get_store
from xiaozhi.services.mcp_service import is_mcp_connected

router = APIRouter(prefix="/api/v1/auth", tags=["API v1 Auth"])


# ── Request/Response Models ────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32, pattern=r"[a-z0-9_]+")
    password: str = Field(..., min_length=6, max_length=128)


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=32, pattern=r"[a-z0-9_]+")
    password: str = Field(..., min_length=6, max_length=128)


class GoogleAuthRequest(BaseModel):
    id_token: str
    action: str = "login"  # "login", "register", "link"


class RefreshRequest(BaseModel):
    refresh_token: str


class TokenResponse(BaseModel):
    success: bool = True
    data: dict = None
    message: str = "OK"


class ApiError(BaseModel):
    success: bool = False
    data: None = None
    message: str


# ── Endpoints ──────────────────────────────────────────────────────────────

@router.post("/register", response_model=TokenResponse)
async def api_register(body: RegisterRequest, request: Request):
    """
    Register a new user account and return JWT tokens.
    """
    enforce_predefined_limit(request, "register")
    store = get_store()
    try:
        user = store.create_user(body.username, body.password)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"success": False, "data": None, "message": str(exc)}
        )

    user_id = int(user["id"])
    role = str(user.get("role") or "user").lower()
    session_version = max(1, int(user.get("session_version", 1) or 1))

    # Synchronize with Firebase
    from xiaozhi.services.firebase_service import sync_firebase_user
    fb_res = sync_firebase_user(body.username, password=body.password, is_register=True)
    if fb_res:
        try:
            store.link_firebase_account(user_id, fb_res["firebase_uid"], fb_res["firebase_email"])
        except Exception:
            pass

    tokens = create_token_pair(user_id, body.username, role, session_version)
    mcp_required = (role != "admin")
    mcp_connected = bool(is_mcp_connected(user_id))

    return TokenResponse(
        success=True,
        data={
            "user": {
                "id": user_id,
                "username": body.username,
                "role": role,
                "firebase_uid": fb_res.get("firebase_uid") if fb_res else None,
                "firebase_email": fb_res.get("firebase_email") if fb_res else None,
            },
            **tokens,
            "mcp_required": mcp_required,
            "mcp_connected": mcp_connected,
        },
        message="Registrasi berhasil."
    )


@router.post("/login", response_model=TokenResponse)
async def api_login(body: LoginRequest, request: Request):
    """
    Login with username and password.
    Returns JWT access and refresh tokens for mobile/API clients.
    """
    enforce_predefined_limit(request, "login")
    store = get_store()
    user_record = store.get_user_by_username(body.username)

    if not user_record or not verify_password(body.password, user_record.get("password_hash", "")):
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": "Username atau password salah."}
        )

    role = str(user_record.get("role") or "user").lower()
    user_id = int(user_record["id"])
    session_version = max(1, int(user_record.get("session_version", 1) or 1))

    # Synchronize with Firebase
    from xiaozhi.services.firebase_service import sync_firebase_user
    fb_res = sync_firebase_user(body.username, password=body.password, email=user_record.get("google_email"), is_register=False)
    if fb_res:
        try:
            store.link_firebase_account(user_id, fb_res["firebase_uid"], fb_res["firebase_email"])
        except Exception:
            pass

    tokens = create_token_pair(user_id, body.username, role, session_version)
    mcp_required = (role != "admin")
    mcp_connected = bool(is_mcp_connected(user_id))

    return TokenResponse(
        success=True,
        data={
            "user": {
                "id": user_id,
                "username": body.username,
                "role": role,
                "firebase_uid": fb_res.get("firebase_uid") if fb_res else user_record.get("firebase_uid"),
                "firebase_email": fb_res.get("firebase_email") if fb_res else user_record.get("firebase_email"),
            },
            **tokens,
            "mcp_required": mcp_required,
            "mcp_connected": mcp_connected,
        },
        message="Login berhasil."
    )


@router.post("/refresh", response_model=TokenResponse)
async def api_refresh(body: RefreshRequest):
    """
    Refresh access token using refresh token.
    Returns new access token.
    """
    store = get_store()
    user_info, error = validate_refresh_token(body.refresh_token)

    if error or not user_info:
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": error or "Refresh token tidak valid."}
        )

    user = store.get_user(user_info["user_id"])
    if not user:
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": "User tidak ditemukan."}
        )

    # Verify session version matches
    current_sv = max(1, int(user.get("session_version", 1) or 1))
    if current_sv != user_info.get("session_version", 1):
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": "Session telah kedaluwarsa. Silakan login ulang."}
        )

    role = str(user.get("role") or "user").lower()
    tokens = create_token_pair(user["id"], user["username"], role, current_sv)
    mcp_required = (role != "admin")
    mcp_connected = bool(is_mcp_connected(int(user["id"])))

    return TokenResponse(
        success=True,
        data={
            "user": {
                "id": user["id"],
                "username": user["username"],
                "role": role,
            },
            **tokens,
            "mcp_required": mcp_required,
            "mcp_connected": mcp_connected,
        },
        message="Token berhasil diperbarui."
    )


@router.get("/me", response_model=TokenResponse)
async def api_me(request: Request):
    """
    Get current authenticated user info.
    Requires Authorization: Bearer <token>
    """
    from xiaozhi.dependencies import get_current_user

    user = get_current_user(request)
    if not user:
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": "Tidak terotentikasi."}
        )

    role = str(user.get("role") or "user").lower()
    mcp_required = (role != "admin")
    mcp_connected = bool(is_mcp_connected(int(user["id"])))

    return TokenResponse(
        success=True,
        data={
            "user": {
                "id": user["id"],
                "username": user["username"],
                "role": role,
                "ui_theme": user.get("ui_theme", DEFAULT_UI_THEME),
                "google_id": user.get("google_id"),
                "google_email": user.get("google_email"),
                "registered_with_google": user.get("registered_with_google", False),
            },
            "mcp_required": mcp_required,
            "mcp_connected": mcp_connected,
        },
        message="OK"
    )


@router.post("/google", response_model=TokenResponse)
async def api_google_auth(body: GoogleAuthRequest, request: Request):
    """
    Authenticate, register, or link with Google ID token (for Android & Mobile clients).
    """
    enforce_predefined_limit(request, "login")
    token_str = body.id_token.strip()
    if not token_str:
        raise HTTPException(
            status_code=400,
            detail={"success": False, "data": None, "message": "ID token Google diperlukan."}
        )

    # Verify token with Google (support id_token, access_token, and auth code)
    google_id = None
    google_email = None
    google_name = None

    try:
        resp = requests.get(f"https://oauth2.googleapis.com/tokeninfo?id_token={token_str}", timeout=10)
        if resp.ok:
            payload = resp.json()
            google_id = payload.get("sub")
            google_email = (payload.get("email") or "").strip().lower()
            google_name = payload.get("name") or ""
        else:
            resp2 = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {token_str}"},
                timeout=10,
            )
            if resp2.ok:
                payload2 = resp2.json()
                google_id = str(payload2.get("id") or "")
                google_email = (payload2.get("email") or "").strip().lower()
                google_name = payload2.get("name") or ""
            else:
                # Try exchanging as authorization code
                if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
                    token_resp = requests.post(
                        "https://oauth2.googleapis.com/token",
                        data={
                            "code": token_str,
                            "client_id": GOOGLE_CLIENT_ID,
                            "client_secret": GOOGLE_CLIENT_SECRET,
                            "grant_type": "authorization_code",
                            "redirect_uri": "",
                        },
                        timeout=10,
                    )
                    if token_resp.ok:
                        tdata = token_resp.json()
                        act = tdata.get("access_token")
                        if act:
                            u_resp = requests.get(
                                "https://www.googleapis.com/oauth2/v2/userinfo",
                                headers={"Authorization": f"Bearer {act}"},
                                timeout=10,
                            )
                            if u_resp.ok:
                                u_info = u_resp.json()
                                google_id = str(u_info.get("id") or "")
                                google_email = (u_info.get("email") or "").strip().lower()
                                google_name = u_info.get("name") or ""
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail={"success": False, "data": None, "message": f"Gagal memverifikasi token Google: {exc}"}
        )

    if not google_id or not google_email:
        raise HTTPException(
            status_code=400,
            detail={"success": False, "data": None, "message": "Token Google tidak valid atau tidak memiliki email."}
        )

    store = get_store()
    action = body.action.strip().lower()
    user_record = store.get_user_by_google_id(google_id)

    # ── Action: LINK ──
    if action == "link":
        from xiaozhi.dependencies import get_current_user
        current_user = get_current_user(request)
        if not current_user:
            raise HTTPException(
                status_code=401,
                detail={"success": False, "data": None, "message": "Sesi login tidak valid untuk menautkan Google."}
            )
        try:
            store.link_google_account(current_user["id"], google_id, google_email)
            role = str(current_user.get("role") or "user").lower()
            return TokenResponse(
                success=True,
                data={
                    "user": {
                        "id": current_user["id"],
                        "username": current_user["username"],
                        "role": role,
                        "google_id": google_id,
                        "google_email": google_email,
                        "registered_with_google": current_user.get("registered_with_google", False),
                    },
                    "mcp_required": (role != "admin"),
                    "mcp_connected": bool(is_mcp_connected(current_user["id"])),
                },
                message=f"Akun Google ({google_email}) berhasil ditautkan!"
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"success": False, "data": None, "message": str(exc)}
            )

    # ── Action: REGISTER vs LOGIN ──
    if action == "register":
        if not user_record:
            from xiaozhi.routers.google_auth import generate_unique_username
            username = generate_unique_username(google_email, google_name, store)
            try:
                user_record = store.create_google_user(username, google_id, google_email)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail={"success": False, "data": None, "message": str(exc)}
                )
    else:  # action == "login"
        if not user_record:
            raise HTTPException(
                status_code=400,
                detail={
                    "success": False,
                    "data": None,
                    "message": f"Akun Google ({google_email}) belum terdaftar. Silakan lakukan pendaftaran terlebih dahulu."
                }
            )

    user_id = int(user_record["id"])
    role = str(user_record.get("role") or "user").lower()
    session_version = max(1, int(user_record.get("session_version", 1) or 1))

    # Synchronize with Firebase
    from xiaozhi.services.firebase_service import sync_firebase_user
    fb_res = sync_firebase_user(user_record["username"], email=google_email, display_name=google_name)
    if fb_res:
        try:
            store.link_firebase_account(user_id, fb_res["firebase_uid"], fb_res["firebase_email"])
        except Exception:
            pass

    tokens = create_token_pair(user_id, user_record["username"], role, session_version)
    mcp_required = (role != "admin")
    mcp_connected = bool(is_mcp_connected(user_id))

    return TokenResponse(
        success=True,
        data={
            "user": {
                "id": user_id,
                "username": user_record["username"],
                "role": role,
                "google_id": google_id,
                "google_email": google_email,
                "registered_with_google": bool(user_record.get("registered_with_google", False)),
                "firebase_uid": fb_res.get("firebase_uid") if fb_res else user_record.get("firebase_uid"),
                "firebase_email": fb_res.get("firebase_email") if fb_res else user_record.get("firebase_email"),
            },
            **tokens,
            "mcp_required": mcp_required,
            "mcp_connected": mcp_connected,
        },
        message="Autentikasi Google berhasil."
    )


@router.post("/google/unlink", response_model=TokenResponse)
async def api_google_unlink(request: Request):
    """
    Unlink Google account from current user.
    Cannot be unlinked if user was registered via Google.
    """
    from xiaozhi.dependencies import get_current_user

    user = get_current_user(request)
    if not user:
        raise HTTPException(
            status_code=401,
            detail={"success": False, "data": None, "message": "Tidak terotentikasi."}
        )

    store = get_store()
    try:
        store.unlink_google_account(user["id"])
        return TokenResponse(
            success=True,
            data={"user": {"id": user["id"], "username": user["username"], "google_id": None, "google_email": None, "registered_with_google": False}},
            message="Tautan akun Google berhasil diputuskan."
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"success": False, "data": None, "message": str(exc)}
        )
