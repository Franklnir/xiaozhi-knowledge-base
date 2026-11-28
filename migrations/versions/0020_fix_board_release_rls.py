"""Keep board release owner-scoped while allowing it under forced RLS."""

from alembic import op

revision = "0020_fix_board_release_rls"
down_revision = "0019_fix_reminder_completion_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.release_owned_boards(mac text, released_at timestamptz)
        RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public AS $$
        DECLARE previous_admin text := current_setting('app.is_admin', true);
        DECLARE released_count integer;
        BEGIN
            PERFORM set_config('app.is_admin', 'true', true);
            WITH released AS (
                UPDATE public.registered_devices
                SET owner_id = NULL, status = 'DETACHED', last_active_at = released_at
                WHERE owner_id = public.app_current_user_id() AND (
                    mac IS NULL OR lower(translate(device_id, ':-', '')) = lower(translate(mac, ':-', ''))
                )
                RETURNING 1
            )
            SELECT count(*)::integer INTO released_count FROM released;
            PERFORM set_config('app.is_admin', COALESCE(previous_admin, ''), true);
            RETURN released_count;
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.release_owned_boards(mac text, released_at timestamptz)
        RETURNS integer LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
            WITH released AS (
                UPDATE public.registered_devices
                SET owner_id = NULL, status = 'DETACHED', last_active_at = released_at
                WHERE owner_id = public.app_current_user_id() AND (
                    mac IS NULL OR lower(translate(device_id, ':-', '')) = lower(translate(mac, ':-', ''))
                )
                RETURNING 1
            )
            SELECT count(*)::integer FROM released;
        $$;
    """)
