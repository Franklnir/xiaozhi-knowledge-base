"""Store the editable Web Flasher tutorial video with admin-only writes."""

from alembic import op


revision = "0021_web_flasher_tutorial"
down_revision = "0020_fix_board_release_rls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE public.site_settings (
            key text PRIMARY KEY,
            value text NOT NULL,
            updated_at timestamptz NOT NULL DEFAULT now(),
            updated_by text NOT NULL DEFAULT 'system',
            CONSTRAINT ck_flasher_tutorial_video_id CHECK (
                key <> 'web_flasher_tutorial_video_id'
                OR value = ''
                OR value ~ '^[A-Za-z0-9_-]{11}$'
            )
        );
        INSERT INTO public.site_settings (key, value)
        VALUES ('web_flasher_tutorial_video_id', '30IZmERCWH8');

        ALTER TABLE public.site_settings ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.site_settings FORCE ROW LEVEL SECURITY;
        CREATE POLICY p_site_settings_read ON public.site_settings
            FOR SELECT TO app_tenant_role USING (true);
        CREATE POLICY p_site_settings_admin_insert ON public.site_settings
            FOR INSERT TO app_tenant_role
            WITH CHECK (public.app_is_admin_or_system());
        CREATE POLICY p_site_settings_admin_update ON public.site_settings
            FOR UPDATE TO app_tenant_role
            USING (public.app_is_admin_or_system())
            WITH CHECK (public.app_is_admin_or_system());
        GRANT SELECT, INSERT, UPDATE ON public.site_settings TO app_tenant_role;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE public.site_settings")
