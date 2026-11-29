"""SQLite persistence for the public Web Flasher tutorial setting."""

from xiaozhi.services.flasher_tutorial import DEFAULT_TUTORIAL_VIDEO_ID, validate_tutorial_video_id


class SQLiteSiteSettingsMixin:
    def _init_site_settings(self) -> None:
        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS site_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_by TEXT NOT NULL DEFAULT 'system'
                )
                """
            )
            conn.execute(
                "INSERT OR IGNORE INTO site_settings (key, value) VALUES (?, ?)",
                ("web_flasher_tutorial_video_id", DEFAULT_TUTORIAL_VIDEO_ID),
            )

    def get_flasher_tutorial_video_id(self) -> str:
        row = self._get_conn().execute(
            "SELECT value FROM site_settings WHERE key = ?",
            ("web_flasher_tutorial_video_id",),
        ).fetchone()
        return row["value"] if row else DEFAULT_TUTORIAL_VIDEO_ID

    def set_flasher_tutorial_video_id(self, video_id: str, admin_user: dict) -> None:
        validate_tutorial_video_id(video_id)
        if str((admin_user or {}).get("role", "")).lower() != "admin":
            raise PermissionError("Hanya admin yang dapat mengubah video tutorial.")
        conn = self._get_conn()
        with conn:
            conn.execute(
                """
                INSERT INTO site_settings (key, value, updated_by)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP,
                    updated_by = excluded.updated_by
                """,
                ("web_flasher_tutorial_video_id", video_id, admin_user.get("username", "admin")),
            )
