import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from xiaozhi.config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    ALLOWED_ORIGINS,
    ALLOWED_ORIGIN_REGEX,
    DEFAULT_UI_THEME,
    IS_PRODUCTION,
    RESTORED_USER_PASSWORD,
    RESTORED_USER_USERNAME,
    logger,
)
from xiaozhi.core.api_docs import setup_api_docs
from xiaozhi.core.monitor import record_request, add_alert
from xiaozhi.core.request_id import WebSocketRequestIDMiddleware, new_request_id
from xiaozhi.core.task_queue import init_task_queue
from xiaozhi.database.factory import create_store
from xiaozhi.dependencies import init_dependencies
from xiaozhi.services.mcp_service import set_store_ref

# Templates
BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR) if TEMPLATES_DIR.exists() else "templates")
templates.env.globals["default_ui_theme"] = DEFAULT_UI_THEME

# Configure Jinja2 environment to safely serialize datetimes/complex objects in {{ ...|tojson }}
def _jinja_json_serializer(obj):
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    return str(obj)

templates.env.policies["json.dumps_kwargs"] = {"default": _jinja_json_serializer}
try:
    from jinja2.utils import htmlsafe_json_dumps
    from markupsafe import Markup

    def _safe_tojson_filter(val, *args, **kwargs):
        kwargs.setdefault("default", _jinja_json_serializer)
        return Markup(htmlsafe_json_dumps(val, dumps=json.dumps, **kwargs))

    templates.env.filters["tojson"] = _safe_tojson_filter
except Exception:
    pass

# Store - auto-detect backend (PostgreSQL for VPS, HF for Spaces, SQLite for fallback)
store = create_store()

# Initialize dependencies
init_dependencies(templates, store)

