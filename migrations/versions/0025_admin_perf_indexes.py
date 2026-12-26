"""Add created_at indexes for fast admin activity queries and retention cleanup."""

from alembic import op

revision = "0025_admin_perf_indexes"
down_revision = "0024_clova_alarm_per_device_mac"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_chat_history_created_at
            ON public.chat_history (created_at DESC);

        CREATE INDEX IF NOT EXISTS idx_audio_queue_created_at
            ON public.audio_queue (created_at DESC);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS public.idx_audio_queue_created_at;
        DROP INDEX IF EXISTS public.idx_chat_history_created_at;
        """
    )
