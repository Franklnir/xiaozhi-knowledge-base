"""Add Direct YouTube playlist alarm sound fields to clova_alarm_schedules."""

from alembic import op

revision = "0027_clova_alarm_playlist_direct"
down_revision = "0026_drop_marketplace_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.clova_alarm_schedules
            ADD COLUMN IF NOT EXISTS sound_source VARCHAR(16) NOT NULL DEFAULT 'preset',
            ADD COLUMN IF NOT EXISTS playlist_video_id VARCHAR(64) NOT NULL DEFAULT '',
            ADD COLUMN IF NOT EXISTS playlist_title VARCHAR(180) NOT NULL DEFAULT '';

        ALTER TABLE public.clova_alarm_schedules
            DROP CONSTRAINT IF EXISTS ck_clova_alarm_sound_source;

        ALTER TABLE public.clova_alarm_schedules
            ADD CONSTRAINT ck_clova_alarm_sound_source
            CHECK (sound_source IN ('preset', 'playlist'));
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.clova_alarm_schedules
            DROP CONSTRAINT IF EXISTS ck_clova_alarm_sound_source;
        ALTER TABLE public.clova_alarm_schedules
            DROP COLUMN IF EXISTS playlist_title,
            DROP COLUMN IF EXISTS playlist_video_id,
            DROP COLUMN IF EXISTS sound_source;
        """
    )
