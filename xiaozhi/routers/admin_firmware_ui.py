from xiaozhi.services.preset_approval_service import (
    list_granted_users as list_preset_granted_users,
    grant_access_direct as grant_preset_direct,
    revoke_access as revoke_preset_access,
    list_presets,
    save_or_update_preset,
    set_active_preset_version,
    delete_preset_version,
    generate_claim_code,
    list_claim_codes,
    delete_claim_code,
)
import logging
import secrets
from fastapi import APIRouter, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse

from xiaozhi.dependencies import render, require_admin, redirect_with_message, get_store, validate_csrf
from xiaozhi.core.security import verify_password
from xiaozhi.services.flasher_tutorial import (
    get_tutorial_video_id,
    parse_tutorial_video_url,
    tutorial_video_url,
)
from xiaozhi.services.clova_flasher_service import (
    FLASH_MODE_CLOVA_WEBUSB,
    infer_flash_mode,
    lookup_flasher_audit,
    record_flasher_audit,
    resolve_request_id,
    validate_clova_upload,
)
from typing import Optional

logger = logging.getLogger("xiaozhi.admin.firmware")
router = APIRouter(prefix="/admin/firmware", tags=["Admin Firmware & Clova OTA"])


@router.get("/approvals", response_class=HTMLResponse)
async def admin_approvals_page(request: Request):
    user = require_admin(request)
    preset_granted = list_preset_granted_users()
    presets = list_presets()
    claim_codes = list_claim_codes()
    tutorial_video_id = get_tutorial_video_id(get_store())
    try:
        import json as _json
        from xiaozhi.routers.clova import _load_clova_ota_latest
        from xiaozhi.services.clova_release_service import get_clova_release_bundle_info
        from xiaozhi.services.clova_yt_profiles import get_clova_yt_profiles
        clova_ota_latest = _load_clova_ota_latest()
        clova_release_info = get_clova_release_bundle_info()
        clova_yt_profiles = get_clova_yt_profiles()
        clova_yt_profiles_json = _json.dumps({"profiles": clova_yt_profiles.get("profiles", [])}, indent=2)
    except Exception:
        clova_ota_latest = {"available": False}
        clova_release_info = {"available": False}
        clova_yt_profiles = {"profiles": [], "storage_backend": "builtin_default"}
        clova_yt_profiles_json = "{\"profiles\": []}"
    return render(request, "admin/firmware_approvals.html", {
        "user": user,
        "page": "admin_firmware_approvals",
        "active_page": "admin_firmware_approvals",
        "preset_granted": preset_granted,
        "presets": presets,
        "claim_codes": claim_codes,
        "tutorial_video_url": tutorial_video_url(tutorial_video_id),
        "clova_ota_latest": clova_ota_latest,
        "clova_release_info": clova_release_info,
        "clova_yt_profiles": clova_yt_profiles,
        "clova_yt_profiles_json": clova_yt_profiles_json,
    })


@router.post("/tutorial-video")
async def admin_update_flasher_tutorial_video(
    request: Request,
    video_url: str = Form(""),
    csrf_token: str = Form(...),
):
    admin = require_admin(request)
    validate_csrf(request, csrf_token, admin)
    try:
        video_id = parse_tutorial_video_url(video_url)
        get_store().set_flasher_tutorial_video_id(video_id, admin)
    except ValueError as exc:
        return redirect_with_message("/admin/firmware/approvals", f"Gagal menyimpan video tutorial: {exc}")
    except Exception:
        request_id = getattr(request.state, "request_id", "")
        logger.exception("Failed to update Web Flasher tutorial request_id=%s", request_id)
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"Gagal menyimpan video tutorial. ID request: {request_id}",
        )

    logger.info(
        "Web Flasher tutorial updated by %s request_id=%s enabled=%s",
        admin.get("username", "admin"),
        getattr(request.state, "request_id", ""),
        bool(video_id),
    )
    message = "Video tutorial Web Flasher berhasil diperbarui." if video_id else "Video tutorial Web Flasher dinonaktifkan."
    return redirect_with_message("/admin/firmware/approvals", message)


