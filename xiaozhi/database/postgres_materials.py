"""Category and material persistence for PostgresStore."""

from typing import Any, Dict, List, Optional

import psycopg

from xiaozhi.config import DEFAULT_CATEGORIES, LIVE_API_CATEGORY, LIVE_API_SOURCE_TYPE, USER_LIMIT_DEFAULTS
from xiaozhi.core.security import decrypt_secret, encrypt_secret, mask_secret
from xiaozhi.core.utils import clean_text, is_live_api_category, utc_now
from xiaozhi.database.dashboard_materials import PAGE_SIZE, clamp_page, material_page_queries, summary_query
from xiaozhi.database.postgres_relay import _format_ts


class PostgresMaterialsMixin:
    def _seed_default_categories(self, user_id: int) -> None:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                now = utc_now()
                for name in DEFAULT_CATEGORIES:
                    cur.execute(
                        """
                        INSERT INTO categories (owner_id, name, created_at)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (owner_id, name) DO NOTHING
                        """,
                        (int(user_id), name, now),
                    )
            conn.commit()

    def _ensure_live_api_category(self, user_id: int) -> None:
        with self._get_resource_conn(user_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO categories (owner_id, name, created_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (owner_id, name) DO NOTHING
                    """,
                    (int(user_id), LIVE_API_CATEGORY, utc_now()),
                )
            conn.commit()

    def list_categories(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM categories WHERE owner_id = %s ORDER BY name ASC", (int(owner_id),))
                return cur.fetchall()

    def add_category(self, owner_id: int, name: str) -> None:
        name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                try:
                    cur.execute(
                        "INSERT INTO categories (owner_id, name, created_at) VALUES (%s, %s, %s)",
                        (int(owner_id), name, utc_now()),
                    )
                    conn.commit()
                except psycopg.errors.UniqueViolation:
                    conn.rollback()
                    raise ValueError(f"Kategori '{name}' sudah ada.")

    def delete_category(self, owner_id: int, category_id: int) -> bool:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT name FROM categories WHERE id = %s AND owner_id = %s", (int(category_id), int(owner_id)))
                row = cur.fetchone()
                if not row:
                    return False
                if is_live_api_category(row.get("name", "")):
                    raise ValueError("Kategori data dari api bersifat permanen.")
                cur.execute("DELETE FROM categories WHERE id = %s AND owner_id = %s", (int(category_id), int(owner_id)))
                affected = cur.rowcount > 0
            conn.commit()
        return affected

    def ensure_categories(self, owner_id: int, names: List[str]) -> List[str]:
        cleaned = []
        for name in names:
            if name and str(name).strip():
                try:
                    cleaned.append(clean_text(str(name), max_len=80, min_len=2, field="Nama kategori"))
                except ValueError:
                    pass
        if not cleaned:
            return []
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                now = utc_now()
                for cat in cleaned:
                    cur.execute(
                        """
                        INSERT INTO categories (owner_id, name, created_at)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (owner_id, name) DO NOTHING
                        """,
                        (int(owner_id), cat, now),
                    )
            conn.commit()
        return cleaned

    # ── Materials Management ───────────────────────────────────────────────

    def list_materials(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM materials WHERE owner_id = %s ORDER BY id DESC", (int(owner_id),))
                rows = cur.fetchall()
                return [self._public_material(row) for row in rows]

    def dashboard_material_page(self, owner_id, query, category, page):
        count_sql, rows_sql, params = material_page_queries("%s", owner_id, query, category)
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(summary_query("%s"), (int(owner_id),))
                stats = cur.fetchone()
                if query or category:
                    cur.execute(count_sql, params)
                    total = cur.fetchone()["total"]
                else:
                    total = stats["total"]
                page = clamp_page(total, page)
                cur.execute(rows_sql, (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE))
                rows = [self._public_material(row) for row in cur.fetchall()]
        return rows, stats, total, page

    def get_material(self, owner_id: int, material_id: int) -> Optional[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM materials WHERE id = %s AND owner_id = %s", (int(material_id), int(owner_id)))
                row = cur.fetchone()
                return self._public_material(row) if row else None

    def search_materials(self, owner_id: int, keyword: str, limit: int = 10) -> List[Dict[str, Any]]:
        keyword = keyword.strip()
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                if not keyword:
                    cur.execute(
                        "SELECT * FROM materials WHERE owner_id = %s ORDER BY id DESC LIMIT %s",
                        (int(owner_id), limit),
                    )
                    rows = cur.fetchall()
                else:
                    # Full Text Search utilizing search_vector GIN index & ranking
                    cur.execute(
                        """
                        SELECT m.*, ts_rank_cd(m.search_vector, query) as rank
                        FROM materials m,
                             plainto_tsquery('indonesian', %s) query
                        WHERE m.owner_id = %s AND (m.search_vector @@ query OR m.title ILIKE %s)
                        ORDER BY rank DESC, m.id DESC
                        LIMIT %s
                        """,
                        (keyword, int(owner_id), f"%{keyword}%", limit),
                    )
                    rows = cur.fetchall()
                return [self._public_material(row) for row in rows]

    def find_material_detail(
        self, owner_id: int, material_id: int = 0, title: str = "", keyword: str = ""
    ) -> Optional[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                if material_id:
                    cur.execute("SELECT * FROM materials WHERE id = %s AND owner_id = %s", (int(material_id), int(owner_id)))
                    row = cur.fetchone()
                    if row:
                        return self._public_material(row)
                if title:
                    cur.execute(
                        "SELECT * FROM materials WHERE owner_id = %s AND LOWER(title) LIKE %s LIMIT 1",
                        (int(owner_id), f"%{title.lower()}%"),
                    )
                    row = cur.fetchone()
                    if row:
                        return self._public_material(row)
                if keyword:
                    cur.execute("SELECT * FROM materials WHERE owner_id = %s ORDER BY id DESC LIMIT 1", (int(owner_id),))
                    row = cur.fetchone()
                    if row:
                        return self._public_material(row)
        return None

    def _is_admin(self, owner_id: int) -> bool:
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT role FROM users WHERE id = %s", (int(owner_id),))
                row = cur.fetchone()
                return bool(row and row.get("role") == "admin")

    def _get_user_limits_dict(self, owner_id: int) -> Dict[str, int]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM user_limits WHERE user_id = %s", (int(owner_id),))
                row = cur.fetchone()
                if not row:
                    return dict(USER_LIMIT_DEFAULTS)
                limits = {}
                for key, default in USER_LIMIT_DEFAULTS.items():
                    value = row.get(key, default)
                    limits[key] = default if value is None else max(0, int(value))
                return limits

    def add_material(
        self,
        owner_id: int,
        title: str,
        category: str,
        content: str,
        keywords: str,
        api_url: str = "",
        **kwargs,
    ) -> int:
        if not is_live_api_category(category):
            api_url = ""
        now = utc_now()
        api_ciphertext = encrypt_secret(api_url.strip()) if api_url.strip() else None
        s_type = kwargs.get("source_type") or (LIVE_API_SOURCE_TYPE if api_url.strip() else None)
        source_hash = kwargs.get("source_hash")
        source_key = kwargs.get("source_key")

        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO materials (
                        owner_id, title, category, content, keywords, source_type,
                        source_hash, source_key, api_url_ciphertext, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        int(owner_id),
                        title.strip(),
                        category.strip(),
                        content.strip(),
                        keywords.strip(),
                        s_type,
                        source_hash,
                        source_key,
                        api_ciphertext,
                        now,
                        now,
                    ),
                )
                material_id = cur.fetchone()["id"]
            conn.commit()
        try:
            from xiaozhi.services.sse_service import broadcast_material_event
            broadcast_material_event(int(owner_id), "material_created", {
                "action": "create",
                "material": {
                    "id": material_id,
                    "title": title.strip(),
                    "category": category.strip(),
                    "content": content.strip(),
                    "keywords": keywords.strip(),
                    "api_url": api_url.strip(),
                    "source_type": s_type,
                },
                "message": f"Materi '{title.strip()}' berhasil disimpan.",
            })
        except Exception:
            pass
        return material_id

    def update_material(
        self, owner_id: int, material_id: int, title: str, category: str, content: str, keywords: str, api_url: str = ""
    ) -> bool:
        if not is_live_api_category(category):
            api_url = ""
        now = utc_now()
        api_ciphertext = encrypt_secret(api_url.strip()) if api_url.strip() else None
        source_type = LIVE_API_SOURCE_TYPE if api_url.strip() else None
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE materials SET
                        title = %s, category = %s, content = %s, keywords = %s,
                        source_type = %s, api_url_ciphertext = %s, updated_at = %s
                    WHERE id = %s AND owner_id = %s
                    """,
                    (
                        title.strip(),
                        category.strip(),
                        content.strip(),
                        keywords.strip(),
                        source_type,
                        api_ciphertext,
                        now,
                        int(material_id),
                        int(owner_id),
                    ),
                )
                affected = cur.rowcount > 0
            conn.commit()
        if affected:
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_updated", {
                    "action": "update",
                    "material_id": int(material_id),
                    "material": {
                        "id": int(material_id),
                        "title": title.strip(),
                        "category": category.strip(),
                        "content": content.strip(),
                        "keywords": keywords.strip(),
                        "api_url": api_url.strip(),
                        "source_type": source_type,
                    },
                    "message": f"Materi '{title.strip()}' berhasil diperbarui.",
                })
            except Exception:
                pass
        return affected

    def delete_material(self, owner_id: int, material_id: int) -> bool:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM materials WHERE id = %s AND owner_id = %s", (int(material_id), int(owner_id)))
                affected = cur.rowcount > 0
            conn.commit()
        if affected:
            try:
                from xiaozhi.services.sse_service import broadcast_material_event
                broadcast_material_event(int(owner_id), "material_deleted", {
                    "action": "delete",
                    "material_id": int(material_id),
                    "message": "Materi berhasil dihapus.",
                })
            except Exception:
                pass
        return affected

    def list_live_api_materials(self, owner_id: int, keyword: str = "", limit: int = 5) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT * FROM materials
                    WHERE owner_id = %s AND source_type = %s
                    ORDER BY id DESC LIMIT %s
                    """,
                    (int(owner_id), LIVE_API_SOURCE_TYPE, limit),
                )
                rows = cur.fetchall()
                return [self._public_material(row) for row in rows]

    def list_material_database(
        self, owner_id: int, keyword: str = "", category: str = "", limit: int = 10
    ) -> List[Dict[str, Any]]:
        with self._get_resource_conn(owner_id) as conn:
            with conn.cursor() as cur:
                sql = "SELECT * FROM materials WHERE owner_id = %s"
                params: List[Any] = [int(owner_id)]
                if category:
                    sql += " AND category = %s"
                    params.append(category)
                if keyword:
                    sql += " AND (title ILIKE %s OR content ILIKE %s)"
                    params.extend([f"%{keyword}%", f"%{keyword}%"])
                sql += " ORDER BY id DESC LIMIT %s"
                params.append(limit)
                cur.execute(sql, params)
                return [self._public_material(row) for row in cur.fetchall()]

    def _public_material(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Format material row for public view, decrypting api_url if needed."""
        d = dict(row)
        api_cipher = d.pop("api_url_ciphertext", None)
        raw_api = decrypt_secret(api_cipher) if api_cipher else ""
        d["api_url"] = raw_api
        d["masked_api_url"] = mask_secret(raw_api) if raw_api else ""
        d["api_label"] = mask_secret(raw_api) if raw_api else ""
        if "created_at" in d:
            d["created_at"] = _format_ts(d["created_at"])
        if "updated_at" in d:
            d["updated_at"] = _format_ts(d["updated_at"])
        return d

    # ── XiaoZhi Tokens (Maksimal 3 Slot per Akun dengan Proteksi RLS & Board MAC Lock) ──
