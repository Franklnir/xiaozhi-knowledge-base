"""Add Clova ON+ 6-slot alarm schedules table with forced tenant RLS."""

from alembic import op

revision = "0023_clova_alarm_schedules"
down_revision = "0022_playlist_audio_quality"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.clova_alarm_schedules (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            owner_id BIGINT NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            slot_no SMALLINT NOT NULL CHECK (slot_no BETWEEN 1 AND 6),
            enabled BOOLEAN NOT NULL DEFAULT FALSE,
            label VARCHAR(64) NOT NULL DEFAULT '',
            days_csv VARCHAR(32) NOT NULL DEFAULT 'mon,tue,wed,thu,fri,sat,sun',
            time_hhmm VARCHAR(5) NOT NULL DEFAULT '07:00'
                CHECK (time_hhmm ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
            preset_id VARCHAR(32) NOT NULL DEFAULT 'classic_bell'
                CHECK (preset_id IN (
                    'classic_bell',
                    'digital_beep',
                    'morning_chime',
                    'siren_alert',
                    'doorbell_dingdong',
                    'mosque_chime'
                )),
            duration_sec INTEGER NOT NULL DEFAULT 60
                CHECK (duration_sec BETWEEN 5 AND 300),
            tz_offset_sec INTEGER NOT NULL DEFAULT 25200
                CHECK (tz_offset_sec BETWEEN -43200 AND 50400),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (owner_id, slot_no)
        );

        CREATE INDEX idx_clova_alarm_owner
            ON public.clova_alarm_schedules(owner_id, enabled);

        ALTER TABLE public.clova_alarm_schedules ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.clova_alarm_schedules FORCE ROW LEVEL SECURITY;

        GRANT SELECT, INSERT, UPDATE, DELETE ON public.clova_alarm_schedules TO app_tenant_role;
        GRANT USAGE, SELECT ON SEQUENCE public.clova_alarm_schedules_id_seq TO app_tenant_role;

        CREATE POLICY own_clova_alarms ON public.clova_alarm_schedules
            FOR ALL TO app_tenant_role
            USING (owner_id = public.app_current_user_id() OR public.app_is_admin_or_system())
            WITH CHECK (owner_id = public.app_current_user_id() OR public.app_is_admin_or_system());
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.clova_alarm_schedules;")