@router.post("/preset-approvals/grant")
async def admin_grant_preset_action(
    request: Request,
    username: str = Form(...),
    preset_id: str = Form("esp32s3_cam"),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    store = get_store()
    raw_username = (username or "").strip()

    # Validasi keberadaan akun di database agar nama asal-asalan tidak bisa diberi akses
    try:
        target_user = store.get_user_by_username(raw_username)
    except Exception:
        target_user = None

    if not target_user:
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"Gagal: Pengguna '{raw_username}' tidak terdaftar di sistem. Akses hanya dapat diberikan ke akun resmi yang ada."
        )

    exact_username = target_user.get("username", raw_username)
    success = grant_preset_direct(exact_username, user, preset_id)
    if success:
        return redirect_with_message("/admin/firmware/approvals", f"Akses preset berhasil diberikan langsung ke '{exact_username}'.")
    return redirect_with_message("/admin/firmware/approvals", "Gagal memproses pemberian akses.")


@router.post("/preset-approvals/revoke")
async def admin_revoke_preset_action(
    request: Request,
    username: str = Form(...),
    preset_id: str = Form("esp32s3_cam"),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    success = revoke_preset_access(username, user, preset_id)
    if success:
        return redirect_with_message("/admin/firmware/approvals", f"Akses preset '{username}' berhasil dicabut.")
    return redirect_with_message("/admin/firmware/approvals", "Pengguna tidak ditemukan.")


@router.post("/presets/save")
async def admin_save_preset_action(
    request: Request,
    preset_id: str = Form(""),
    title: str = Form(""),
    chip: str = Form("ESP32-S3"),
    offset: str = Form("0x0"),
    flash_mode: str = Form(""),
    description: str = Form(""),
    changelog: str = Form(""),
    firmware_file: Optional[UploadFile] = File(None),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    req_id = resolve_request_id(request, prefix="req_adm")
    client_ip = request.client.host if request.client else ""
    file_bytes = None
    filename = None
    if firmware_file and firmware_file.filename:
        file_bytes = await firmware_file.read()
        filename = firmware_file.filename

    if not title and not preset_id:
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal: Judul preset atau ID wajib diisi.")

    resolved_mode = infer_flash_mode(preset_id or title, chip, flash_mode)
    if file_bytes and resolved_mode == FLASH_MODE_CLOVA_WEBUSB:
        try:
            validate_clova_upload(file_bytes, filename or "clova.bin")
        except ValueError as ve:
            record_flasher_audit(
                request_id=req_id,
                action="admin_upload_clova",
                status_code=400,
                preset_id=preset_id or title,
                user=user,
                ip=client_ip,
                error_code="INVALID_CLOVA_UPLOAD",
                detail=str(ve),
            )
            return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Validasi file Clova gagal: {ve}")

    try:
        updated_preset = save_or_update_preset(
            preset_id=preset_id or title,
            title=title or preset_id,
            chip=chip,
            offset=offset,
            description=description,
            file_bytes=file_bytes,
            filename=filename,
            admin_user=user,
            changelog=changelog,
            flash_mode=resolved_mode,
        )
        ver = updated_preset.get("active_version", "v001")
        record_flasher_audit(
            request_id=req_id,
            action="admin_save_preset",
            status_code=200,
            preset_id=str(updated_preset.get("id") or preset_id),
            version=ver,
            user=user,
            ip=client_ip,
            bytes_sent=len(file_bytes or b""),
            detail=f"mode={resolved_mode}",
        )
        msg = f"[{req_id}] Preset '{updated_preset.get('title')}' berhasil disimpan. Versi aktif: {ver}."
        if file_bytes:
            msg += " File firmware berhasil divalidasi, dienkripsi AES-GCM, dan diunggah ke Bucket Storage."
        return redirect_with_message("/admin/firmware/approvals", msg)
    except Exception as exc:
        logger.exception("[%s] Error saving preset firmware", req_id)
        record_flasher_audit(
            request_id=req_id,
            action="admin_save_preset",
            status_code=500,
            preset_id=preset_id or title,
            user=user,
            ip=client_ip,
            error_code="SAVE_PRESET_ERROR",
            detail=str(exc),
        )
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"Gagal menyimpan preset. ID request: {req_id}",
        )


@router.get("/request-log/{request_id}")
async def admin_lookup_flasher_request_log(request: Request, request_id: str):
    """Lookup structured flasher audit events by Request ID for admin diagnostics."""
    require_admin(request)
    trace_id = resolve_request_id(request, prefix="req_log")
    entries = lookup_flasher_audit(request_id)
    return JSONResponse(
        content={
            "success": True,
            "query_request_id": request_id,
            "count": len(entries),
            "entries": entries,
            "request_id": trace_id,
        },
        headers={"X-Request-ID": trace_id},
    )


@router.post("/presets/{preset_id}/set-active-version")
async def admin_set_active_version_action(
    request: Request,
    preset_id: str,
    version: str = Form(...),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    try:
        updated = set_active_preset_version(preset_id=preset_id, version=version, admin_user=user)
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"Versi aktif preset '{updated.get('title')}' berhasil diubah ke {version}."
        )
    except Exception as exc:
        logger.exception("Error changing active preset version")
        return redirect_with_message("/admin/firmware/approvals", f"Gagal mengubah versi aktif: {str(exc)}")


@router.post("/presets/{preset_id}/versions/{version}/delete")
async def admin_delete_preset_version_action(
    request: Request,
    preset_id: str,
    version: str,
    password: str = Form(...),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    if not password or len(password) > 128:
        return redirect_with_message("/admin/firmware/approvals", "Password admin wajib diisi dengan benar untuk menghapus versi.")

    try:
        admin_record = get_store().get_user_by_username(str(user.get("username") or ""))
        password_hash = str((admin_record or {}).get("password_hash") or "")
        if not password_hash or not verify_password(password, password_hash):
            return redirect_with_message("/admin/firmware/approvals", "Password admin salah. Versi tidak dihapus.")

        updated = delete_preset_version(preset_id, version, user)
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"Versi '{version}' dari preset '{updated.get('title', preset_id)}' berhasil dihapus.",
        )
    except ValueError as exc:
        return redirect_with_message("/admin/firmware/approvals", f"Gagal menghapus versi: {exc}")
    except Exception:
        logger.exception("Error deleting preset firmware version")
        return redirect_with_message("/admin/firmware/approvals", "Gagal menghapus versi karena terjadi kesalahan sistem.")


@router.post("/claim-codes/generate")
async def admin_generate_claim_code_action(
    request: Request,
    preset_id: str = Form("esp32s3_cam"),
    license_type: str = Form("firmware"),
    trial_plays_max: int = Form(25),
    note: str = Form(""),
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    req_id = f"req_gen_{secrets.token_hex(6)}"
    try:
        code_rec = generate_claim_code(
            preset_id=preset_id,
            note=note,
            admin_user=user,
            license_type=license_type,
            trial_plays_max=trial_plays_max,
        )
        if code_rec.get("license_type") == "trial_youtube":
            msg = f"[{req_id}] Kode trial YouTube ({code_rec.get('trial_plays_max')}x putar) '{code_rec['code']}' berhasil dibuat! Berikan kode ini ke pengguna."
        else:
            msg = f"[{req_id}] Kode lisensi firmware '{code_rec['code']}' berhasil dibuat! Berikan kode ini ke pembeli."
        return redirect_with_message("/admin/firmware/approvals", msg)
    except Exception as exc:
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal membuat kode: {str(exc)}")


@router.post("/claim-codes/{code_id}/delete")
async def admin_delete_claim_code_action(
    request: Request,
    code_id: str,
    csrf_token: str = Form(...),
):
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    success = delete_claim_code(code_id, user)
    if success:
        return redirect_with_message("/admin/firmware/approvals", "Kode lisensi berhasil dihapus.")
    return redirect_with_message("/admin/firmware/approvals", "Kode tidak ditemukan atau sudah pernah diklaim.")


@router.post("/clova/ota-upload")
async def admin_clova_ota_upload_action(
    request: Request,
    version: str = Form(...),
    component: str = Form("clova-agent"),
    notes: str = Form(""),
    ota_file: UploadFile = File(...),
    csrf_token: str = Form(...),
):
    """Upload ARM64 ELF OTA binary specifically for Clova ON+ -> S3_BUCKET_PRIVATE/clova_ota/ + /clova."""
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    req_id = resolve_request_id(request, prefix="req_clova_ota")
    client_ip = request.client.host if request.client else ""
    try:
        from xiaozhi.services.clova_release_service import save_clova_ota_release
        file_bytes = await ota_file.read()
        manifest = save_clova_ota_release(
            component=component,
            version=version,
            notes=notes,
            file_bytes=file_bytes,
            admin_user=user,
            request_id=req_id,
        )
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_ota",
            status_code=200,
            preset_id="clova_on_plus",
            version=manifest["version"],
            user=user,
            ip=client_ip,
            bytes_sent=manifest["size_bytes"],
            detail=f"component={manifest['component']} backend={manifest['storage_backend']}",
        )
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"[{req_id}] OTA Clova v{manifest['version']} ({manifest['component']}) berhasil diterbitkan & langsung sinkron ke halaman /clova (SHA-256: {manifest['sha256'][:12]}...).",
        )
    except ValueError as ve:
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_ota",
            status_code=400,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="INVALID_CLOVA_OTA",
            detail=str(ve),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal upload OTA Clova: {ve}")
    except Exception as exc:
        logger.exception("[%s] Error uploading Clova OTA", req_id)
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_ota",
            status_code=500,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="CLOVA_OTA_UPLOAD_ERROR",
            detail=str(exc),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal menyimpan OTA Clova.")


