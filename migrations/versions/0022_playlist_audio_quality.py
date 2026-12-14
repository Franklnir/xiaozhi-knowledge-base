"""Add per-track audio_quality column on user_playlists."""

from alembic import op


revision = "0022_playlist_audio_quality"
down_revision = "0021_web_flasher_tutorial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.user_playlists
        ADD COLUMN IF NOT EXISTS audio_quality VARCHAR(16) NOT NULL DEFAULT '24k';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.user_playlists
        DROP COLUMN IF EXISTS audio_quality;
        """
    )
