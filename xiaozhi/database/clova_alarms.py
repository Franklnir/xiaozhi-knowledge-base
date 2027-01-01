"""Hybrid 6-slot alarm schedule persistence (SQLite & PostgreSQL with RLS) for Clova ON+."""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

from xiaozhi.core.utils import normalize_mac_address, utc_now
from xiaozhi.services.clova_alarm_service import CLOVA_ALARM_PRESETS, get_clova_alarm_preset

CLOVA_ALARM_MAX_SLOTS = 6
CLOVA_ALARM_MIN_DURATION_SEC = 5
CLOVA_ALARM_MAX_DURATION_SEC = 300  # Max 5 minutes
CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC = 25200  # WIB UTC+7
CLOVA_ALARM_SOUND_SOURCES: tuple[str, ...] = ("preset", "playlist")

CLOVA_ALARM_DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
CLOVA_ALARM_DAY_LABELS: Dict[str, str] = {
    "mon": "Senin",
    "tue": "Selasa",
    "wed": "Rabu",
    "thu": "Kamis",
    "fri": "Jumat",
    "sat": "Sabtu",
    "sun": "Minggu",
}
_DEFAULT_SLOT_TIMES: tuple[str, ...] = ("05:00", "07:00", "12:00", "15:00", "18:00", "21:00")
_HHMM_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")


class ClovaAlarmConflictError(ValueError):
    """Raised when enabling/saving an alarm overlaps a day already claimed by another active slot."""


def parse_alarm_days(raw_days: Any) -> List[str]:
    """Normalize day selection (list or comma-separated string) into canonical mon..sun order."""
    if raw_days is None:
        items: Iterable[str] = ()
    elif isinstance(raw_days, str):
        items = raw_days.split(",")
    elif isinstance(raw_days, (list, tuple, set)):
        items = (str(x) for x in raw_days)
    else:
        raise ValueError("Format hari tidak valid.")

    seen = {str(item).strip().lower() for item in items if str(item).strip()}
    unknown = seen - set(CLOVA_ALARM_DAYS)
    if unknown:
        raise ValueError(f"Nama hari tidak dikenal: {', '.join(sorted(unknown))}")
    return [d for d in CLOVA_ALARM_DAYS if d in seen]


def _clean_alarm_mac(mac: str) -> str:
    raw = (mac or "").strip()
    if not raw:
        return ""
    return normalize_mac_address(raw) or ""


