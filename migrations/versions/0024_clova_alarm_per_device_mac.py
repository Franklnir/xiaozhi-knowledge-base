"""Scope Clova ON+ 6-slot alarm schedules strictly per owner and device MAC."""

from alembic import op

revision = "0024_clova_alarm_per_device_mac"
down_revision = "0023_clova_alarm_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.clova_alarm_schedules
            ADD COLUMN IF NOT EXISTS mac VARCHAR(32) NOT NULL DEFAULT '';

        ALTER TABLE public.clova_alarm_schedules
            DROP CONSTRAINT IF EXISTS clova_alarm_schedules_owner_id_slot_no_key;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_clova_alarm_owner_mac_slot
            ON public.clova_alarm_schedules(owner_id, mac, slot_no);

        CREATE INDEX IF NOT EXISTS idx_clova_alarm_owner_mac
            ON public.clova_alarm_schedules(owner_id, mac, enabled);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS public.idx_clova_alarm_owner_mac;
        DROP INDEX IF EXISTS public.uq_clova_alarm_owner_mac_slot;
        DELETE FROM public.clova_alarm_schedules a
        USING public.clova_alarm_schedules b
        WHERE a.id < b.id AND a.owner_id = b.owner_id AND a.slot_no = b.slot_no;
        ALTER TABLE public.clova_alarm_schedules
            DROP COLUMN IF EXISTS mac;
        ALTER TABLE public.clova_alarm_schedules
            ADD CONSTRAINT clova_alarm_schedules_owner_id_slot_no_key UNIQUE (owner_id, slot_no);
        """
    )
