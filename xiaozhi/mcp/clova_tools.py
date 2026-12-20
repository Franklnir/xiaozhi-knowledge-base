"""Clova ON+ smart speaker MCP tools (backed by gateway-go internal API)."""

import json
import logging
import os
import urllib.error
import urllib.request

from xiaozhi.mcp.context import mcp_active_owner_ctx

logger = logging.getLogger("xiaozhi.mcp.clova")


def _gateway_base_url() -> str:
    return (
        os.getenv("GATEWAY_INTERNAL_URL")
        or os.getenv("GO_GATEWAY_URL")
        or "http://gateway:8080"
    ).rstrip("/")


def _internal_headers(request_id: str = "") -> dict:
    key = os.getenv("GATEWAY_INTERNAL_KEY") or os.getenv("APP_SECRET_KEY") or ""
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["X-Internal-Key"] = key
    if request_id:
        headers["X-Request-ID"] = request_id
    return headers


def _gateway_get_clova_status(owner_id: int, request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/status?owner_id={int(owner_id)}"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_get_clova_logs(owner_id: int, mac: str = "", request_id: str = "") -> dict:
    q = f"owner_id={int(owner_id)}"
    if mac:
        q += f"&mac={urllib.request.quote(mac)}"
    url = f"{_gateway_base_url()}/api/internal/clova/logs?{q}"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_send_clova_payload(owner_id: int, payload: dict, request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/command"
    body_obj = dict(payload)
    body_obj["owner_id"] = int(owner_id)
    body = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_send_clova_command(owner_id: int, action: str, confirmed: bool, mac: str = "", request_id: str = "") -> dict:
    return _gateway_send_clova_payload(
        owner_id,
        {"mac": mac or "", "action": action, "confirmed": bool(confirmed)},
        request_id=request_id,
    )


def _gateway_get_clova_unclaimed(request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/unclaimed"
    req = urllib.request.Request(url, headers=_internal_headers(request_id), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_claim_clova(owner_id: int, confirmed: bool, mac: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/claim"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "confirmed": bool(confirmed),
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_disconnect_clova(owner_id: int, mac: str = "", token_hash: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/disconnect"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "token_hash": token_hash or "",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def register_clova_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def clova_device(action: str = "info", confirmed: bool = False) -> dict:
        """Clova ON+: info (IP/URL), claim (ikat MAC baru), reset_wifi (tanya dulu)."""
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada akun XiaoZhi aktif."}
        act = (action or "info").strip().lower()
        if act == "claim":
            return _handle_claim_clova(owner_id, confirmed, record_mcp_tool_history)
        if act == "reset_wifi":
            return _handle_reset_clova(owner_id, confirmed, record_mcp_tool_history)
        return _handle_info_clova(owner_id, record_mcp_tool_history)


def _handle_info_clova(owner_id: int, record_mcp_tool_history) -> dict:
    try:
        data = _gateway_get_clova_status(owner_id)
        devices = data.get("devices") or []
        if not devices:
            resp = {
                "success": False,
                "connected": False,
                "message": (
                    "Speaker Clova ON+ belum terhubung ke server xiaozhiscig.biz.id. "
                    "Pastikan Clova online dan Cloud Server URL di dashboard Clova sudah mengarah ke xiaozhiscig.biz.id."
                ),
            }
            record_mcp_tool_history(owner_id, "clova_device", "info", {}, resp)
            return resp

        dev = devices[0]
        lan_ip = dev.get("lan_ip") or ""
        ssid = dev.get("ssid") or "-"
        dash = dev.get("dashboard_url") or (f"http://{lan_ip}/" if lan_ip else "")
        hostname = dev.get("hostname") or "clova.local"
        msg = (
            f"Speaker Clova ON+ terhubung ke Wi-Fi {ssid}. "
            f"IP DHCP terbaru: {lan_ip or 'belum dilaporkan'}. "
            f"Alamat dashboard terpadu: {dash or 'http://clova.local/'} (atau http://{hostname}/)."
        )
        resp = {
            "success": True,
            "connected": True,
            "mac": dev.get("mac", ""),
            "lan_ip": lan_ip,
            "ssid": ssid,
            "dashboard_url": dash,
            "hostname": hostname,
            "message": msg,
            "instructions": "Ucapkan alamat IP DHCP terbaru dan URL dashboard tersebut dengan jelas kepada pengguna.",
        }
        record_mcp_tool_history(owner_id, "clova_device", "info", {}, resp)
        return resp
    except Exception as exc:
        logger.warning("clova_device(info) failed for owner=%s: %s", owner_id, exc)
        return {"success": False, "message": "Gagal mengambil status Clova ON+ dari gateway."}


def _handle_reset_clova(owner_id: int, confirmed: bool, record_mcp_tool_history) -> dict:
    if not confirmed:
        resp = {
            "success": False,
            "needs_confirmation": True,
            "message": (
                "Wi-Fi belum dihapus. Tanyakan dulu ke pengguna: "
                "'Apakah kamu yakin ingin menghapus Wi-Fi dan masuk ke mode konfigurasi hotspot?' "
                "Tunggu persetujuan pengguna sebelum memanggil ulang clova_device dengan action='reset_wifi', confirmed=true."
            ),
        }
        record_mcp_tool_history(owner_id, "clova_device", "reset_wifi", {"confirmed": False}, resp)
        return resp
    try:
        res = _gateway_send_clova_command(owner_id, "reset_wifi", confirmed=True)
        resp = {
            "success": bool(res.get("success")),
            "mac": res.get("mac", ""),
            "message": (
                "Konfirmasi diterima. Perintah reset Wi-Fi sudah dikirim ke speaker Clova ON+. "
                "Dalam beberapa detik speaker akan masuk ke hotspot Clova-Xiaozhi-Setup (tanpa password, lampu ungu). "
                "Sambungkan HP atau laptop ke hotspot tersebut lalu buka http://192.168.4.1."
            ),
        }
        record_mcp_tool_history(owner_id, "clova_device", "reset_wifi", {"confirmed": True}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server xiaozhiscig.biz.id."}
        logger.warning("clova_device(reset_wifi) HTTP %s: %s", exc.code, exc)
        return {"success": False, "message": "Gagal mengirim perintah reset Wi-Fi ke Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(reset_wifi) failed: %s", exc)
        return {"success": False, "message": "Gagal menghubungi gateway untuk reset Wi-Fi Clova ON+."}


def _handle_claim_clova(owner_id: int, confirmed: bool, record_mcp_tool_history) -> dict:
    if not confirmed:
        try:
            data = _gateway_get_clova_unclaimed()
            devices = data.get("devices") or []
            if not devices:
                return {
                    "success": False,
                    "message": "Tidak ada speaker Clova ON+ baru yang sedang online menunggu diklaim di xiaozhiscig.biz.id.",
                }
            if len(devices) > 1:
                return {
                    "success": False,
                    "ambiguous": True,
                    "count": len(devices),
                    "message": (
                        f"Ada {len(devices)} speaker Clova ON+ baru online bersamaan. "
                        "Silakan pilih dan tautkan lewat dashboard web xiaozhiscig.biz.id agar tidak salah speaker."
                    ),
                }
            mac = devices[0].get("mac", "")
            return {
                "success": False,
                "needs_confirmation": True,
                "mac": mac,
                "message": (
                    f"Ditemukan Clova ON+ baru (MAC: {mac}). "
                    "Tanyakan dulu ke pengguna: 'Mau sambungkan speaker Clova ini ke akun Anda?' "
                    "Setelah disetujui, panggil ulang clova_device dengan action='claim' dan confirmed=true."
                ),
            }
        except Exception as exc:
            logger.warning("clova_device(claim) check failed: %s", exc)
            return {"success": False, "message": "Gagal mengecek perangkat Clova ON+ baru di gateway."}
    try:
        res = _gateway_claim_clova(owner_id, confirmed=True)
        mac = res.get("mac", "")
        resp = {
            "success": bool(res.get("success")),
            "mac": mac,
            "lan_ip": res.get("lan_ip", ""),
            "ssid": res.get("ssid", ""),
            "message": f"Speaker Clova ON+ ({mac}) berhasil disambungkan ke akun Anda.",
        }
        record_mcp_tool_history(owner_id, "clova_device", "claim", {"confirmed": True}, resp)
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Tidak ada speaker Clova ON+ baru yang menunggu diklaim."}
        if exc.code == 409:
            return {
                "success": False,
                "message": "Tidak bisa klaim otomatis (lebih dari 1 speaker baru atau sudah dimiliki akun lain). Silakan cek di dashboard web.",
            }
        logger.warning("clova_device(claim) HTTP %s: %s", exc.code, exc)
        return {"success": False, "message": "Gagal menyambungkan speaker Clova ON+."}
    except Exception as exc:
        logger.warning("clova_device(claim) failed: %s", exc)
        return {"success": False, "message": "Gagal menghubungi gateway untuk menyambungkan Clova ON+."}