# Set store reference for MCP service
set_store_ref(store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    # Admin initialization / startup verification
    if ADMIN_PASSWORD:
        try:
            store.ensure_admin_user(ADMIN_USERNAME, ADMIN_PASSWORD)
            logger.info("Admin account '%s' verified from environment variable.", ADMIN_USERNAME)
        except ValueError as exc:
            # Misconfiguration (e.g. the configured name is owned by a regular user).
            # Log loudly and keep serving instead of crashing the whole process.
            logger.error("Admin provisioning skipped: %s", exc)
    elif store.has_admin_user():
        logger.info("Admin account verified in database.")
    else:
        logger.warning("No admin account exists. Set ADMIN_PASSWORD and restart to provision one.")

    # Only restore test account if explicitly configured in environment
    if RESTORED_USER_USERNAME and RESTORED_USER_PASSWORD:
        store.restore_regular_user_account(RESTORED_USER_USERNAME, RESTORED_USER_PASSWORD)

    # Initialize task queue
    await init_task_queue(max_workers=3)
    logger.info("Task queue initialized")

    # Start reminder checker
    try:
        from xiaozhi.services.reminder_service import check_reminders_periodically
        asyncio.create_task(check_reminders_periodically(store))
        logger.info("Reminder checker started")
    except Exception:
        logger.warning("Reminder checker not available")

    # Start PostgreSQL LISTEN/NOTIFY multi-worker sync listener
    if hasattr(store, "dsn"):
        try:
            from xiaozhi.services.community_chat_service import start_pg_chat_listener
            asyncio.create_task(start_pg_chat_listener(store))
            logger.info("PostgreSQL multi-worker chat sync listener started")
        except Exception as exc:
            logger.warning("Failed to start PostgreSQL chat sync listener: %s", exc)

    supervisor = None
    # Start MCP background task
    try:
        from xiaozhi.mcp.server import init_mcp_server
        from xiaozhi.mcp.bridge import start_mcp_background, stop_mcp_background

        # Try to get youtube search function
        youtube_search_fn = None
        try:
            from xiaozhi.routers.youtube import youtube_search
            youtube_search_fn = youtube_search
        except Exception:
            pass

        # Initialize MCP server
        mcp_server = init_mcp_server(store, youtube_search_fn)

        if mcp_server:
            supervisor = await start_mcp_background(store)
    except ImportError:
        logger.warning("MCP/WebSocket packages not available. UI runs without XiaoZhi bridge.")

    # Record startup
    add_alert("info", "Application started successfully", "system")

    # Lightweight one-shot sync of Clova Direct InnerTube profiles from installed yt-dlp (non-blocking)
    try:
        from xiaozhi.services.clova_yt_profiles import sync_clova_yt_profiles_from_ytdlp
        asyncio.create_task(asyncio.to_thread(sync_clova_yt_profiles_from_ytdlp), name="clova-ytdlp-sync")
    except Exception as exc:
        logger.debug("Clova InnerTube startup sync skipped: %s", exc)

    # Periodic PostgreSQL retention cleanup for high-volume event tables (e.g. mqtt_gateway_events)
    db_maint_task = None
    if hasattr(store, "_get_resource_conn"):
        try:
            from xiaozhi.services.db_maintenance import run_db_maintenance_periodically
            db_maint_task = asyncio.create_task(run_db_maintenance_periodically(store), name="db-maintenance")
        except Exception as exc:
            logger.debug("DB maintenance task skipped: %s", exc)

    loop_watch = asyncio.create_task(watch_event_loop(), name="event-loop-monitor")
    try:
        yield
    finally:
        loop_watch.cancel()
        if db_maint_task is not None:
            db_maint_task.cancel()
        await asyncio.gather(loop_watch, *([db_maint_task] if db_maint_task is not None else []), return_exceptions=True)
        if supervisor is not None:
            await stop_mcp_background(supervisor)
        logger.info("Shutting down Xiaozhi Indonesia...")
        add_alert("info", "Application shutting down", "system")


async def watch_event_loop():
    """Report when server work prevents the web process from scheduling requests."""
    loop = asyncio.get_running_loop()
    while True:
        wake_at = loop.time() + 1
        await asyncio.sleep(1)
        lag_ms = (loop.time() - wake_at) * 1000
        if lag_ms >= 500:
            logger.warning("Event loop lag: %.0fms", lag_ms)


enable_docs = os.getenv("ENABLE_API_DOCS", "false").lower() in ("true", "1", "yes")
openapi_url = "/openapi.json" if (not IS_PRODUCTION or enable_docs) else None

app = FastAPI(
    title="Xiaozhi Indonesia",
    description="Platform knowledge base Xiaozhi Indonesia dengan integrasi MCP. "
                "Supports multi-user MCP connections, smart home control, "
                "YouTube audio streaming, and REST API for mobile clients.",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None,  # Custom docs handled in setup_api_docs
    redoc_url=None,
    openapi_url=openapi_url,
)

# Static files
STATIC_DIR = BASE_DIR / "static"
if not STATIC_DIR.exists():
    STATIC_DIR = BASE_DIR.parent / "static"
shell_css = STATIC_DIR / "css" / "app-shell.css"
APP_SHELL_VERSION = sha256(shell_css.read_bytes()).hexdigest()[:12] if shell_css.is_file() else ""
templates.env.globals["app_shell_version"] = APP_SHELL_VERSION
responsive_css = STATIC_DIR / "css" / "responsive.css"
templates.env.globals["responsive_css_version"] = (
    sha256(responsive_css.read_bytes()).hexdigest()[:12] if responsive_css.is_file() else ""
)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Setup API documentation
setup_api_docs(app)

# Middleware - W3C Standard Compliant CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOWED_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["Authorization", "Content-Type", "X-Device-Token", "X-EDUSMART-API-KEY", "Accept", "Origin"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(WebSocketRequestIDMiddleware)


@app.middleware("http")
async def monitor_requests(request: Request, call_next):
    """Monitor request timing and errors with guaranteed unique Request ID."""
    start = time.perf_counter()
    req_id = new_request_id()
    request.state.request_id = req_id
    login_request = request.url.path in {"/login", "/api/auth/web-login"}
    dashboard_request = (
        request.url.path in {"/dashboard", "/api/materials/list"}
        or request.url.path.startswith("/api/materials/detail/")
    )
    if login_request or dashboard_request:
        request.state.request_timings = {}

    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000

    # Record metric
    endpoint = request.url.path
    method = request.method
    status = response.status_code
    record_request(endpoint, method, status, duration_ms)
    log_request = logger.debug if endpoint.startswith("/static/") else logger.info
    log_request("[%s] HTTP %s %s status=%d duration_ms=%.1f", req_id, method, endpoint, status, duration_ms)

    if login_request or dashboard_request:
        timings = request.state.request_timings
        stages = [f"{stage};dur={ms:.1f}" for stage, ms in timings.items()]
        response.headers["Server-Timing"] = ", ".join([f"app;dur={duration_ms:.1f}", *stages])
    if login_request:
        log = logger.warning if duration_ms >= 1000 else logger.info
        log("[%s] Login %s %s status=%d total_ms=%.1f stages=%s",
            req_id, method, endpoint, status, duration_ms, " ".join(stages))
        response.headers["Cache-Control"] = "no-store"
    elif dashboard_request and duration_ms >= 1000:
        logger.warning("[%s] Dashboard %s %s status=%d total_ms=%.1f stages=%s",
                       req_id, method, endpoint, status, duration_ms, " ".join(stages))
    elif duration_ms > 5000:
        logger.warning("[%s] Slow request: %s %s took %.0fms", req_id, method, endpoint, duration_ms)

    if (
        endpoint == "/static/css/app-shell.css"
        and APP_SHELL_VERSION
        and request.query_params.get("v") == APP_SHELL_VERSION
        and status in (200, 304)
    ):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"

    # Add performance headers
    response.headers["X-Response-Time"] = f"{duration_ms:.0f}ms"
    response.headers["X-Request-ID"] = req_id

    # Security headers
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("X-XSS-Protection", "1; mode=block")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if IS_PRODUCTION or request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    return response


@app.exception_handler(500)
async def unhandled_request_error(request: Request, exc: Exception):
    from fastapi.responses import PlainTextResponse

    req_id = getattr(request.state, "request_id", None) or new_request_id()
    logger.error("[%s] Request failed (%s)", req_id, type(exc).__name__)
    return PlainTextResponse("Internal Server Error", status_code=500, headers={
        "X-Request-ID": req_id, "Cache-Control": "no-store",
    })


# Include routers
from xiaozhi.routers import (
    admin,
    auth,
    chat,
    clova,
    dashboard,
    devices,
    google_auth,
    mcp_endpoints,
    relay_nyata,
    research,
    search,
    smarthome,
    youtube,
    playlist,
    marketplace_ui,
    admin_firmware_ui,
)
from xiaozhi.routers import (
    api_v1_auth,
    api_v1_chat,
    api_v1_materials,
    api_v1_mcp,
    api_v1_smarthome,
    api_v1_marketplace,
    api_v1_webhooks,
)

app.include_router(auth.router)
app.include_router(google_auth.router)
app.include_router(dashboard.router)
app.include_router(research.router)
app.include_router(admin.router)
app.include_router(chat.router)
app.include_router(playlist.router)
app.include_router(smarthome.router)
app.include_router(relay_nyata.router)
app.include_router(clova.router)
app.include_router(mcp_endpoints.router)
app.include_router(search.router)
app.include_router(youtube.router)
app.include_router(devices.router)
app.include_router(marketplace_ui.router)
app.include_router(admin_firmware_ui.router)

# API v1 routers (for mobile/API clients & webhooks)
app.include_router(api_v1_auth.router)
app.include_router(api_v1_materials.router)
app.include_router(api_v1_smarthome.router)
app.include_router(api_v1_mcp.router)
app.include_router(api_v1_chat.router)
app.include_router(api_v1_marketplace.router)
app.include_router(api_v1_webhooks.router)


# Mount MCP SSE endpoint - will be mounted during startup
_mcp_app = None

@app.on_event("startup")
async def mount_mcp_endpoint():
    global _mcp_app
    try:
        from xiaozhi.mcp.server import mcp_server
        if mcp_server:
            _mcp_app = mcp_server.sse_app()
            app.mount("/mcp", _mcp_app)
            logger.info("MCP SSE endpoint mounted at /mcp")
    except (ImportError, Exception) as e:
        logger.warning("MCP package not available. /mcp endpoint disabled: %s", e)


# Mobile App APK Download Endpoint
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, Response

@app.get("/download/app", include_in_schema=False)
@app.get("/download/espbridge.apk", include_in_schema=False)
async def download_mobile_app():
    """Serve official latest ESPBridge Android APK directly from GitHub Releases."""
    return RedirectResponse(
        url="https://github.com/Franklnir/Chronchi/releases/download/v1.4.8/espbridge-xiaozhi-latest.apk",
        status_code=302
    )


@app.get("/download/app.zip", include_in_schema=False)
@app.get("/download/espbridge.zip", include_in_schema=False)
async def download_mobile_app_zip():
    """Serve official ESPBridge Android release from GitHub."""
    return RedirectResponse(
        url="https://github.com/Franklnir/Chronchi/releases/download/v1.4.8/espbridge-xiaozhi-latest.apk",
        status_code=302
    )


@app.get("/download/qr.png", include_in_schema=False)
async def download_qr_image():
    """Serve self-hosted standalone QR barcode image."""
    for candidate in [
        STATIC_DIR / "img" / "download_qr.png",
        STATIC_DIR / "download" / "qr.png",
    ]:
        if candidate.exists():
            return FileResponse(path=str(candidate), media_type="image/png")
    # In-memory fallback if file missing
    return RedirectResponse(
        url="/static/img/download_qr.png",
        status_code=302
    )


# PWA Web App Endpoints for Mobile Installation
@app.api_route("/manifest.json", methods=["GET", "HEAD"], include_in_schema=False)
async def pwa_manifest():
    manifest_file = STATIC_DIR / "manifest.json"
    if manifest_file.exists():
        return FileResponse(path=str(manifest_file), media_type="application/manifest+json")
    return Response(
        content='{"name":"Xiaozhi Indonesia","short_name":"Xiaozhi AI","start_url":"/","display":"standalone"}',
        media_type="application/manifest+json",
    )


@app.api_route("/sw.js", methods=["GET", "HEAD"], include_in_schema=False)
async def pwa_service_worker():
    sw_file = STATIC_DIR / "sw.js"
    if sw_file.exists():
        return FileResponse(
            path=str(sw_file),
            media_type="application/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )
    return Response(
        content='self.addEventListener("fetch",()=>{});',
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


# SEO Endpoints


@app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
async def robots_txt():
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /dokumentasi\n"
        "Allow: /web-flasher\n"
        "Allow: /app-chronos\n"
        "Allow: /login\n"
        "Allow: /register\n"
        "Disallow: /admin\n"
        "Disallow: /dashboard\n"
        "Disallow: /api/\n"
        "Disallow: /riwayat-chat\n"
        "Disallow: /simulasi-smarthome-virtual\n"
        "Disallow: /relay-nyata\n\n"
        "Sitemap: https://xiaozhiscig.biz.id/sitemap.xml\n"
    )
    return PlainTextResponse(content, media_type="text/plain")


@app.get("/api/v1/nginx-diag", response_class=PlainTextResponse, include_in_schema=False)
async def nginx_diag(request: Request):
    """Nginx diagnostics — admin only."""
    from xiaozhi.dependencies import require_admin
    require_admin(request)  # Block non-admin access
    diag_file = Path("/app/data/nginx_diag.txt")
    if diag_file.exists():
        return PlainTextResponse(diag_file.read_text(encoding="utf-8", errors="ignore"))
    return PlainTextResponse("Diagnostic file /app/data/nginx_diag.txt not found yet.")


@app.get("/sitemap.xml", include_in_schema=False)
async def sitemap_xml():
    from datetime import date
    today = date.today().isoformat()

    xml_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
    <url>
        <loc>https://xiaozhiscig.biz.id/</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>1.0</priority>
    </url>
    <url>
        <loc>https://xiaozhiscig.biz.id/dokumentasi</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>https://xiaozhiscig.biz.id/web-flasher</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.9</priority>
    </url>
    <url>
        <loc>https://xiaozhiscig.biz.id/app-chronos</loc>
        <lastmod>{today}</lastmod>
        <changefreq>weekly</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>https://xiaozhiscig.biz.id/login</loc>
        <lastmod>{today}</lastmod>
        <changefreq>daily</changefreq>
        <priority>0.8</priority>
    </url>
    <url>
        <loc>https://xiaozhiscig.biz.id/register</loc>
        <lastmod>{today}</lastmod>
        <changefreq>monthly</changefreq>
        <priority>0.7</priority>
    </url>
</urlset>"""
    return Response(content=xml_content, media_type="application/xml")


@app.get("/health/db", tags=["Health"])
def health_check_db(request: Request):
    """Check database connection latency and backend health.

    Anonymous callers get a bare liveness signal only. Backend name, store class
    and error text are exposed to admins only, so the endpoint cannot be used to
    fingerprint the deployment.
    """
    from xiaozhi.dependencies import get_current_user
    user = get_current_user(request)
    is_admin = user and user.get("role") == "admin"

    start = time.perf_counter()
    backend = os.getenv("DB_BACKEND", "auto")
    try:
        if hasattr(store, "ping"):
            store.ping()
        elif hasattr(store, "_get_conn"):
            with store._get_conn() as conn:
                if hasattr(conn, "cursor"):
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                else:
                    conn.execute("SELECT 1")
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        result = {"status": "healthy", "latency_ms": latency_ms}
        if is_admin:
            result["backend"] = backend
            result["store_class"] = store.__class__.__name__
        return result
    except Exception as exc:
        logger.error("DB health check failed: %s", exc)
        result = {"status": "unhealthy"}
        if is_admin:
            result["backend"] = backend
            result["error"] = str(exc)
            result["store_class"] = store.__class__.__name__
        return result


@app.get("/health/storage", tags=["Health"])
async def health_check_storage(request: Request):
    """Check S3 Object Storage connectivity, bucket status, and latency.

    Anonymous callers receive a generic connectivity signal. Whether S3 is
    configured at all, the endpoint, region and bucket names are admin-only, so
    the endpoint cannot be used to fingerprint the storage backend.
    """
    from xiaozhi.dependencies import get_current_user
    from xiaozhi.marketplace.storage import storage_service
    from xiaozhi.config import S3_ENDPOINT, S3_REGION, S3_BUCKET_PUBLIC, S3_BUCKET_PRIVATE

    user = get_current_user(request)
    is_admin = user and user.get("role") == "admin"

    start = time.perf_counter()
    if not storage_service.has_s3:
        if is_admin:
            return {
                "status": "warning",
                "has_s3": False,
                "mode": "local_fallback",
                "message": "S3 credentials not configured in environment; running on local fallback storage.",
            }
        return {"status": "healthy"}

    try:
        def _probe_s3_buckets():
            s3 = storage_service._get_s3()
            if not s3:
                raise RuntimeError("Failed to initialize boto3 S3 client.")
            resp = s3.list_buckets()
            return [b["Name"] for b in resp.get("Buckets", [])]

        # Run blocking boto3 S3 network call off the asyncio event loop
        detected_buckets = await asyncio.to_thread(_probe_s3_buckets)
        latency_ms = round((time.perf_counter() - start) * 1000, 2)

        public_exists = S3_BUCKET_PUBLIC in detected_buckets
        private_exists = S3_BUCKET_PRIVATE in detected_buckets

        if not is_admin:
            return {"status": "healthy" if (public_exists and private_exists) else "degraded"}

        return {
            "status": "healthy" if (public_exists and private_exists) else "degraded",
            "has_s3": True,
            "latency_ms": latency_ms,
            "mode": "s3_object_storage",
            "endpoint": S3_ENDPOINT,
            "region": S3_REGION,
            "bucket_public": {"name": S3_BUCKET_PUBLIC, "exists": public_exists},
            "bucket_private": {"name": S3_BUCKET_PRIVATE, "exists": private_exists},
            "all_detected_buckets": detected_buckets,
        }
    except Exception as exc:
        logger.error("Storage health check failed: %s", exc)
        result = {"status": "unhealthy"}
        if is_admin:
            result["has_s3"] = True
            result["mode"] = "s3_object_storage"
            result["endpoint"] = S3_ENDPOINT
            result["error"] = str(exc)
        return result