def _fmt_ts(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def _clean_sound_source(raw: Any) -> str:
    val = str(raw or "preset").strip().lower()
    if val not in CLOVA_ALARM_SOUND_SOURCES:
        return "preset"
    return val


def _default_slot_dict(slot_no: int) -> Dict[str, Any]:
    idx = slot_no - 1
    preset = CLOVA_ALARM_PRESETS[idx % len(CLOVA_ALARM_PRESETS)]
    return {
        "slot_no": slot_no,
        "enabled": False,
        "label": f"Alarm {slot_no}",
        "days": list(CLOVA_ALARM_DAYS),
        "days_csv": ",".join(CLOVA_ALARM_DAYS),
        "time_hhmm": _DEFAULT_SLOT_TIMES[idx % len(_DEFAULT_SLOT_TIMES)],
        "preset_id": preset["id"],
        "preset_label": preset["label"],
        "preset_icon": preset["icon"],
        "sound_source": "preset",
        "playlist_video_id": "",
        "playlist_title": "",
        "duration_sec": 60,
        "tz_offset_sec": CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC,
        "updated_at": "",
    }


def _row_to_alarm_dict(row: Dict[str, Any]) -> Dict[str, Any]:
    slot_no = int(row["slot_no"])
    preset = get_clova_alarm_preset(str(row["preset_id"] or "classic_bell")) or CLOVA_ALARM_PRESETS[0]
    days = parse_alarm_days(row.get("days_csv") or "")
    if not days:
        days = list(CLOVA_ALARM_DAYS)
    sound_source = _clean_sound_source(row.get("sound_source"))
    pl_vid = str(row.get("playlist_video_id") or "").strip()
    pl_title = str(row.get("playlist_title") or "").strip()
    if sound_source == "playlist" and not pl_vid:
        sound_source = "preset"
    return {
        "slot_no": slot_no,
        "enabled": bool(row["enabled"]),
        "label": str(row.get("label") or "").strip() or f"Alarm {slot_no}",
        "days": days,
        "days_csv": ",".join(days),
        "time_hhmm": str(row.get("time_hhmm") or "07:00"),
        "preset_id": preset["id"],
        "preset_label": preset["label"],
        "preset_icon": preset["icon"],
        "sound_source": sound_source,
        "playlist_video_id": pl_vid,
        "playlist_title": pl_title,
        "duration_sec": int(row.get("duration_sec") or 60),
        "tz_offset_sec": int(row.get("tz_offset_sec") or CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC),
        "updated_at": _fmt_ts(row.get("updated_at")),
    }


def _build_full_alarm_slots(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_slot = {int(r["slot_no"]): _row_to_alarm_dict(r) for r in rows if 1 <= int(r["slot_no"]) <= CLOVA_ALARM_MAX_SLOTS}
    return [by_slot.get(slot_no, _default_slot_dict(slot_no)) for slot_no in range(1, CLOVA_ALARM_MAX_SLOTS + 1)]


def normalize_alarm_slot_input(
    slot_no: int,
    *,
    enabled: Any,
    label: Any = "",
    days: Any = None,
    time_hhmm: Any = "07:00",
    preset_id: Any = "classic_bell",
    sound_source: Any = "preset",
    playlist_video_id: Any = "",
    playlist_title: Any = "",
    duration_sec: Any = 60,
    tz_offset_sec: Any = CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC,
) -> Dict[str, Any]:
    """Validate and normalize user-submitted Clova alarm schedule fields."""
    try:
        slot = int(slot_no)
    except (TypeError, ValueError) as exc:
        raise ValueError("Slot alarm harus antara 1 sampai 6.") from exc
    if slot < 1 or slot > CLOVA_ALARM_MAX_SLOTS:
        raise ValueError("Slot alarm harus antara 1 sampai 6.")

    is_enabled = bool(enabled)
    clean_label = re.sub(r"[\r\n\t]+", " ", str(label or "")).strip()[:40]
    if not clean_label:
        clean_label = f"Alarm {slot}"

    days_list = parse_alarm_days(days)
    if is_enabled and not days_list:
        raise ValueError("Pilih minimal 1 hari sebelum mengaktifkan alarm.")
    if not days_list:
        days_list = list(CLOVA_ALARM_DAYS)

    hhmm = str(time_hhmm or "").strip()
    if not _HHMM_RE.match(hhmm):
        raise ValueError("Format jam alarm tidak valid (gunakan HH:MM, contoh 07:00).")

    preset = get_clova_alarm_preset(str(preset_id or "").strip().lower())
    if not preset:
        raise ValueError("Suara alarm tidak dikenal.")

    src = str(sound_source or "preset").strip().lower()
    if src not in CLOVA_ALARM_SOUND_SOURCES:
        raise ValueError("Sumber suara alarm tidak valid (harus 'preset' atau 'playlist').")

    clean_vid = str(playlist_video_id or "").strip()[:64]
    clean_pl_title = re.sub(r"[\r\n\t]+", " ", str(playlist_title or "")).strip()[:160]
    if src == "playlist":
        if not clean_vid:
            raise ValueError("Pilih salah satu lagu dari Playlist YouTube terlebih dahulu.")
        if clean_vid.lower().startswith("tt_") or clean_vid.lower().startswith("radio:"):
            raise ValueError("Alarm Playlist Direct hanya mendukung lagu YouTube (bukan TikTok/Radio via Server).")
        if not _YT_VIDEO_ID_RE.match(clean_vid):
            raise ValueError("ID lagu YouTube pada playlist tidak valid.")
        if not clean_pl_title:
            clean_pl_title = f"YouTube {clean_vid}"
    else:
        clean_vid = ""
        clean_pl_title = ""

    try:
        dur = int(duration_sec)
    except (TypeError, ValueError) as exc:
        raise ValueError("Durasi alarm harus berupa angka detik.") from exc
    if dur < CLOVA_ALARM_MIN_DURATION_SEC or dur > CLOVA_ALARM_MAX_DURATION_SEC:
        raise ValueError("Durasi alarm harus antara 5 detik hingga maksimal 5 menit (300 detik).")

    try:
        tz = int(tz_offset_sec)
    except (TypeError, ValueError):
        tz = CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC
    if tz < -43200 or tz > 50400:
        tz = CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC

    return {
        "slot_no": slot,
        "enabled": is_enabled,
        "label": clean_label,
        "days": days_list,
        "days_csv": ",".join(days_list),
        "time_hhmm": hhmm,
        "preset_id": preset["id"],
        "sound_source": src,
        "playlist_video_id": clean_vid,
        "playlist_title": clean_pl_title,
        "duration_sec": dur,
        "tz_offset_sec": tz,
    }


def check_clova_alarm_day_conflict(
    existing_rows: Iterable[Dict[str, Any]],
    *,
    target_slot: int,
    enabled: bool,
    days_list: List[str],
    time_hhmm: str = "",
) -> None:
    """Enforce rule: multiple alarms per day are allowed as long as (day + time_hhmm) do not collide."""
    if not enabled:
        return
    day_set = set(days_list)
    clean_time = str(time_hhmm or "").strip()
    for row in existing_rows:
        other_slot = int(row["slot_no"])
        if other_slot == target_slot or not bool(row.get("enabled")):
            continue
        other_time = str(row.get("time_hhmm") or "").strip()
        if clean_time and other_time != clean_time:
            continue
        other_days = set(parse_alarm_days(row.get("days_csv") or ""))
        overlap = [d for d in CLOVA_ALARM_DAYS if d in day_set and d in other_days]
        if overlap:
            names = ", ".join(CLOVA_ALARM_DAY_LABELS[d] for d in overlap)
            raise ClovaAlarmConflictError(
                f"Bentrok jadwal! Hari {names} pada jam {other_time} WIB sudah dipakai oleh Slot {other_slot}. "
                "Gunakan jam berbeda atau hari berbeda."
            )


class SQLiteClovaAlarmMixin:
    def _init_clova_alarms(self) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clova_alarm_schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    mac TEXT NOT NULL DEFAULT '',
                    slot_no INTEGER NOT NULL CHECK (slot_no BETWEEN 1 AND 6),
                    enabled INTEGER NOT NULL DEFAULT 0,
                    label TEXT NOT NULL DEFAULT '',
                    days_csv TEXT NOT NULL DEFAULT 'mon,tue,wed,thu,fri,sat,sun',
                    time_hhmm TEXT NOT NULL DEFAULT '07:00',
                    preset_id TEXT NOT NULL DEFAULT 'classic_bell',
                    sound_source TEXT NOT NULL DEFAULT 'preset',
                    playlist_video_id TEXT NOT NULL DEFAULT '',
                    playlist_title TEXT NOT NULL DEFAULT '',
                    duration_sec INTEGER NOT NULL DEFAULT 60 CHECK (duration_sec BETWEEN 5 AND 300),
                    tz_offset_sec INTEGER NOT NULL DEFAULT 25200,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (owner_id, mac, slot_no)
                )
                """
            )
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(clova_alarm_schedules)").fetchall()}
            if "mac" not in cols:
                conn.executescript(
                    """
                    CREATE TABLE clova_alarm_schedules_v2 (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        mac TEXT NOT NULL DEFAULT '',
                        slot_no INTEGER NOT NULL CHECK (slot_no BETWEEN 1 AND 6),
                        enabled INTEGER NOT NULL DEFAULT 0,
                        label TEXT NOT NULL DEFAULT '',
                        days_csv TEXT NOT NULL DEFAULT 'mon,tue,wed,thu,fri,sat,sun',
                        time_hhmm TEXT NOT NULL DEFAULT '07:00',
                        preset_id TEXT NOT NULL DEFAULT 'classic_bell',
                        sound_source TEXT NOT NULL DEFAULT 'preset',
                        playlist_video_id TEXT NOT NULL DEFAULT '',
                        playlist_title TEXT NOT NULL DEFAULT '',
                        duration_sec INTEGER NOT NULL DEFAULT 60 CHECK (duration_sec BETWEEN 5 AND 300),
                        tz_offset_sec INTEGER NOT NULL DEFAULT 25200,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE (owner_id, mac, slot_no)
                    );
                    INSERT INTO clova_alarm_schedules_v2
                        (id, owner_id, mac, slot_no, enabled, label, days_csv, time_hhmm, preset_id, duration_sec, tz_offset_sec, updated_at)
                    SELECT id, owner_id, '', slot_no, enabled, label, days_csv, time_hhmm, preset_id, duration_sec, tz_offset_sec, updated_at
                    FROM clova_alarm_schedules;
                    DROP TABLE clova_alarm_schedules;
                    ALTER TABLE clova_alarm_schedules_v2 RENAME TO clova_alarm_schedules;
                    """
                )
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(clova_alarm_schedules)").fetchall()}
            if "sound_source" not in cols:
                conn.execute("ALTER TABLE clova_alarm_schedules ADD COLUMN sound_source TEXT NOT NULL DEFAULT 'preset'")
            if "playlist_video_id" not in cols:
                conn.execute("ALTER TABLE clova_alarm_schedules ADD COLUMN playlist_video_id TEXT NOT NULL DEFAULT ''")
            if "playlist_title" not in cols:
                conn.execute("ALTER TABLE clova_alarm_schedules ADD COLUMN playlist_title TEXT NOT NULL DEFAULT ''")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_clova_alarm_owner_mac ON clova_alarm_schedules(owner_id, mac, enabled)"
            )

    def list_clova_alarm_schedules(self, owner_id: int, mac: str = "") -> List[Dict[str, Any]]:
        oid = int(owner_id)
        norm_mac = _clean_alarm_mac(mac)
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                   sound_source, playlist_video_id, playlist_title,
                   duration_sec, tz_offset_sec, updated_at
            FROM clova_alarm_schedules
            WHERE owner_id = ? AND mac = ?
            ORDER BY slot_no ASC
            """,
            (oid, norm_mac),
        ).fetchall()
        if norm_mac and not rows:
            has_named = conn.execute(
                "SELECT 1 FROM clova_alarm_schedules WHERE owner_id = ? AND mac <> '' LIMIT 1",
                (oid,),
            ).fetchone()
            if not has_named:
                rows = conn.execute(
                    """
                    SELECT slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                           sound_source, playlist_video_id, playlist_title,
                           duration_sec, tz_offset_sec, updated_at
                    FROM clova_alarm_schedules
                    WHERE owner_id = ? AND mac = ''
                    ORDER BY slot_no ASC
                    """,
                    (oid,),
                ).fetchall()
        return _build_full_alarm_slots([dict(r) for r in rows])

    def save_clova_alarm_slot(
        self, owner_id: int, slot_no: int, payload: Dict[str, Any], mac: str = ""
    ) -> List[Dict[str, Any]]:
        oid = int(owner_id)
        norm_mac = _clean_alarm_mac(mac)
        norm = normalize_alarm_slot_input(
            slot_no,
            enabled=payload.get("enabled", False),
            label=payload.get("label", ""),
            days=payload.get("days"),
            time_hhmm=payload.get("time_hhmm", "07:00"),
            preset_id=payload.get("preset_id", "classic_bell"),
            sound_source=payload.get("sound_source", "preset"),
            playlist_video_id=payload.get("playlist_video_id", ""),
            playlist_title=payload.get("playlist_title", ""),
            duration_sec=payload.get("duration_sec", 60),
            tz_offset_sec=payload.get("tz_offset_sec", CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC),
        )
        conn = self._get_conn()
        now = utc_now()
        with conn:
            if norm_mac:
                has_any_named = conn.execute(
                    "SELECT 1 FROM clova_alarm_schedules WHERE owner_id = ? AND mac <> '' LIMIT 1",
                    (oid,),
                ).fetchone()
                if not has_any_named:
                    conn.execute(
                        "UPDATE clova_alarm_schedules SET mac = ? WHERE owner_id = ? AND mac = ''",
                        (norm_mac, oid),
                    )
            existing = conn.execute(
                "SELECT slot_no, enabled, days_csv, time_hhmm FROM clova_alarm_schedules WHERE owner_id = ? AND mac = ?",
                (oid, norm_mac),
            ).fetchall()
            check_clova_alarm_day_conflict(
                [dict(r) for r in existing],
                target_slot=norm["slot_no"],
                enabled=norm["enabled"],
                days_list=norm["days"],
                time_hhmm=norm["time_hhmm"],
            )
            conn.execute(
                """
                INSERT INTO clova_alarm_schedules
                    (owner_id, mac, slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                     sound_source, playlist_video_id, playlist_title, duration_sec, tz_offset_sec, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, mac, slot_no) DO UPDATE SET
                    enabled = excluded.enabled,
                    label = excluded.label,
                    days_csv = excluded.days_csv,
                    time_hhmm = excluded.time_hhmm,
                    preset_id = excluded.preset_id,
                    sound_source = excluded.sound_source,
                    playlist_video_id = excluded.playlist_video_id,
                    playlist_title = excluded.playlist_title,
                    duration_sec = excluded.duration_sec,
                    tz_offset_sec = excluded.tz_offset_sec,
                    updated_at = excluded.updated_at
                """,
                (
                    oid,
                    norm_mac,
                    norm["slot_no"],
                    1 if norm["enabled"] else 0,
                    norm["label"],
                    norm["days_csv"],
                    norm["time_hhmm"],
                    norm["preset_id"],
                    norm["sound_source"],
                    norm["playlist_video_id"],
                    norm["playlist_title"],
                    norm["duration_sec"],
                    norm["tz_offset_sec"],
                    now,
                ),
            )
        return self.list_clova_alarm_schedules(oid, mac=norm_mac)