@router.post("/clova/release-upload")
async def admin_clova_release_upload_action(
    request: Request,
    version: str = Form(...),
    notes: str = Form(""),
    release_zip: UploadFile = File(...),
    csrf_token: str = Form(...),
):
    """Upload Clova-Xiaozhi-Simple-Release ZIP specifically for Web Flasher Step 3 (clova_on_plus ONLY)."""
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    req_id = resolve_request_id(request, prefix="req_clova_rel")
    client_ip = request.client.host if request.client else ""
    try:
        from xiaozhi.services.clova_release_service import save_clova_release_bundle
        file_bytes = await release_zip.read()
        manifest = save_clova_release_bundle(
            version=version,
            notes=notes,
            filename=release_zip.filename or f"Clova-Xiaozhi-Simple-Release-v{version}.zip",
            file_bytes=file_bytes,
            admin_user=user,
            request_id=req_id,
        )
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_release_zip",
            status_code=200,
            preset_id="clova_on_plus",
            version=manifest["version"],
            user=user,
            ip=client_ip,
            bytes_sent=manifest["size_bytes"],
            detail=f"backend={manifest['storage_backend']}",
        )
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"[{req_id}] Paket ZIP Clova v{manifest['version']} ({manifest['size_bytes'] / (1024 * 1024):.1f} MB) berhasil diunggah ke {manifest['storage_backend']} untuk Web Flasher Step 3.",
        )
    except ValueError as ve:
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_release_zip",
            status_code=400,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="INVALID_CLOVA_RELEASE_ZIP",
            detail=str(ve),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal upload paket ZIP Clova: {ve}")
    except Exception as exc:
        logger.exception("[%s] Error uploading Clova Release ZIP", req_id)
        record_flasher_audit(
            request_id=req_id,
            action="admin_upload_clova_release_zip",
            status_code=500,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="CLOVA_RELEASE_UPLOAD_ERROR",
            detail=str(exc),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal mengunggah paket ZIP Clova.")


@router.post("/clova/yt-profiles")
async def admin_clova_yt_profiles_save_action(
    request: Request,
    profiles_json: str = Form(...),
    csrf_token: str = Form(...),
):
    """Update Clova ON+ Direct YouTube InnerTube Remote Config profiles without OTA rebuild."""
    user = require_admin(request)
    validate_csrf(request, csrf_token, user)
    req_id = resolve_request_id(request, prefix="req_clova_ytp")
    client_ip = request.client.host if request.client else ""
    try:
        from xiaozhi.services.clova_yt_profiles import save_clova_yt_profiles
        saved = save_clova_yt_profiles(profiles_json, admin_user=user, request_id=req_id)
        names = ", ".join(p["name"] for p in saved.get("profiles", []))
        record_flasher_audit(
            request_id=req_id,
            action="admin_update_clova_yt_profiles",
            status_code=200,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            detail=f"profiles={names} backend={saved.get('storage_backend')}",
        )
        return redirect_with_message(
            "/admin/firmware/approvals",
            f"[{req_id}] Remote Config profil YouTube Direct Clova disimpan ({len(saved['profiles'])} profil: {names}) ke {saved['storage_backend']}. Speaker Clova akan otomatis memuat profil baru tanpa OTA.",
        )
    except ValueError as ve:
        record_flasher_audit(
            request_id=req_id,
            action="admin_update_clova_yt_profiles",
            status_code=400,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="INVALID_CLOVA_YT_PROFILES",
            detail=str(ve),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal menyimpan profil YouTube Clova: {ve}")
    except Exception as exc:
        logger.exception("[%s] Error saving Clova YT profiles", req_id)
        record_flasher_audit(
            request_id=req_id,
            action="admin_update_clova_yt_profiles",
            status_code=500,
            preset_id="clova_on_plus",
            user=user,
            ip=client_ip,
            error_code="CLOVA_YT_PROFILES_ERROR",
            detail=str(exc),
        )
        return redirect_with_message("/admin/firmware/approvals", f"[{req_id}] Gagal menyimpan Remote Config profil YouTube Clova.")
