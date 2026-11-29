"""JSON store persistence for the public Web Flasher tutorial setting."""

from xiaozhi.services.flasher_tutorial import DEFAULT_TUTORIAL_VIDEO_ID, validate_tutorial_video_id


class HFSiteSettingsMixin:
    def get_flasher_tutorial_video_id(self) -> str:
        with self._lock:
            settings = self._load().get("site_settings", {})
            return settings.get("web_flasher_tutorial_video_id", DEFAULT_TUTORIAL_VIDEO_ID)

    def set_flasher_tutorial_video_id(self, video_id: str, admin_user: dict) -> None:
        validate_tutorial_video_id(video_id)
        if str((admin_user or {}).get("role", "")).lower() != "admin":
            raise PermissionError("Hanya admin yang dapat mengubah video tutorial.")
        with self._lock:
            data = self._load()
            data.setdefault("site_settings", {})["web_flasher_tutorial_video_id"] = video_id
            self._commit(data, "Update Web Flasher tutorial")
