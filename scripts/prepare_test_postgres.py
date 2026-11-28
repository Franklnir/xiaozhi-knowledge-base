"""Prepare the isolated CI PostgreSQL role used by Alembic and store tests."""

import os
import sys
from urllib.parse import urlsplit

import psycopg


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "lock"}:
        raise SystemExit("Usage: prepare_test_postgres.py prepare|lock")

    dsn = os.environ["TEST_PG_ADMIN_DSN"]
    target = urlsplit(dsn)
    if target.hostname not in {"localhost", "127.0.0.1"} or target.path != "/xiaozhi":
        raise SystemExit("Refusing to modify a nonlocal or unexpected test database")

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            if sys.argv[1] == "prepare":
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'xiaozhi_app'")
                if not cur.fetchone():
                    cur.execute("CREATE ROLE xiaozhi_app LOGIN PASSWORD 'xiaozhi_secret'")
                cur.execute("ALTER DATABASE xiaozhi OWNER TO xiaozhi_app")
                cur.execute("ALTER ROLE xiaozhi_app CREATEROLE")
            else:
                cur.execute("ALTER ROLE xiaozhi_app NOCREATEROLE")


if __name__ == "__main__":
    main()
