"""Secure audit_logs and users tables with Row-Level Security (RLS) and privilege hardening.

1. audit_logs:
   - Enable & force RLS
   - Grant SELECT and INSERT to app_tenant_role (for activity logging)
   - Revoke UPDATE, DELETE, TRUNCATE from app_tenant_role (immutable audit trail)
   - Policy: Users can only SELECT their own audit logs (actor_user_id = app_current_user_id()), Admin can SELECT all
   - Policy: Services can INSERT audit logs with CHECK (actor_user_id = app_current_user_id() OR app_is_admin_or_system())
   - Policy: Only Admin can DELETE audit logs
   - Trigger: Block any UPDATE to guarantee audit logs are immutable

2. users:
   - Enable RLS for tenant connections
   - Revoke DELETE from app_tenant_role
   - Policy: Users can only SELECT their own row (id = app_current_user_id() OR app_is_admin_or_system())
   - Policy: Users can only UPDATE their own row (id = app_current_user_id() OR app_is_admin_or_system())
   - Trigger: Prevent privilege escalation (non-admin cannot change role or insert non-user role)
"""

from alembic import op

revision = "0017_secure_audit_and_users"
down_revision = "0016_research_retries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ── 1. AUDIT_LOGS HARDENING & RLS ──────────────────────────────────────────
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_tenant_role') THEN
                CREATE ROLE app_tenant_role NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
            END IF;
        END
        $$;

        -- Cabut izin mengubah dan menghapus catatan audit dari role pengguna biasa
        REVOKE UPDATE, DELETE, TRUNCATE ON public.audit_logs FROM app_tenant_role;
        REVOKE ALL ON public.audit_logs FROM PUBLIC;
        GRANT SELECT, INSERT ON public.audit_logs TO app_tenant_role;

        -- Aktifkan RLS ketat pada audit_logs
        ALTER TABLE public.audit_logs ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.audit_logs FORCE ROW LEVEL SECURITY;

        -- Hapus policy lama jika ada
        DROP POLICY IF EXISTS p_audit_logs_select ON public.audit_logs;
        DROP POLICY IF EXISTS p_audit_logs_insert ON public.audit_logs;
        DROP POLICY IF EXISTS p_audit_logs_delete ON public.audit_logs;

        -- Policy SELECT: Pengguna hanya bisa membaca riwayat audit miliknya, admin bisa membaca semua
        CREATE POLICY p_audit_logs_select ON public.audit_logs
            FOR SELECT
            USING (actor_user_id = public.app_current_user_id() OR public.app_is_admin_or_system());

        -- Policy INSERT: Layanan tetap bisa mencatat aktivitas pengguna atau sistem
        CREATE POLICY p_audit_logs_insert ON public.audit_logs
            FOR INSERT
            WITH CHECK (actor_user_id = public.app_current_user_id() OR public.app_is_admin_or_system());

        -- Policy DELETE: Hanya admin/sistem yang dapat membersihkan riwayat audit lama
        CREATE POLICY p_audit_logs_delete ON public.audit_logs
            FOR DELETE
            USING (public.app_is_admin_or_system());

        -- Trigger Immutability: Cegah modifikasi isi audit logs (append-only)
        CREATE OR REPLACE FUNCTION public.protect_audit_logs_immutability()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            RAISE EXCEPTION 'Catatan audit bersifat permanen dan tidak dapat diubah.' USING ERRCODE = '42501';
        END;
        $$;

        DROP TRIGGER IF EXISTS trg_protect_audit_logs_immutability ON public.audit_logs;
        CREATE TRIGGER trg_protect_audit_logs_immutability
            BEFORE UPDATE ON public.audit_logs
            FOR EACH ROW EXECUTE FUNCTION public.protect_audit_logs_immutability();
    """)

    # ── 2. USERS HARDENING & RLS ───────────────────────────────────────────────
    op.execute("""
        -- Cabut izin DELETE pengguna biasa
        REVOKE DELETE, TRUNCATE ON public.users FROM app_tenant_role;
        GRANT SELECT, UPDATE, INSERT ON public.users TO app_tenant_role;

        -- Aktifkan RLS pada tabel users untuk app_tenant_role
        ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS p_users_tenant_select ON public.users;
        DROP POLICY IF EXISTS p_users_tenant_update ON public.users;
        DROP POLICY IF EXISTS p_users_tenant_insert ON public.users;

        -- Policy SELECT: Tenant pengguna hanya bisa membaca profil dirinya sendiri, admin bisa membaca semua
        CREATE POLICY p_users_tenant_select ON public.users
            FOR SELECT TO app_tenant_role
            USING (id = public.app_current_user_id() OR public.app_is_admin_or_system());

        -- Policy UPDATE: Tenant pengguna hanya bisa mengupdate baris miliknya sendiri
        CREATE POLICY p_users_tenant_update ON public.users
            FOR UPDATE TO app_tenant_role
            USING (id = public.app_current_user_id() OR public.app_is_admin_or_system())
            WITH CHECK (id = public.app_current_user_id() OR public.app_is_admin_or_system());

        -- Policy INSERT: Registrasi akun baru oleh tenant
        CREATE POLICY p_users_tenant_insert ON public.users
            FOR INSERT TO app_tenant_role
            WITH CHECK (true);

        -- Trigger Proteksi Role: Mencegah pengguna biasa mengubah role dirinya menjadi admin
        CREATE OR REPLACE FUNCTION public.protect_user_role_escalation()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF CURRENT_USER = 'app_tenant_role' AND NOT public.app_is_admin_or_system() THEN
                IF (TG_OP = 'UPDATE' AND NEW.role IS DISTINCT FROM OLD.role) OR
                   (TG_OP = 'INSERT' AND NEW.role IS DISTINCT FROM 'user')
                THEN
                    RAISE EXCEPTION 'Hanya admin yang dapat mengubah role pengguna.' USING ERRCODE = '42501';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;

        DROP TRIGGER IF EXISTS trg_protect_user_role_escalation ON public.users;
        CREATE TRIGGER trg_protect_user_role_escalation
            BEFORE INSERT OR UPDATE ON public.users
            FOR EACH ROW EXECUTE FUNCTION public.protect_user_role_escalation();
    """)


def downgrade() -> None:
    op.execute("""
        DROP TRIGGER IF EXISTS trg_protect_user_role_escalation ON public.users;
        DROP FUNCTION IF EXISTS public.protect_user_role_escalation();

        DROP POLICY IF EXISTS p_users_tenant_select ON public.users;
        DROP POLICY IF EXISTS p_users_tenant_update ON public.users;
        DROP POLICY IF EXISTS p_users_tenant_insert ON public.users;
        ALTER TABLE public.users DISABLE ROW LEVEL SECURITY;

        DROP TRIGGER IF EXISTS trg_protect_audit_logs_immutability ON public.audit_logs;
        DROP FUNCTION IF EXISTS public.protect_audit_logs_immutability();

        DROP POLICY IF EXISTS p_audit_logs_select ON public.audit_logs;
        DROP POLICY IF EXISTS p_audit_logs_insert ON public.audit_logs;
        DROP POLICY IF EXISTS p_audit_logs_delete ON public.audit_logs;
        ALTER TABLE public.audit_logs NO FORCE ROW LEVEL SECURITY;
        ALTER TABLE public.audit_logs DISABLE ROW LEVEL SECURITY;
    """)
