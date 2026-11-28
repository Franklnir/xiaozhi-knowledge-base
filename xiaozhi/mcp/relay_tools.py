"""Relay and smart-home MCP tool registration."""

import logging

from xiaozhi.mcp.context import mcp_active_owner_ctx
from xiaozhi.services.smarthome_service import (
    normalize_smart_home_text,
    parse_smart_home_action,
    resolve_smart_home_target,
    set_all_smart_home_relays,
    set_smart_home_relay,
    smart_home_room_name,
    smart_home_status,
)

logger = logging.getLogger("xiaozhi.mcp.tools")






def register_relay_tools(mcp_server, store, record_mcp_tool_history):
    @mcp_server.tool()
    def control_relay(channel: int, action: str) -> dict:
        """
        Kontrol relay pada simulasi smarthome virtual.
        Tool ini digunakan saat Simulasi Smart Home Virtual aktif untuk menyalakan, mematikan, atau memfungsikan relay nomor 1 sampai 8.

        Args:
            channel: Nomor relay 1-8. 1=Ruang Tamu (Lampu utama), 2=Dapur, 3=Kamar Mandi, 4=Kamar Tidur Utama, 5=Teras, 6=Basement (Alarm), 7=Kamar Tidur 2, 8=Ruang AC (Pendingin).
            action: Gunakan "on", "off", "nyalakan", "matikan", "fungsikan", "hidupkan", "aktifkan", "bunyikan", atau "padamkan".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan tool Relay Nyata."}
            record_mcp_tool_history(owner_id, "control_relay", str(action), {"channel": channel, "action": action}, response)
            return response
        try:
            enabled = parse_smart_home_action(action)
            set_smart_home_relay(owner_id, int(channel), enabled)
            room_name = smart_home_room_name(channel)
            status = "ON" if enabled else "OFF"
            extra = " Alarm aktif." if int(channel) == 6 and enabled else ""
            response = {"success": True, "message": f"{room_name} berhasil diubah menjadi {status} di simulator virtual.{extra}", "channel": int(channel), "room": room_name, "state": enabled}
            record_mcp_tool_history(owner_id, "control_relay", f"{room_name} {action}", {"channel": channel, "action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "control_relay", str(action), {"channel": channel, "action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP control relay")
            return {"success": False, "message": "Gagal mengubah relay simulator."}

    @mcp_server.tool()
    def control_smart_home_room(target: str, action: str) -> dict:
        """
        Kontrol perangkat simulasi smarthome berdasarkan nama ruangan atau nama perangkat.
        Tool ini digunakan saat Simulasi Smart Home Virtual aktif untuk menyalakan, mematikan, atau memfungsikan perangkat.

        Args:
            target: Nama ruangan atau perangkat atau channel 1-8. Contoh: ruang tamu, lampu utama, dapur, lampu dapur, kamar mandi, kamar tidur utama, teras, alarm, sirine, basement, kamar tidur 2, ruang AC, AC, pendingin ruangan, atau 'semua' untuk seluruh ruangan.
            action: Gunakan "on", "off", "nyalakan", "matikan", "fungsikan", "hidupkan", "aktifkan", "bunyikan", atau "padamkan".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan tool Relay Nyata."}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response

        normalized = normalize_smart_home_text(target)
        if normalized in {"semua", "all", "semua ruangan", "semua lampu", "semua relay", "seluruh ruangan", "seluruh lampu", "semuanya"}:
            try:
                enabled = parse_smart_home_action(action)
                set_all_smart_home_relays(owner_id, enabled)
                status = "dinyalakan" if enabled else "dimatikan"
                response = {"success": True, "message": f"Semua perangkat smarthome virtual berhasil {status}."}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response

        if normalized in {"simulasi", "simulasi smarthome", "mode simulasi", "virtual smarthome", "smarthome virtual", "rumah pintar virtual"}:
            try:
                enabled = parse_smart_home_action(action)
                store.set_feature_setting(owner_id, "virtual_smarthome_enabled", enabled)
                status = "diaktifkan" if enabled else "dinonaktifkan"
                extra = " Perangkat simulasi virtual siap dikontrol." if enabled else " Mode beralih ke Relay Nyata fisik."
                response = {"success": True, "message": f"Simulasi Smart Home Virtual berhasil {status}.{extra}", "virtual_smarthome_enabled": enabled}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
                return response

        channel, error = resolve_smart_home_target(target)
        if error or channel is None:
            response = {"success": False, "message": error or "Target tidak valid."}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        try:
            enabled = parse_smart_home_action(action)
            set_smart_home_relay(owner_id, channel, enabled)
            room_name = smart_home_room_name(channel)
            status = "ON" if enabled else "OFF"
            extra = " Alarm aktif." if channel == 6 and enabled else ""
            response = {"success": True, "message": f"{room_name} berhasil diubah menjadi {status} di simulator virtual.{extra}", "channel": channel, "room": room_name, "state": enabled}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "control_smart_home_room", f"{target} {action}", {"target": target, "action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP control smart home room")
            return {"success": False, "message": "Gagal mengubah relay simulator."}

    @mcp_server.tool()
    def get_relay_status() -> dict:
        """
        Baca status semua relay di simulasi smarthome virtual.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "relays": {}}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan get_real_relay_status.", "relays": {}}
            record_mcp_tool_history(owner_id, "get_relay_status", "status relay", {}, response)
            return response
        response = {"success": True, "message": "Status simulator smarthome virtual berhasil dibaca.", "relays": smart_home_status(owner_id)}
        record_mcp_tool_history(owner_id, "get_relay_status", "status relay", {}, response)
        return response

    @mcp_server.tool()
    def all_relays_on() -> dict:
        """
        Nyalakan semua relay di simulasi smarthome virtual sekaligus.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan all_real_relays_on."}
            record_mcp_tool_history(owner_id, "all_relays_on", "nyalakan semua relay", {}, response)
            return response
        set_all_smart_home_relays(owner_id, True)
        response = {"success": True, "message": "Semua perangkat smarthome virtual berhasil dinyalakan."}
        record_mcp_tool_history(owner_id, "all_relays_on", "nyalakan semua relay", {}, response)
        return response

    @mcp_server.tool()
    def all_relays_off() -> dict:
        """
        Matikan semua relay di simulasi smarthome virtual sekaligus, termasuk alarm dan AC.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual aktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        if not store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Tool simulasi Smart Home Virtual sedang nonaktif. Gunakan all_real_relays_off."}
            record_mcp_tool_history(owner_id, "all_relays_off", "matikan semua relay", {}, response)
            return response
        set_all_smart_home_relays(owner_id, False)
        response = {"success": True, "message": "Semua perangkat smarthome virtual berhasil dimatikan."}
        record_mcp_tool_history(owner_id, "all_relays_off", "matikan semua relay", {}, response)
        return response

    @mcp_server.tool()
    def set_smarthome_simulation_mode(action: str) -> dict:
        """
        Mengaktifkan atau menonaktifkan mode Simulasi Smart Home Virtual.
        Gunakan tool ini jika pengguna meminta untuk mengaktifkan, menyalakan, mematikan, menonaktifkan simulasi smarthome/virtual, atau beralih antara simulasi dan relay fisik nyata.

        Args:
            action: Gunakan "aktifkan", "nyalakan", "fungsikan", "on" untuk mengaktifkan simulasi virtual, atau "nonaktifkan", "matikan", "off" untuk mematikan simulasi (beralih ke Relay Nyata fisik).
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        try:
            enabled = parse_smart_home_action(action)
            store.set_feature_setting(owner_id, "virtual_smarthome_enabled", enabled)
            mode_text = "diaktifkan" if enabled else "dinonaktifkan"
            extra = " Sekarang Xiaozhi dapat mengontrol perangkat di denah simulasi virtual." if enabled else " Mode beralih ke Relay Nyata fisik ESP32."
            response = {
                "success": True,
                "message": f"Simulasi Smart Home Virtual berhasil {mode_text}.{extra}",
                "virtual_smarthome_enabled": enabled,
            }
            record_mcp_tool_history(owner_id, "set_smarthome_simulation_mode", f"mode simulasi {action}", {"action": action}, response)
            return response
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
            record_mcp_tool_history(owner_id, "set_smarthome_simulation_mode", f"mode simulasi {action}", {"action": action}, response)
            return response
        except Exception:
            logger.exception("Error MCP set_smarthome_simulation_mode")
            return {"success": False, "message": "Gagal mengubah status mode simulasi smart home."}

    @mcp_server.tool()
    def control_real_relay_by_voice(user_message: str) -> dict:
        """
        Kontrol Relay Nyata fisik ESP32/8266 dll melalui API polling berdasarkan kalimat suara user.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        Gunakan untuk perintah yang cocok dengan daftar perintah suara Relay Nyata,
        misalnya "nyalakan lampu kamar" atau "matikan lampu kamar".
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import (
            control_all_real_relays,
            control_real_relay,
        )
        from xiaozhi.services.relay_matching import match_real_relay_actions
        matches = match_real_relay_actions(owner_id, user_message)
        if not matches:
            rooms = store.list_relay_rooms(owner_id)
            available_labels = [
                f"{relay.get('nama_relay', '')} ({room.get('nama_tempat', '')})"
                for room in rooms
                for relay in room.get("relays", [])
                if relay.get("nama_relay")
            ][:12]
            hint = f" Perangkat tersimpan: {', '.join(available_labels)}." if available_labels else ""
            response = {"success": False, "message": f"Perintah suara tidak cocok dengan Relay Nyata yang tersimpan.{hint}"}
            record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message}, response)
            return response
        if len(matches) == 1 and matches[0].get("ambiguous"):
            ambiguous_match = matches[0]
            response = {
                "success": False,
                "ambiguous": True,
                "message": ambiguous_match["message"],
                "candidates": [
                    {
                        "room": c["room"].get("nama_tempat", ""),
                        "relay": c["relay"].get("nama_relay", ""),
                        "relay_number": c["relay"].get("relay_number"),
                    }
                    for c in ambiguous_match.get("candidates", [])
                ],
            }
            record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "ambiguous": True}, response)
            return response
        if len(matches) == 1 and matches[0].get("is_all"):
            matched = matches[0]
            target_room = matched.get("room")
            target_room_id = target_room["id"] if target_room else None
            try:
                response = control_all_real_relays(owner_id, matched["command"], room_id=target_room_id, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "all": True, "room_id": target_room_id, "command": matched["command"]}, response)
                return response
            except Exception:
                logger.exception("Error MCP real relay batch")
                return {"success": False, "message": "Gagal menjalankan kontrol seluruh relay."}
        if len(matches) == 1:
            matched = matches[0]
            room = matched["room"]
            relay = matched["relay"]
            command = matched["command"]
            try:
                response = control_real_relay(owner_id, room, relay, command, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, response)
                return response
            except ValueError as exc:
                response = {"success": False, "message": str(exc)}
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, response)
                return response
            except Exception:
                logger.exception("Error MCP real relay")
                return {"success": False, "message": "Gagal membuat antrean perintah API Relay Nyata."}

        results = []
        any_error = None
        for item in matches:
            room = item["room"]
            relay = item["relay"]
            command = item["command"]
            try:
                res = control_real_relay(owner_id, room, relay, command, source="mcp_voice")
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, res)
                results.append(res)
            except ValueError as exc:
                any_error = str(exc)
                res = {"success": False, "message": any_error, "room": room.get("nama_tempat", ""), "relay": relay.get("nama_relay", "")}
                record_mcp_tool_history(owner_id, "control_real_relay_by_voice", user_message, {"user_message": user_message, "room_id": room["id"], "relay": relay["relay_number"], "command": command}, res)
                results.append(res)
            except Exception:
                logger.exception("Error MCP real relay compound")
                return {"success": False, "message": "Gagal membuat antrean perintah API Relay Nyata."}

        all_ok = all(r.get("success") for r in results)
        summary_parts = [r.get("message", "") for r in results if r.get("message")]
        return {
            "success": all_ok,
            "multi": True,
            "count": len(results),
            "message": " ".join(summary_parts) if summary_parts else (any_error or "Perintah multi-relay diproses."),
            "results": results,
        }

    @mcp_server.tool()
    def get_real_relay_status() -> dict:
        """
        Baca status Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif.", "relays": []}
        if store.get_feature_settings(owner_id).get("virtual_smarthome_enabled", True):
            response = {"success": False, "message": "Relay Nyata sedang nonaktif karena Simulasi Smart Home Virtual aktif.", "relays": []}
            record_mcp_tool_history(owner_id, "get_real_relay_status", "status relay nyata", {}, response)
            return response
        from xiaozhi.services.relay_control import real_relay_status_payload
        response = {"success": True, "message": "Status Relay Nyata berhasil dibaca.", **real_relay_status_payload(owner_id)}
        record_mcp_tool_history(owner_id, "get_real_relay_status", "status relay nyata", {}, response)
        return response

    @mcp_server.tool()
    def all_real_relays_on() -> dict:
        """
        Nyalakan semua Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import control_all_real_relays
        try:
            response = control_all_real_relays(owner_id, "ON")
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
        except Exception:
            logger.exception("Error MCP semua relay nyata ON")
            response = {"success": False, "message": "Gagal membuat antrean semua Relay Nyata ON."}
        record_mcp_tool_history(owner_id, "all_real_relays_on", "nyalakan semua relay nyata", {}, response)
        return response

    @mcp_server.tool()
    def all_real_relays_off() -> dict:
        """
        Matikan semua Relay Nyata fisik ESP32/8266 dll.
        Tool ini hanya tersedia saat Simulasi Smart Home Virtual nonaktif.
        """
        owner_id = mcp_active_owner_ctx.get()
        if owner_id is None:
            return {"success": False, "message": "Belum ada koneksi Xiaozhi aktif."}
        from xiaozhi.services.relay_control import control_all_real_relays
        try:
            response = control_all_real_relays(owner_id, "OFF")
        except ValueError as exc:
            response = {"success": False, "message": str(exc)}
        except Exception:
            logger.exception("Error MCP semua relay nyata OFF")
            response = {"success": False, "message": "Gagal membuat antrean semua Relay Nyata OFF."}
        record_mcp_tool_history(owner_id, "all_real_relays_off", "matikan semua relay nyata", {}, response)
        return response
