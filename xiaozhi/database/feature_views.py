"""Backend-independent view of a user's feature settings."""

from typing import Any, Dict


def user_feature_summary(settings: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "youtube_music": settings.get("youtube_music_enabled", True),
        "virtual_smarthome": settings.get("virtual_smarthome_enabled", True),
        "is_trial": settings.get("is_trial", False),
        "trial_plays_max": settings.get("trial_plays_max", 0),
        "trial_plays_used": settings.get("trial_plays_used", 0),
        "trial_unlocked_at": settings.get("trial_unlocked_at"),
    }
