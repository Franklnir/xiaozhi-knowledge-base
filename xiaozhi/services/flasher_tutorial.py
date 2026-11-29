"""Validate the public Web Flasher tutorial without trusting embed URLs."""

import re
from urllib.parse import parse_qs, urlsplit


DEFAULT_TUTORIAL_VIDEO_ID = "30IZmERCWH8"
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}


def parse_tutorial_video_url(raw_url: str) -> str:
    """Return a YouTube video ID, or an empty ID when the tutorial is disabled."""
    url = (raw_url or "").strip()
    if not url:
        return ""
    if len(url) > 2048:
        raise ValueError("Tautan video terlalu panjang.")

    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port:
            raise ValueError
    except ValueError as exc:
        raise ValueError("Gunakan tautan HTTPS YouTube yang valid.") from exc

    if host in _SHORT_HOSTS:
        video_id = parsed.path.strip("/")
    elif host in _YOUTUBE_HOSTS:
        if parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        elif parsed.path.startswith(("/shorts/", "/live/", "/embed/")):
            video_id = parsed.path.split("/", 2)[2]
        else:
            video_id = ""
    else:
        video_id = ""

    if not _VIDEO_ID.fullmatch(video_id):
        raise ValueError("Tautan harus menuju satu video YouTube yang valid.")
    return video_id


def tutorial_video_url(video_id: str) -> str:
    """Build the admin-facing link only from a validated stored ID."""
    return f"https://youtu.be/{video_id}" if _VIDEO_ID.fullmatch(video_id or "") else ""


def validate_tutorial_video_id(video_id: str) -> None:
    if video_id and not tutorial_video_url(video_id):
        raise ValueError("ID video tutorial tidak valid.")


def get_tutorial_video_id(store) -> str:
    """Read the saved ID; ignore malformed data before it reaches an iframe."""
    video_id = store.get_flasher_tutorial_video_id() if store else DEFAULT_TUTORIAL_VIDEO_ID
    return video_id if not video_id or tutorial_video_url(video_id) else ""
