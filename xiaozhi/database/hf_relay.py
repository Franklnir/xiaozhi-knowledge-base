"""Hugging Face JSON relay-room persistence."""

import secrets
from typing import Any, Dict, List, Optional

from xiaozhi.config import REAL_RELAY_DEVICE_ONLINE_SECONDS, REAL_RELAY_MAX_RELAYS
from xiaozhi.core.security import decrypt_secret, encrypt_secret, mask_secret
from xiaozhi.core.utils import (
    clean_text, normalize_relay_client_id, normalize_relay_state,
    normalize_voice_command, parse_int_range, seconds_since_iso,
    slugify_topic_part, utc_now,
)


class HFRelayMixin:
    @staticmethod
    def _public_relay_room(item: Dict[str, Any], *, include_credentials: bool = False) -> Dict[str, Any]:
        api_slug = HFRelayMixin._relay_room_slug(item)
        api_token = HFRelayMixin._relay_api_token(item)
        device_last_seen_at = str(item.get("device_last_seen_at", "") or "")
        device_seen_age = seconds_since_iso(device_last_seen_at)
        device_connected = device_seen_age is not None and device_seen_age <= REAL_RELAY_DEVICE_ONLINE_SECONDS
        if device_connected:
            device_connection_label = "ESP32/8266 terhubung"
        elif device_last_seen_at:
            device_connection_label = "ESP32/8266 tidak terhubung"
        else:
            device_connection_label = "ESP32/8266 belum terhubung"
        pending_commands = [
            command
            for command in item.get("pending_commands", [])
            if not command.get("acknowledged_at")
        ]
        pending_by_relay = {
            int(command.get("relay_number", 0)): command
            for command in pending_commands
            if command.get("relay_number")
        }
        relays = []
        for relay in item.get("relays", []):
            relay_number = int(relay.get("relay_number", 0))
            try:
                status = normalize_relay_state(relay.get("status", "OFF"))
            except ValueError:
                status = "OFF"
            desired_status = str(relay.get("desired_status", "") or "").upper()
            if desired_status not in {"ON", "OFF"}:
                desired_status = status
            pending = pending_by_relay.get(relay_number)
            relays.append(
                {
                    "id": int(relay.get("id", relay.get("relay_number", 0))),
                    "relay_room_id": int(item.get("id", 0)),
                    "relay_number": relay_number,
                    "nama_relay": relay.get("nama_relay", ""),
                    "voice_command_on": relay.get("voice_command_on", ""),
                    "voice_command_off": relay.get("voice_command_off", ""),
                    "status": status,
                    "desired_status": desired_status,
                    "pending_command_id": str((pending or {}).get("id") or relay.get("pending_command_id") or ""),
                    "pending_command": str((pending or {}).get("command") or ""),
                    "pending_since": str((pending or {}).get("created_at") or ""),
                    "last_seen_at": relay.get("last_seen_at", ""),
                    "created_at": relay.get("created_at", ""),
                    "updated_at": relay.get("updated_at", ""),
                }
            )
        room = {
            "id": int(item.get("id", 0)),
            "nama_tempat": item.get("nama_tempat", ""),
            "api_slug": api_slug,
            "api_base_path": f"/api/device/relay/{api_slug}",
            "api_commands_path": f"/api/device/relay/{api_slug}/commands",
            "api_status_path": f"/api/device/relay/{api_slug}/status",
            "api_client_id": normalize_relay_client_id(item.get("api_client_id") or item.get("mqtt_client_id"), api_slug),
            "api_token_masked": mask_secret(api_token),
            "jumlah_relay": int(item.get("jumlah_relay", len(relays))),
            "relays": sorted(relays, key=lambda relay: relay["relay_number"]),
            "pending_count": len(pending_commands),
            "device_last_seen_at": device_last_seen_at,
            "device_connected": device_connected,
            "device_connection_label": device_connection_label,
            "device_seen_age_seconds": int(device_seen_age) if device_seen_age is not None else None,
            "device_online_window_seconds": REAL_RELAY_DEVICE_ONLINE_SECONDS,
            "last_command_at": item.get("last_command_at", ""),
            "created_at": item.get("created_at", ""),
            "updated_at": item.get("updated_at", ""),
        }
        if include_credentials:
            room["api_token"] = api_token
        return room

    @staticmethod
    def _relay_room_slug(item: Dict[str, Any]) -> str:
        if item.get("api_slug"):
            return slugify_topic_part(str(item.get("api_slug", "")))
        topic = str(item.get("mqtt_topic", "") or "").strip("/")
        if topic:
            tail = topic.split("/")[-1]
            if tail:
                return slugify_topic_part(tail)
        return slugify_topic_part(str(item.get("nama_tempat", "relay")))

    @staticmethod
    def _relay_api_token(item: Dict[str, Any]) -> str:
        return (
            decrypt_secret(item.get("api_token_ciphertext", ""))
            or decrypt_secret(item.get("mqtt_token_ciphertext", ""))
            or ""
        )

    def list_real_relay_rooms(self, owner_id: int, *, include_credentials: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            rows = [
                dict(item)
                for item in data["relay_rooms"]
                if int(item.get("owner_id", 0)) == int(owner_id)
            ]
        return [
            self._public_relay_room(item, include_credentials=include_credentials)
            for item in sorted(rows, key=lambda row: int(row.get("id", 0)), reverse=True)
        ]

    def get_real_relay_room(
        self,
        owner_id: int,
        room_id: int,
        *,
        include_credentials: bool = False,
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            item = next(
                (
                    dict(row)
                    for row in data["relay_rooms"]
                    if int(row.get("id", 0)) == int(room_id)
                    and int(row.get("owner_id", 0)) == int(owner_id)
                ),
                None,
            )
        if not item:
            return None
        return self._public_relay_room(item, include_credentials=include_credentials)

    def _validate_relay_room_payload(
        self,
        data: Dict[str, Any],
        owner_id: int,
        room_id: Optional[int],
        nama_tempat: str,
        jumlah_relay: int,
        relays: List[Dict[str, Any]],
        api_slug: str,
    ) -> None:
        slug = slugify_topic_part(nama_tempat)
        if api_slug != slug:
            raise ValueError("Kode API perangkat harus sesuai nama tempat.")
        for item in data["relay_rooms"]:
            if int(item.get("owner_id", 0)) != int(owner_id):
                continue
            if room_id is not None and int(item.get("id", 0)) == int(room_id):
                continue
            if item.get("nama_tempat", "").lower() == nama_tempat.lower():
                raise ValueError("Gagal menyimpan Relay Nyata. Nama tempat / ruangan sudah digunakan. Gunakan nama lain.")
            if self._relay_room_slug(item).lower() == api_slug.lower():
                raise ValueError("Gagal menyimpan Relay Nyata. Kode API perangkat sudah digunakan. Gunakan nama tempat lain.")

        commands: Dict[str, str] = {}
        for item in data["relay_rooms"]:
            if int(item.get("owner_id", 0)) != int(owner_id):
                continue
            if room_id is not None and int(item.get("id", 0)) == int(room_id):
                continue
            for relay in item.get("relays", []):
                for key in ("voice_command_on", "voice_command_off"):
                    command = normalize_voice_command(relay.get(key, ""))
                    if command:
                        commands[command] = f"{item.get('nama_tempat', 'ruangan')} / {relay.get('nama_relay', 'relay')}"

        seen_current: Dict[str, str] = {}
        for relay in relays:
            for key in ("voice_command_on", "voice_command_off"):
                command = normalize_voice_command(relay.get(key, ""))
                if command in seen_current:
                    raise ValueError(
                        f"Gagal menyimpan Relay Nyata. Perintah suara '{command}' sudah dipakai di ruangan ini pada {seen_current[command]}."
                    )
                if command in commands:
                    raise ValueError(
                        f"Gagal menyimpan Relay Nyata. Perintah suara '{command}' sudah dipakai di {commands[command]}."
                    )
                seen_current[command] = relay.get("nama_relay", "relay")

        if len(relays) != jumlah_relay:
            raise ValueError("Jumlah detail relay tidak sesuai jumlah relay.")

    def save_real_relay_room(
        self,
        owner_id: int,
        *,
        nama_tempat: str,
        jumlah_relay: int,
        relays: List[Dict[str, Any]],
        api_slug: str,
        api_token: str,
        api_client_id: str,
        room_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        nama_tempat = clean_text(nama_tempat, max_len=80, min_len=2, field="Nama tempat")
        jumlah_relay = parse_int_range(jumlah_relay, field="Jumlah relay", minimum=1, maximum=REAL_RELAY_MAX_RELAYS)
        api_slug = slugify_topic_part(nama_tempat)
        clean_relays = []
        for index in range(1, jumlah_relay + 1):
            relay = relays[index - 1] if index - 1 < len(relays) else {}
            try:
                status = normalize_relay_state(relay.get("status", "OFF"))
            except ValueError:
                status = "OFF"
            clean_relays.append(
                {
                    "id": int(relay.get("id") or index),
                    "relay_number": index,
                    "nama_relay": clean_text(relay.get("nama_relay", ""), max_len=80, min_len=2, field=f"Nama relay {index}"),
                    "voice_command_on": clean_text(relay.get("voice_command_on", ""), max_len=120, min_len=3, field=f"Perintah ON relay {index}"),
                    "voice_command_off": clean_text(relay.get("voice_command_off", ""), max_len=120, min_len=3, field=f"Perintah OFF relay {index}"),
                    "status": status,
                    "desired_status": status,
                    "pending_command_id": "",
                    "last_seen_at": relay.get("last_seen_at", ""),
                    "created_at": relay.get("created_at") or utc_now(),
                    "updated_at": utc_now(),
                }
            )

        with self._lock:
            data = self._load()
            existing_item = None
            if room_id is not None:
                existing_item = next(
                    (
                        item
                        for item in data["relay_rooms"]
                        if int(item.get("id", 0)) == int(room_id)
                        and int(item.get("owner_id", 0)) == int(owner_id)
                    ),
                    None,
                )
            if not api_token and existing_item:
                api_token = self._relay_api_token(existing_item)
            if not api_client_id and existing_item:
                api_client_id = existing_item.get("api_client_id") or existing_item.get("mqtt_client_id") or ""
            api_token = clean_text(api_token or secrets.token_urlsafe(24), max_len=200, min_len=12, field="Token API ESP32/8266 dll")
            api_client_id = clean_text(
                normalize_relay_client_id(api_client_id, f"{api_slug}-{secrets.token_hex(3)}"),
                max_len=120,
                min_len=4,
                field="Client ID perangkat",
            )
            self._validate_relay_room_payload(data, owner_id, room_id, nama_tempat, jumlah_relay, clean_relays, api_slug)
            if room_id is None:
                self._enforce_relay_room_limit_unlocked(data, owner_id, additional=1)
            if room_id is not None:
                for item in data["relay_rooms"]:
                    if int(item.get("id", 0)) == int(room_id) and int(item.get("owner_id", 0)) == int(owner_id):
                        previous_by_number = {
                            int(relay.get("relay_number", 0)): relay
                            for relay in item.get("relays", [])
                        }
                        for relay in clean_relays:
                            previous = previous_by_number.get(int(relay["relay_number"]))
                            if previous:
                                relay["id"] = int(previous.get("id", relay["relay_number"]))
                                relay["created_at"] = previous.get("created_at", relay["created_at"])
                                try:
                                    relay["status"] = normalize_relay_state(previous.get("status", relay["status"]))
                                except ValueError:
                                    relay["status"] = "OFF"
                                relay["desired_status"] = previous.get("desired_status", relay["status"])
                                relay["pending_command_id"] = previous.get("pending_command_id", "")
                                relay["last_seen_at"] = previous.get("last_seen_at", "")
                        active_numbers = {int(relay["relay_number"]) for relay in clean_relays}
                        pending_commands = [
                            command
                            for command in item.get("pending_commands", [])
                            if int(command.get("relay_number", 0)) in active_numbers and not command.get("acknowledged_at")
                        ]
                        item.update(
                            {
                                "nama_tempat": nama_tempat,
                                "api_slug": api_slug,
                                "api_client_id": api_client_id,
                                "api_token_ciphertext": encrypt_secret(api_token),
                                "jumlah_relay": jumlah_relay,
                                "relays": clean_relays,
                                "pending_commands": pending_commands,
                                "updated_at": utc_now(),
                            }
                        )
                        self._commit(data, "Update real relay room")
                        return self._public_relay_room(item, include_credentials=False)
                raise ValueError("Data relay tidak ditemukan atau bukan milik akun ini.")

            row = {
                "id": self._next_id(data, "relay_rooms"),
                "owner_id": int(owner_id),
                "nama_tempat": nama_tempat,
                "api_slug": api_slug,
                "api_client_id": api_client_id,
                "api_token_ciphertext": encrypt_secret(api_token),
                "jumlah_relay": jumlah_relay,
                "relays": clean_relays,
                "pending_commands": [],
                "device_last_seen_at": "",
                "last_command_at": "",
                "created_at": utc_now(),
                "updated_at": utc_now(),
            }
            data["relay_rooms"].append(row)
            self._commit(data, "Add real relay room")
            return self._public_relay_room(row, include_credentials=False)

    def delete_real_relay_room(self, owner_id: int, room_id: int) -> bool:
        with self._lock:
            data = self._load()
            before = len(data["relay_rooms"])
            data["relay_rooms"] = [
                item
                for item in data["relay_rooms"]
                if not (int(item.get("id", 0)) == int(room_id) and int(item.get("owner_id", 0)) == int(owner_id))
            ]
            changed = len(data["relay_rooms"]) != before
            if changed:
                self._commit(data, "Delete real relay room")
            return changed

    def clear_real_relay_pending_commands(self, owner_id: int) -> int:
        cleared = 0
        with self._lock:
            data = self._load()
            for item in data["relay_rooms"]:
                if int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                pending_commands = [
                    command
                    for command in item.get("pending_commands", [])
                    if not command.get("acknowledged_at")
                ]
                if not pending_commands:
                    continue
                cleared += len(pending_commands)
                item["pending_commands"] = []
                now = utc_now()
                for relay in item.get("relays", []):
                    try:
                        status = normalize_relay_state(relay.get("status", "OFF"))
                    except ValueError:
                        status = "OFF"
                    relay["desired_status"] = status
                    relay["pending_command_id"] = ""
                    relay["updated_at"] = now
                item["updated_at"] = now
            if cleared:
                self._commit(data, "Clear real relay pending commands")
        return cleared
