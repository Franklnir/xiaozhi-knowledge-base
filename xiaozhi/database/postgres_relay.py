"""PostgreSQL relay-room persistence."""

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from xiaozhi.core.security import decrypt_secret, encrypt_secret, mask_secret
from xiaozhi.core.utils import utc_now


def _format_ts(val: Any) -> Optional[str]:
    if val is None:
        return None
    if hasattr(val, "strftime"):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    return str(val)


class PostgresRelayMixin:
    def list_relay_rooms(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM relay_rooms WHERE owner_id = %s ORDER BY id ASC", (int(owner_id),))
                rooms = cur.fetchall()
                result = []
                now_utc = datetime.now(timezone.utc)
                for room in rooms:
                    cur.execute("SELECT * FROM relay_devices WHERE room_id = %s ORDER BY relay_number ASC", (room["id"],))
                    devices = cur.fetchall()
                    slug = str(room.get("api_slug") or "")
                    token = decrypt_secret(room["api_token_ciphertext"]) if room.get("api_token_ciphertext") else ""
                    last_seen = room.get("device_last_seen_at")
                    connected = False
                    if last_seen:
                        try:
                            # 15 seconds window for online status
                            age = (now_utc - last_seen).total_seconds()
                            connected = (age <= 15)
                        except Exception:
                            pass
                    result.append({
                        "id": room["id"],
                        "nama_tempat": room["nama_tempat"],
                        "api_slug": slug,
                        "api_client_id": room.get("api_client_id") or f"device-{slug}",
                        "api_token": token,
                        "api_token_masked": mask_secret(token) if token else "********",
                        "api_base_path": f"/api/device/relay/{slug}",
                        "api_commands_path": f"/api/device/relay/{slug}/commands",
                        "api_status_path": f"/api/device/relay/{slug}/status",
                        "jumlah_relay": len(devices),
                        "device_connected": connected,
                        "device_connection_label": "ESP32 Terhubung" if connected else ("ESP32 Terputus" if last_seen else "Belum Terhubung"),
                        "device_last_seen_at": _format_ts(last_seen) or "",
                        "created_at": _format_ts(room.get("created_at")) or "",
                        "updated_at": _format_ts(room.get("updated_at")) or "",
                        "relays": devices,
                    })
                return result

    def add_relay_room(
        self, owner_id: int, nama_tempat: str, api_slug: str, api_token: str, api_client_id: str, relays: List[Dict]
    ) -> int:
        t_cipher = encrypt_secret(api_token.strip()) if api_token.strip() else None
        t_hash = hashlib.sha256(api_token.strip().encode()).hexdigest() if api_token.strip() else None
        now = utc_now()
        base_slug = api_slug.strip()
        target_slug = base_slug

        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                while True:
                    cur.execute(
                        """
                        INSERT INTO relay_rooms (owner_id, nama_tempat, api_slug, api_token_ciphertext,
                                                 api_token_hash, api_client_id, created_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (api_slug) DO NOTHING
                        RETURNING id
                        """,
                        (int(owner_id), nama_tempat.strip(), target_slug, t_cipher, t_hash, api_client_id.strip(), now),
                    )
                    inserted = cur.fetchone()
                    if inserted:
                        room_id = inserted["id"]
                        break
                    target_slug = f"{base_slug}-{secrets.token_hex(3)}"
                for relay in relays:
                    cur.execute(
                        """
                        INSERT INTO relay_devices (room_id, relay_number, nama_relay, voice_command_on, voice_command_off, status)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            room_id,
                            int(relay.get("relay_number", 1)),
                            relay.get("nama_relay", ""),
                            relay.get("voice_command_on", ""),
                            relay.get("voice_command_off", ""),
                            relay.get("status", "OFF").upper(),
                        ),
                    )
            conn.commit()
        return room_id

    def get_relay_room(self, owner_id: int, room_id: int) -> Optional[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM relay_rooms WHERE id = %s AND owner_id = %s", (int(room_id), int(owner_id)))
                room = cur.fetchone()
                if not room:
                    return None
                cur.execute("SELECT * FROM relay_devices WHERE room_id = %s ORDER BY relay_number ASC", (int(room_id),))
                relays = cur.fetchall()
                slug = str(room.get("api_slug") or "")
                token = decrypt_secret(room["api_token_ciphertext"]) if room.get("api_token_ciphertext") else ""
                last_seen = room.get("device_last_seen_at")
                now_utc = datetime.now(timezone.utc)
                connected = False
                if last_seen:
                    try:
                        age = (now_utc - last_seen).total_seconds()
                        connected = (age <= 15)
                    except Exception:
                        pass
                return {
                    "id": room["id"],
                    "nama_tempat": room["nama_tempat"],
                    "api_slug": slug,
                    "api_client_id": room.get("api_client_id") or f"device-{slug}",
                    "api_token": token,
                    "api_token_masked": mask_secret(token) if token else "********",
                    "api_token_header": "X-Device-Token",
                    "api_base_path": f"/api/device/relay/{slug}",
                    "api_commands_path": f"/api/device/relay/{slug}/commands",
                    "api_status_path": f"/api/device/relay/{slug}/status",
                    "api_commands_url": f"/api/device/relay/{slug}/commands",
                    "api_status_url": f"/api/device/relay/{slug}/status",
                    "jumlah_relay": len(relays),
                    "device_connected": connected,
                    "device_connection_label": "ESP32 Terhubung" if connected else ("ESP32 Terputus" if last_seen else "Belum Terhubung"),
                    "device_last_seen_at": _format_ts(last_seen) or "",
                    "created_at": _format_ts(room.get("created_at")) or "",
                    "updated_at": _format_ts(room.get("updated_at")) or "",
                    "relays": relays,
                    "api_status_payload_example": {
                        "token": token or "TOKEN_PERANGKAT",
                        "command_id": "cmd_12345",
                        "relays": [
                            {"relay": r["relay_number"], "status": r["status"]}
                            for r in relays
                        ],
                    },
                }

    def update_relay_room(self, owner_id: int, room_id: int, nama_tempat: str, relays: List[Dict]) -> None:
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE relay_rooms SET nama_tempat = %s, updated_at = %s WHERE id = %s AND owner_id = %s",
                    (nama_tempat, now, int(room_id), int(owner_id)),
                )
                if not cur.rowcount:
                    return
                for relay in relays:
                    cur.execute(
                        """
                        INSERT INTO relay_devices (room_id, relay_number, nama_relay, voice_command_on, voice_command_off, status)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT(room_id, relay_number) DO UPDATE SET
                            nama_relay = EXCLUDED.nama_relay,
                            voice_command_on = EXCLUDED.voice_command_on,
                            voice_command_off = EXCLUDED.voice_command_off,
                            status = EXCLUDED.status
                        """,
                        (
                            int(room_id),
                            int(relay.get("relay_number", 1)),
                            relay.get("nama_relay", ""),
                            relay.get("voice_command_on", ""),
                            relay.get("voice_command_off", ""),
                            relay.get("status", "OFF").upper(),
                        ),
                    )
                # Clean up deleted relay channels if room relay count was reduced
                cur.execute("DELETE FROM relay_devices WHERE room_id = %s AND relay_number > %s", (int(room_id), len(relays)))
            conn.commit()

    def delete_relay_room(self, owner_id: int, room_id: int) -> bool:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM relay_rooms WHERE id = %s AND owner_id = %s", (int(room_id), int(owner_id)))
                affected = cur.rowcount > 0
            conn.commit()
        return affected

    def find_relay_room_by_slug(self, api_slug: str) -> Optional[Dict[str, Any]]:
        with self._get_resource_conn(role="system") as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM relay_rooms WHERE api_slug = %s", (api_slug.strip(),))
                room = cur.fetchone()
                if not room:
                    return None
                token = decrypt_secret(room["api_token_ciphertext"]) if room.get("api_token_ciphertext") else ""
                return {
                    "user_id": room["owner_id"],
                    "room_id": room["id"],
                    "nama_tempat": room["nama_tempat"],
                    "api_slug": room["api_slug"],
                    "api_client_id": room.get("api_client_id", ""),
                    "api_token": token,
                    "api_token_hash": room.get("api_token_hash"),
                }

    def ack_relay_command(self, owner_id: int, room_id: int, command_id: str = None) -> None:
        now = utc_now()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE relay_rooms SET updated_at = %s, device_last_seen_at = %s WHERE id = %s AND owner_id = %s",
                    (now, now, int(room_id), int(owner_id)),
                )
            conn.commit()

    def update_relay_status(self, owner_id: int, room_id: int, relay_number: int, status: str) -> None:
        status_clean = status.strip().upper()
        if status_clean not in ("ON", "OFF"):
            raise ValueError("Status relay harus ON atau OFF.")
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE relay_devices SET status = %s WHERE room_id = %s AND relay_number = %s",
                    (status_clean, int(room_id), int(relay_number)),
                )
            conn.commit()

    def match_real_relay_command(self, owner_id: int, user_message: str) -> Optional[Dict[str, Any]]:
        from xiaozhi.services.relay_matching import smart_match_real_relay
        rooms = self.list_relay_rooms(owner_id)
        return smart_match_real_relay(rooms, user_message)
