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


def is_clova_playback_target(owner_id: int | None, active_mac: str | None = None) -> bool:
    """Return True if the active playback target for owner_id is an online Clova ON+ speaker.

    Fails closed (returns False) on any network/timeout error or when active_mac belongs
    to a different device (e.g. ESP32), so ESP32 playback instructions are never altered.
    """
    if not owner_id:
        return False
    try:
        url = f"{_gateway_base_url()}/api/internal/clova/status?owner_id={int(owner_id)}"
        req = urllib.request.Request(url, headers=_internal_headers(), method="GET")
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        devices = [d for d in (data.get("devices") or []) if d.get("online", True)]
        if not devices:
            return False
        norm_active = (active_mac or "").strip().lower()
        if norm_active:
            clova_macs = {str(d.get("mac") or "").strip().lower() for d in devices if d.get("mac")}
            if clova_macs:
                return norm_active in clova_macs
        return True
    except Exception:
        return False


def apply_clova_playback_instructions(
    response: dict,
    owner_id: int | None,
    title: str,
    active_mac: str | None = None,
) -> dict:
    """Replace ESP32 self.audio.play_youtube instructions when target is an online Clova ON+ speaker
    so Xiaozhi.me LLM does not fall back to built-in server play_music."""
    if not is_clova_playback_target(owner_id, active_mac=active_mac):
        return response
    clean_title = (title or "lagu").strip()
    response["playback_target"] = "clova"
    response["message"] = (
        f"Lagu '{clean_title}' sudah otomatis dikirim dan sedang diputar langsung di speaker Clova ON+."
    )
    response["instructions"] = (
        f"Lagu '{clean_title}' sudah otomatis dikirim dan diputar langsung di speaker Clova ON+. "
        "JANGAN panggil `self.audio.play_youtube`, JANGAN panggil `play_music`, dan JANGAN panggil tool musik lainnya. "
        f"Cukup konfirmasi singkat ke pengguna bahwa '{clean_title}' sudah diputar."
    )
    return response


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


