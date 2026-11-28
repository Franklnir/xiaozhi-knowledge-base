"""Let the scoped reminder worker complete due reminders under forced RLS."""

from alembic import op

revision = "0019_fix_reminder_completion_rls"
down_revision = "0018_trial_youtube_feature"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.complete_due_reminder(reminder_id text, delivered_at timestamptz)
        RETURNS void LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public AS $$
        DECLARE previous_admin text := current_setting('app.is_admin', true);
        BEGIN
            PERFORM set_config('app.is_admin', 'true', true);
            UPDATE public.reminders SET status = 'sent', sent_at = delivered_at
            WHERE id = reminder_id AND status = 'processing' AND scheduled_at <= CURRENT_TIMESTAMP;
            PERFORM set_config('app.is_admin', COALESCE(previous_admin, ''), true);
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.complete_due_reminder(reminder_id text, delivered_at timestamptz)
        RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            UPDATE public.reminders SET status = 'sent', sent_at = delivered_at
            WHERE id = reminder_id AND status = 'processing' AND scheduled_at <= CURRENT_TIMESTAMP;
        $$;
    """)