class PostgresClovaAlarmMixin:
    def list_clova_alarm_schedules(self, owner_id: int, mac: str = "") -> List[Dict[str, Any]]:
        oid = int(owner_id)
        norm_mac = _clean_alarm_mac(mac)
        with self._get_resource_conn(oid) as conn:
            rows = conn.execute(
                """
                SELECT slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                       sound_source, playlist_video_id, playlist_title,
                       duration_sec, tz_offset_sec, updated_at
                FROM public.clova_alarm_schedules
                WHERE owner_id = %s AND mac = %s
                ORDER BY slot_no ASC
                """,
                (oid, norm_mac),
            ).fetchall()
            if norm_mac and not rows:
                has_named = conn.execute(
                    "SELECT 1 FROM public.clova_alarm_schedules WHERE owner_id = %s AND mac <> '' LIMIT 1",
                    (oid,),
                ).fetchone()
                if not has_named:
                    rows = conn.execute(
                        """
                        SELECT slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                               sound_source, playlist_video_id, playlist_title,
                               duration_sec, tz_offset_sec, updated_at
                        FROM public.clova_alarm_schedules
                        WHERE owner_id = %s AND mac = ''
                        ORDER BY slot_no ASC
                        """,
                        (oid,),
                    ).fetchall()
        return _build_full_alarm_slots(rows)

    def save_clova_alarm_slot(
        self, owner_id: int, slot_no: int, payload: Dict[str, Any], mac: str = ""
    ) -> List[Dict[str, Any]]:
        oid = int(owner_id)
        norm_mac = _clean_alarm_mac(mac)
        norm = normalize_alarm_slot_input(
            slot_no,
            enabled=payload.get("enabled", False),
            label=payload.get("label", ""),
            days=payload.get("days"),
            time_hhmm=payload.get("time_hhmm", "07:00"),
            preset_id=payload.get("preset_id", "classic_bell"),
            sound_source=payload.get("sound_source", "preset"),
            playlist_video_id=payload.get("playlist_video_id", ""),
            playlist_title=payload.get("playlist_title", ""),
            duration_sec=payload.get("duration_sec", 60),
            tz_offset_sec=payload.get("tz_offset_sec", CLOVA_ALARM_DEFAULT_TZ_OFFSET_SEC),
        )
        with self._get_resource_conn(oid) as conn:
            if norm_mac:
                has_any_named = conn.execute(
                    "SELECT 1 FROM public.clova_alarm_schedules WHERE owner_id = %s AND mac <> '' LIMIT 1",
                    (oid,),
                ).fetchone()
                if not has_any_named:
                    conn.execute(
                        "UPDATE public.clova_alarm_schedules SET mac = %s WHERE owner_id = %s AND mac = ''",
                        (norm_mac, oid),
                    )
            existing = conn.execute(
                """
                SELECT slot_no, enabled, days_csv, time_hhmm
                FROM public.clova_alarm_schedules
                WHERE owner_id = %s AND mac = %s
                FOR UPDATE
                """,
                (oid, norm_mac),
            ).fetchall()
            check_clova_alarm_day_conflict(
                existing,
                target_slot=norm["slot_no"],
                enabled=norm["enabled"],
                days_list=norm["days"],
                time_hhmm=norm["time_hhmm"],
            )
            conn.execute(
                """
                INSERT INTO public.clova_alarm_schedules
                    (owner_id, mac, slot_no, enabled, label, days_csv, time_hhmm, preset_id,
                     sound_source, playlist_video_id, playlist_title, duration_sec, tz_offset_sec, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (owner_id, mac, slot_no) DO UPDATE SET
                    enabled = EXCLUDED.enabled,
                    label = EXCLUDED.label,
                    days_csv = EXCLUDED.days_csv,
                    time_hhmm = EXCLUDED.time_hhmm,
                    preset_id = EXCLUDED.preset_id,
                    sound_source = EXCLUDED.sound_source,
                    playlist_video_id = EXCLUDED.playlist_video_id,
                    playlist_title = EXCLUDED.playlist_title,
                    duration_sec = EXCLUDED.duration_sec,
                    tz_offset_sec = EXCLUDED.tz_offset_sec,
                    updated_at = NOW()
                """,
                (
                    oid,
                    norm_mac,
                    norm["slot_no"],
                    norm["enabled"],
                    norm["label"],
                    norm["days_csv"],
                    norm["time_hhmm"],
                    norm["preset_id"],
                    norm["sound_source"],
                    norm["playlist_video_id"],
                    norm["playlist_title"],
                    norm["duration_sec"],
                    norm["tz_offset_sec"],
                ),
            )
            conn.commit()
        return self.list_clova_alarm_schedules(oid, mac=norm_mac)
