"""Drop legacy firmware marketplace, transaction, wallet, and buyer-seller chat tables.

Keeps `audit_logs` intact because PostgreSQL RLS health checks verify it.
"""

from alembic import op

revision = "0026_drop_marketplace_tables"
down_revision = "0025_admin_perf_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Drop in child-to-parent order (IF EXISTS keeps this safe and idempotent).
    tables = [
        "chat_messages",
        "chat_conversations",
        "payment_transactions",
        "payment_webhook_events",
        "withdrawals",
        "wallet_ledger",
        "wallet_accounts",
        "purchase_entitlements",
        "orders",
        "product_approvals",
        "product_stl_assets",
        "firmware_assets",
        "firmware_product_versions",
        "firmware_product_links",
        "firmware_product_images",
        "firmware_products",
    ]
    for tbl in tables:
        op.execute(f"DROP TABLE IF EXISTS {tbl} CASCADE;")


def downgrade() -> None:
    # Marketplace schema was intentionally retired; restore from pre-deploy pg_dump if ever needed.
    pass