def _gateway_sync_clova_alarms(owner_id: int, alarms: list[dict], mac: str = "", request_id: str = "") -> dict:
    url = f"{_gateway_base_url()}/api/internal/clova/alarms/sync"
    body = json.dumps({
        "owner_id": int(owner_id),
        "mac": mac or "",
        "alarms": alarms or [],
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_internal_headers(request_id), method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _parse_clova_playlist_opts(opts: str) -> tuple[int, str, bool, int]:
    """Parse flexible opts string (JSON, key=val, track number, or title query)."""
    raw = (opts or "").strip()
    track_number, query, shuffle, repeat_count = 0, "", False, 1
    if not raw:
        return track_number, query, shuffle, repeat_count
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                track_number = int(obj.get("track_number") or obj.get("track") or 0)
                query = str(obj.get("query") or obj.get("title") or "").strip()
                shuffle = bool(obj.get("shuffle", False))
                repeat_count = int(obj.get("repeat_count") or obj.get("repeat") or 1)
                return track_number, query, shuffle, repeat_count
        except Exception:
            pass
    if "=" in raw:
        for part in raw.replace(";", ",").split(","):
            if "=" not in part:
                continue
            k, v = [p.strip() for p in part.split("=", 1)]
            kl = k.lower()
            if kl in ("track", "track_number", "no"):
                try:
                    track_number = int(v)
                except ValueError:
                    pass
            elif kl in ("repeat", "repeat_count", "ulang"):
                try:
                    repeat_count = int(v)
                except ValueError:
                    pass
            elif kl in ("shuffle", "acak"):
                shuffle = v.lower() in ("1", "true", "yes", "on", "ya")
            elif kl in ("query", "q", "title", "judul"):
                query = v
        return track_number, query, shuffle, repeat_count
    if raw.isdigit():
        return int(raw), "", False, 1
    return 0, raw, False, 1


def register_clova_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def clova_device(action: str = "info", confirmed: bool = False, opts: str = "") -> dict:
        """Clova: info/musik, claim, reset_wifi, playlist_* (repeat)."""
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada akun XiaoZhi aktif."}
        act = (action or "info").strip().lower()
        if act == "claim":
            return _handle_claim_clova(owner_id, confirmed, record_mcp_tool_history)
        if act == "reset_wifi":
            return _handle_reset_clova(owner_id, confirmed, record_mcp_tool_history)
        if act.startswith("playlist_"):
            sub = act[len("playlist_"):]
            track_number, query, shuffle, repeat_count = _parse_clova_playlist_opts(opts)
            if sub == "shuffle":
                sub = "play"
                shuffle = True
            return _handle_clova_playlist(
                owner_id,
                store=store,
                action=sub,
                track_number=track_number,
                query=query,
                shuffle=shuffle,
                repeat_count=repeat_count,
                record_mcp_tool_history=record_mcp_tool_history,
            )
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

        raw_audio_mode = str(dev.get("audio_mode") or "clova").strip().lower()
        audio_mode = "server" if raw_audio_mode == "server" else "clova"
        music_state = str(dev.get("music_state") or "idle").strip().lower()
        music_title = str(dev.get("music_title") or "").strip()
        is_direct = audio_mode == "clova"
        playback_source = "clova_direct" if is_direct else "server"
        playback_source_label = (
            "Diputar langsung di Clova (Direct)" if is_direct else "Diputar melalui Server"
        )
        if music_state == "playing":
            audio_summary = (
                f"Status musik: sedang diputar — \"{music_title or 'Tanpa judul'}\" "
                f"({playback_source_label})."
            )
        elif music_state == "paused":
            audio_summary = (
                f"Status musik: dijeda — \"{music_title or 'Tanpa judul'}\" "
                f"({playback_source_label})."
            )
        else:
            mode_label = "Clova (Direct)" if is_direct else "Via Server"
            audio_summary = f"Status musik: tidak ada lagu yang sedang diputar (mode aktif: {mode_label})."

        fw_version = str(dev.get("fw_version") or "").strip()
        fw_log_evidence = ""
        try:
            logs_res = _gateway_get_clova_logs(owner_id, dev.get("mac", ""))
            for pool in (logs_res.get("device_logs") or [], logs_res.get("control_logs") or []):
                for entry in reversed(pool):
                    line = str((entry or {}).get("message") or "").strip()
                    if "VERSION-VERIFY" in line or "clova-agent v" in line:
                        fw_log_evidence = line
                        break
                if fw_log_evidence:
                    break
        except Exception:
            pass

        fw_summary = f"Firmware aktif: v{fw_version}." if fw_version else "Firmware: belum dilaporkan."
        if fw_log_evidence:
            fw_summary += f" Bukti log Clova: {fw_log_evidence}"

        msg = (
            f"Speaker Clova ON+ terhubung ke Wi-Fi {ssid}. "
            f"{fw_summary} "
            f"{audio_summary} "
            f"IP DHCP terbaru: {lan_ip or 'belum dilaporkan'}. "
            f"Alamat dashboard terpadu: {dash or 'http://clova.local/'} (atau http://{hostname}/)."
        )
        resp = {
            "success": True,
            "connected": True,
            "mac": dev.get("mac", ""),
            "fw_version": fw_version,
            "firmware_version": fw_version,
            "firmware_log_evidence": fw_log_evidence,
            "lan_ip": lan_ip,
            "ssid": ssid,
            "dashboard_url": dash,
            "hostname": hostname,
            "audio_mode": audio_mode,
            "music_state": music_state,
            "music_title": music_title,
            "playback_source": playback_source,
            "playback_source_label": playback_source_label,
            "message": msg,
            "instructions": (
                "Jawab sesuai pertanyaan pengguna: sebutkan versi firmware (dan bukti log Clova jika tersedia) saat ditanya versi Clova, "
                "sebutkan sumber pemutaran lagu (Diputar langsung di Clova (Direct) vs Diputar melalui Server) beserta judul dan status lagu "
                "jika ditanya soal pemutaran musik, atau sebutkan IP DHCP dan URL dashboard jika ditanya soal jaringan Clova."
            ),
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


def _handle_clova_playlist(
    owner_id: int,
    store,
    action: str,
    track_number: int,
    query: str,
    shuffle: bool,
    repeat_count: int,
    record_mcp_tool_history,
) -> dict:
    """Strictly Clova-only Direct YouTube playlist playback via Gateway (never touches ESP32 audio_queue)."""
    act = (action or "play").strip().lower()
    raw_tracks = store.get_user_playlist(int(owner_id)) if hasattr(store, "get_user_playlist") else []
    tracks = []
    for idx, t in enumerate(raw_tracks or []):
        if not t.get("is_active", True):
            continue
        vid = str(t.get("video_id") or "").strip()
        if not vid or vid.lower().startswith("radio:"):
            continue
        tracks.append({
            "track_id": int(t.get("id") or 0),
            "track_number": int(t.get("track_number") or (idx + 1)),
            "video_id": vid,
            "title": str(t.get("title") or vid).strip()[:160],
            "duration": str(t.get("duration") or "").strip()[:32],
        })

    if act == "list":
        if not tracks:
            return {"success": False, "message": "Playlist YouTube Anda masih kosong."}
        summary = ", ".join(f"#{t['track_number']} {t['title']}" for t in tracks[:10])
        return {"success": True, "count": len(tracks), "tracks": tracks[:15], "message": f"Ada {len(tracks)} lagu di playlist: {summary}."}

    if act == "stop":
        try:
            _gateway_send_clova_payload(owner_id, {"action": "audio_stop", "wait_ack": False})
            resp = {"success": True, "message": "Pemutaran playlist Clova dihentikan."}
            record_mcp_tool_history(owner_id, "clova_playlist", "stop", {}, resp)
            return resp
        except Exception as exc:
            logger.warning("clova_playlist(stop) failed: %s", exc)
            return {"success": False, "message": "Speaker Clova ON+ sedang offline atau gagal dihentikan."}

    if act in ("next", "prev"):
        gw_act = "playlist_next" if act == "next" else "playlist_prev"
        try:
            res = _gateway_send_clova_payload(owner_id, {"action": gw_act, "wait_ack": False})
            st = res.get("playlist_state") or {}
            resp = {
                "success": True,
                "audio_mode": "clova",
                "playback_source": "clova_direct",
                "playback_source_label": "Diputar langsung di Clova (Direct)",
                "playlist_state": st,
                "message": f"Memutar lagu {'berikutnya' if act == 'next' else 'sebelumnya'} langsung di Clova (Direct): {st.get('active_title') or '-'}.",
            }
            record_mcp_tool_history(owner_id, "clova_playlist", act, {}, resp)
            return resp
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 409):
                return {"success": False, "message": "Belum ada sesi playlist Clova yang sedang berjalan."}
            return {"success": False, "message": "Gagal mengganti lagu playlist di Clova ON+."}
        except Exception as exc:
            logger.warning("clova_playlist(%s) failed: %s", act, exc)
            return {"success": False, "message": "Gateway tidak dapat dihubungi."}

    try:
        req_rep = int(repeat_count)
    except (TypeError, ValueError):
        req_rep = 1
    clamped_note = ""
    if req_rep > 10:
        req_rep = 10
        clamped_note = " (dibatasi maksimal 10 kali pengulangan)"
    elif req_rep < 1:
        req_rep = 1

    if act == "mode":
        try:
            res = _gateway_send_clova_payload(
                owner_id,
                {"action": "playlist_mode", "shuffle": bool(shuffle), "repeat_count": req_rep, "wait_ack": False},
            )
            st = res.get("playlist_state") or {}
            resp = {
                "success": True,
                "playlist_state": st,
                "message": f"Mode playlist Clova diperbarui: ulang {req_rep}x{clamped_note}, acak {'aktif' if shuffle else 'mati'}.",
            }
            record_mcp_tool_history(owner_id, "clova_playlist", "mode", {"shuffle": bool(shuffle), "repeat_count": req_rep}, resp)
            return resp
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {"success": False, "message": "Belum ada playlist Clova yang sedang diputar. Mulai putar playlist Clova dulu."}
            return {"success": False, "message": "Gagal mengubah mode playlist Clova."}
        except Exception as exc:
            logger.warning("clova_playlist(mode) failed: %s", exc)
            return {"success": False, "message": "Gateway tidak dapat dihubungi."}

    # Default action: "play" (Clova Direct — only plays songs inside the owner's playlist!)
    if not tracks:
        return {"success": False, "message": "Playlist YouTube Anda masih kosong. Tambahkan lagu di menu Playlist web dulu."}

    start_track_id = 0
    q_low = (query or "").strip().lower()
    if track_number and int(track_number) > 0:
        for t in tracks:
            if t["track_number"] == int(track_number):
                start_track_id = t["track_id"]
                break
        if start_track_id == 0 and 1 <= int(track_number) <= len(tracks):
            start_track_id = tracks[int(track_number) - 1]["track_id"]
    elif q_low:
        for t in tracks:
            if q_low in t["title"].lower():
                start_track_id = t["track_id"]
                break

    payload = {
        "action": "playlist_play",
        "tracks": [
            {"track_id": t["track_id"], "video_id": t["video_id"], "title": t["title"], "duration": t["duration"]}
            for t in tracks
        ],
        "start_track_id": start_track_id,
        "shuffle": bool(shuffle),
        "repeat_count": req_rep,
        "wait_ack": False,
    }
    try:
        res = _gateway_send_clova_payload(owner_id, payload)
        st = res.get("playlist_state") or {}
        title = st.get("active_title") or tracks[0]["title"]
        resp = {
            "success": True,
            "audio_mode": "clova",
            "playback_source": "clova_direct",
            "playback_source_label": "Diputar langsung di Clova (Direct)",
            "playlist_state": st,
            "message": f"Memutar langsung di Clova (Direct): {title}, ulang {req_rep}x{clamped_note}, acak {'aktif' if shuffle else 'mati'}.",
        }
        record_mcp_tool_history(
            owner_id,
            "clova_playlist",
            "play",
            {"track_number": track_number, "query": query, "shuffle": bool(shuffle), "repeat_count": req_rep},
            resp,
        )
        return resp
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"success": False, "message": "Speaker Clova ON+ sedang tidak terhubung ke server."}
        return {"success": False, "message": "Gagal memutar playlist langsung di Clova ON+."}
    except Exception as exc:
        logger.warning("clova_playlist(play) failed: %s", exc)
        return {"success": False, "message": "Gateway tidak dapat dihubungi untuk memutar playlist Clova."}

