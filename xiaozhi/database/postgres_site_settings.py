"""Global, publicly readable site settings with admin-only writes."""

from xiaozhi.services.flasher_tutorial import DEFAULT_TUTORIAL_VIDEO_ID, validate_tutorial_video_id


class PostgresSiteSettingsMixin:
    def get_flasher_tutorial_video_id(self) -> str:
        with self._get_resource_conn() as conn:
            row = conn.execute(
                "SELECT value FROM public.site_settings WHERE key = %s",
                ("web_flasher_tutorial_video_id",),
            ).fetchone()
        return row["value"] if row else DEFAULT_TUTORIAL_VIDEO_ID

    def set_flasher_tutorial_video_id(self, video_id: str, admin_user: dict) -> None:
        validate_tutorial_video_id(video_id)
        if str((admin_user or {}).get("role", "")).lower() != "admin":
            raise PermissionError("Hanya admin yang dapat mengubah video tutorial.")
        with self._get_resource_conn(role="admin") as conn:
            conn.execute(
                """
                INSERT INTO public.site_settings (key, value, updated_by)
                VALUES (%s, %s, %s)
                ON CONFLICT (key) DO UPDATE SET
                    value = EXCLUDED.value,
                    updated_at = now(),
                    updated_by = EXCLUDED.updated_by
                """,
                ("web_flasher_tutorial_video_id", video_id, admin_user.get("username", "admin")),
            )
            conn.commit()
