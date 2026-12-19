"""Clova ON+ smart speaker MCP tools (backed by gateway-go internal API)."""

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

from xiaozhi.mcp.context import mcp_active_owner_ctx

logger = logging.getLogger("xiaozhi.mcp.clova")


def _gateway_base_url() -> str:
    return (
        os.getenv("GATEWAY_INTERNAL_URL")
        or os.getenv("GO_GATEWAY_URL")
        or "http://127.0.0.1:8081"
    ).rstrip("/")


def _internal_headers() -> dict:
    key = os.getenv("GATEWAY_INTERNAL_KEY") or os.getenv("APP_SECRET_KEY") or ""
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key:
        headers["X-Internal-Key"] = key
    return headers


def _gateway_get_clova_status(owner_id: int) -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/status?owner_id={int(owner_id)}"
    req = urllib.request.Request(url, headers=_internal_headers(), method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _gateway_send_clova_command(owner_id: int, action: str, confirmed: bool, mac: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/command"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "action": action,
        "confirmed": bool(confirmed),
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def register_clova_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def get_clova_dashboard_info() -> dict:
        """
        Dapatkan alamat IP DHCP terbaru, nama Wi-Fi, dan link dashboard terpadu speaker Clova ON+ milik pengguna ini.
        Gunakan tool ini saat pengguna menanyakan IP terbaru Clova, alamat web server, link dashboard,
        cara akses dashboard, cara ganti Wi-Fi, atau cara melihat monitor/log sistem.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada akun XiaoZhi aktif."}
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
                record_mcp_tool_history(owner_id, "get_clova_dashboard_info", "cek ip clova", {}, resp)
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
            record_mcp_tool_history(owner_id, "get_clova_dashboard_info", "cek ip clova", {}, resp)
            return resp
        except Exception as exc:
            logger.warning("get_clova_dashboard_info failed for owner=%s: %s", owner_id, exc)
            return {"success": False, "message": "Gagal mengambil status Clova ON+ dari gateway."}

    @mcp_server.tool()
    def reset_clova_wifi_to_hotspot(confirmed: bool = False) -> dict:
        """
        Hapus konfigurasi Wi-Fi tersimpan di speaker Clova ON+ dan masukkan speaker ke mode hotspot konfigurasi
        (Clova-Xiaozhi-Setup tanpa password, LED ungu).
        ATURAN WAJIB: JANGAN PERNAH memanggil dengan confirmed=true sebelum bertanya konfirmasi terlebih dahulu
        kepada pengguna saat listening (contoh: 'Apakah kamu yakin ingin menghapus Wi-Fi dan masuk ke mode konfigurasi hotspot?').
        Hanya jika pengguna menjawab setuju (ya/iya/oke/baik/silakan/yes), panggil dengan confirmed=true.
        Jika pengguna membatalkan (batal/tidak/nggak jadi), jangan hapus Wi-Fi.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada akun XiaoZhi aktif."}
        if not confirmed:
            resp = {
                "success": False,
                "needs_confirmation": True,
                "message": (
                    "Wi-Fi belum dihapus. Tanyakan dulu ke pengguna: "
                    "'Apakah kamu yakin ingin menghapus Wi-Fi dan masuk ke mode konfigurasi hotspot?' "
                    "Tunggu persetujuan pengguna sebelum memanggil ulang dengan confirmed=true."
                ),
            }
            record_mcp_tool_history(owner_id, "reset_clova_wifi_to_hotspot", "minta konfirmasi", {"confirmed": False}, resp)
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
            record_mcp_tool_history(owner_id, "reset_clova_wifi_to_hotspot", "reset wifi", {"confirmed": True}, resp)
            return resp
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server xiaozhiscig.biz.id."}
            logger.warning("reset_clova_wifi_to_hotspot HTTP %s: %s", exc.code, exc)
            return {"success": False, "message": "Gagal mengirim perintah reset Wi-Fi ke Clova ON+."}
        except Exception as exc:
            logger.warning("reset_clova_wifi_to_hotspot failed: %s", exc)
            return {"success": False, "message": "Gagal menghubungi gateway untuk reset Wi-Fi Clova ON+."}
