"""Add trial YouTube fields to feature_settings and update trigger protection.

Revision ID: 0018_trial_youtube_feature
Revises: 0017_secure_audit_and_users
Create Date: 2026-11-27
"""

from alembic import op

revision = "0018_trial_youtube_feature"
down_revision = "0017_secure_audit_and_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Add trial columns to feature_settings
    op.execute("""
        ALTER TABLE public.feature_settings 
            ADD COLUMN IF NOT EXISTS is_trial BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN IF NOT EXISTS trial_plays_max INT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS trial_plays_used INT NOT NULL DEFAULT 0,
            ADD COLUMN IF NOT EXISTS trial_unlocked_at TIMESTAMPTZ;
    """)

    # 2. Update protect_managed_features trigger to protect trial columns from non-admin tampering
    op.execute("""
        CREATE OR REPLACE FUNCTION public.protect_managed_features()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.app_is_admin_or_system() THEN
                IF (TG_OP = 'INSERT' AND (
                    NEW.youtube_music_enabled IS DISTINCT FROM TRUE OR
                    NEW.is_trial IS DISTINCT FROM FALSE OR
                    NEW.trial_plays_max IS DISTINCT FROM 0 OR
                    NEW.trial_plays_used IS DISTINCT FROM 0 OR
                    NEW.trial_unlocked_at IS NOT NULL
                )) OR
                (TG_OP = 'UPDATE' AND (
                    NEW.youtube_music_enabled IS DISTINCT FROM OLD.youtube_music_enabled OR
                    NEW.is_trial IS DISTINCT FROM OLD.is_trial OR
                    NEW.trial_plays_max IS DISTINCT FROM OLD.trial_plays_max OR
                    NEW.trial_plays_used IS DISTINCT FROM OLD.trial_plays_used OR
                    NEW.trial_unlocked_at IS DISTINCT FROM OLD.trial_unlocked_at
                ))
                THEN
                    RAISE EXCEPTION 'Pengaturan YouTube Music dan Trial hanya dapat diubah oleh admin atau sistem.' USING ERRCODE = '42501';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.protect_managed_features()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NOT public.app_is_admin_or_system() THEN
                IF (TG_OP = 'INSERT' AND NEW.youtube_music_enabled IS DISTINCT FROM TRUE) OR
                   (TG_OP = 'UPDATE' AND NEW.youtube_music_enabled IS DISTINCT FROM OLD.youtube_music_enabled)
                THEN
                    RAISE EXCEPTION 'Pengaturan YouTube Music hanya dapat diubah admin.' USING ERRCODE = '42501';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;

        ALTER TABLE public.feature_settings 
            DROP COLUMN IF EXISTS trial_unlocked_at,
            DROP COLUMN IF EXISTS trial_plays_used,
            DROP COLUMN IF EXISTS trial_plays_max,
            DROP COLUMN IF EXISTS is_trial;
    """)
