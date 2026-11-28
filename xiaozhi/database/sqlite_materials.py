"""Category and material persistence for SQLiteStore."""

import sqlite3
from typing import Any, Dict, List, Optional

from xiaozhi.config import DEFAULT_CATEGORIES, LIVE_API_CATEGORY, LIVE_API_SOURCE_TYPE, USER_LIMIT_DEFAULTS
from xiaozhi.core.security import decrypt_secret, encrypt_secret, mask_secret
from xiaozhi.core.utils import clean_text, count_text_words, is_live_api_category, utc_now
from xiaozhi.database.dashboard_materials import PAGE_SIZE, clamp_page, material_page_queries, summary_query


class SQLiteMaterialsMixin:
    def _seed_default_categories(self, user_id: int) -> None:
        conn = self._get_conn()
        for name in DEFAULT_CATEGORIES:
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                    (user_id, name, utc_now())
                )
            except sqlite3.IntegrityError:
                pass
        conn.commit()

    def _ensure_live_api_category(self, user_id: int) -> None:
        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                (user_id, LIVE_API_CATEGORY, utc_now())
            )
            conn.commit()
        except sqlite3.IntegrityError:
            pass

    def list_categories(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        self._ensure_live_api_category(owner_id)
        rows = conn.execute(
            "SELECT id, name FROM categories WHERE owner_id = ? ORDER BY name",
            (owner_id,)
        ).fetchall()
        return [{"id": row["id"], "name": row["name"]} for row in rows]

    def add_category(self, owner_id: int, name: str) -> None:
        name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
        conn = self._get_conn()
        try:
            conn.execute(
                "INSERT INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                (owner_id, name, utc_now())
            )
            conn.commit()
        except sqlite3.IntegrityError:
            raise ValueError("Kategori sudah ada.")

    def delete_category(self, owner_id: int, category_id: int) -> bool:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT name FROM categories WHERE id = ? AND owner_id = ?",
            (category_id, owner_id)
        ).fetchone()
        if not row:
            return False
        if is_live_api_category(row["name"]):
            raise ValueError("Kategori data dari api bersifat permanen.")
        cursor = conn.execute(
            "DELETE FROM categories WHERE id = ? AND owner_id = ?",
            (category_id, owner_id)
        )
        conn.commit()
        return cursor.rowcount > 0

    def ensure_categories(self, owner_id: int, names: List[str]) -> List[str]:
        self._ensure_live_api_category(owner_id)
        conn = self._get_conn()
        result = []
        for name in names:
            name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
            try:
                conn.execute(
                    "INSERT INTO categories (owner_id, name, created_at) VALUES (?, ?, ?)",
                    (owner_id, name, utc_now())
                )
                result.append(name)
            except sqlite3.IntegrityError:
                result.append(name)
        conn.commit()
        return result

    # ── Materials ──────────────────────────────────────────────────────────

    def list_materials(self, owner_id: int) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC",
            (owner_id,)
        ).fetchall()
        return [self._public_material(row) for row in rows]

    def dashboard_material_page(self, owner_id, query, category, page):
        conn = self._get_conn()
        count_sql, rows_sql, params = material_page_queries("?", owner_id, query, category)
        stats = dict(conn.execute(summary_query("?"), (int(owner_id),)).fetchone())
        total = conn.execute(count_sql, params).fetchone()["total"] if query or category else stats["total"]
        page = clamp_page(total, page)
        rows = conn.execute(rows_sql, (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        return [self._public_material(row) for row in rows], stats, total, page

    def get_material(self, owner_id: int, material_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM materials WHERE id = ? AND owner_id = ?",
            (material_id, owner_id)
        ).fetchone()
        return self._public_material(row) if row else None

    def search_materials(self, owner_id: int, keyword: str, limit: int = 10) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        if not keyword.strip():
            rows = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC LIMIT ?",
                (owner_id, limit)
            ).fetchall()
        else:
            rows = conn.execute("""
                SELECT m.* FROM materials m
                JOIN materials_fts fts ON m.id = fts.rowid
                WHERE m.owner_id = ? AND materials_fts MATCH ?
                ORDER BY rank
                LIMIT ?
            """, (owner_id, keyword, limit)).fetchall()
        return [self._public_material(row) for row in rows]

    def find_material_detail(self, owner_id: int, material_id: int, title: str = "", keyword: str = "") -> Optional[Dict[str, Any]]:
        conn = self._get_conn()
        if material_id:
            row = conn.execute(
                "SELECT * FROM materials WHERE id = ? AND owner_id = ?",
                (material_id, owner_id)
            ).fetchone()
            if row:
                return self._public_material(row)
        if title:
            row = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? AND LOWER(title) LIKE ? LIMIT 1",
                (owner_id, f"%{title.lower()}%")
            ).fetchone()
            if row:
                return self._public_material(row)
        if keyword:
            rows = conn.execute(
                "SELECT * FROM materials WHERE owner_id = ? ORDER BY id DESC LIMIT 1",
                (owner_id,)
            ).fetchall()
            if rows:
                return self._public_material(rows[0])
        return None

    def _is_admin(self, owner_id: int) -> bool:
        """Check if user has admin role."""
        conn = self._get_conn()
        row = conn.execute("SELECT role FROM users WHERE id = ?", (owner_id,)).fetchone()
        return bool(row and row["role"] == "admin")

    def _get_user_limits_dict(self, owner_id: int) -> Dict[str, int]:
        """Fetch limit dictionary for user with default fallbacks."""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM user_limits WHERE user_id = ?", (owner_id,)).fetchone()
        limits = dict(USER_LIMIT_DEFAULTS)
        if row:
            limits = {k: dict(row).get(k, v) for k, v in USER_LIMIT_DEFAULTS.items()}
        return limits

    def _enforce_material_limits(self, owner_id: int, content: str = "", api_url: str = "", is_new: bool = True, material_id: int = 0) -> None:
        """Enforce maximum material, word count, and live API limits set by admin."""
        if self._is_admin(owner_id):
            return

        conn = self._get_conn()
        limits = self._get_user_limits_dict(owner_id)

        # 1. Batas total materi
        if is_new:
            max_materials = limits.get("max_materials", 3)
            if max_materials > 0:
                current_materials = conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ?", (owner_id,)).fetchone()[0]
                if current_materials >= max_materials:
                    raise ValueError(f"Batas maksimal materi akun Anda telah tercapai ({max_materials} materi). Hapus materi yang tidak digunakan atau hubungi admin untuk menambah kuota.")

        # 2. Batas kata per materi
        max_words = limits.get("max_words_per_material", 6000)
        if max_words > 0 and content:
            words = count_text_words(content)
            if words > max_words:
                raise ValueError(f"Isi materi terlalu panjang. Maksimal {max_words} kata per materi (saat ini {words} kata).")

        # 3. Batas API realtime
        if api_url:
            max_live_apis = limits.get("max_live_apis", 2)
            if max_live_apis > 0:
                if not is_new and material_id:
                    existing = conn.execute("SELECT source_type FROM materials WHERE id = ? AND owner_id = ?", (material_id, owner_id)).fetchone()
                    if existing and existing["source_type"] == LIVE_API_SOURCE_TYPE:
                        return
                current_apis = conn.execute("SELECT COUNT(*) FROM materials WHERE owner_id = ? AND source_type = ?", (owner_id, LIVE_API_SOURCE_TYPE)).fetchone()[0]
                if current_apis >= max_live_apis:
                    raise ValueError(f"Batas endpoint API realtime akun Anda telah tercapai ({max_live_apis} endpoint). Hapus API lama atau hubungi admin.")

    def add_material(self, owner_id: int, title: str, category: str, content: str, keywords: str, api_url: str = "") -> int:
        if not is_live_api_category(category):
            api_url = ""
        self._enforce_material_limits(owner_id, content=content, api_url=api_url, is_new=True)
        conn = self._get_conn()
        api_url_ciphertext = encrypt_secret(api_url) if api_url else None
        source_type = LIVE_API_SOURCE_TYPE if api_url else None
        cursor = conn.execute(
            """INSERT INTO materials (owner_id, title, category, content, keywords, source_type, api_url_ciphertext, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (owner_id, title, category, content, keywords, source_type, api_url_ciphertext, utc_now(), utc_now())
        )
        conn.commit()
        last_id = cursor.lastrowid
        try:
            from xiaozhi.services.sse_service import broadcast_material_event
            broadcast_material_event(int(owner_id), "material_created", {
                "action": "create",
                "material": {
                    "id": last_id,
                    "title": title.strip(),
                    "category": category.strip(),
                    "content": content.strip(),
                    "keywords": keywords.strip(),
                    "api_url": api_url.strip(),
                    "source_type": source_type,
                },
                "message": f"Materi '{title.strip()}' berhasil disimpan.",
            })
        except Exception:
            pass
        return last_id

    def update_material(self, owner_id: int, material_id: int, title: str, category: str, content: str, keywords: str, api_url: str = "") -> bool:
        if not is_live_api_category(category):
            api_url = ""
        self._enforce_material_limits(owner_id, content=content, api_url=api_url, is_new=False, material_id=material_id)
        conn = self._get_conn()
        api_url_ciphertext = encrypt_secret(api_url) if api_url else None
        source_type = LIVE_API_SOURCE_TYPE if api_url else None
        cursor = conn.execute(
            """UPDATE materials SET title=?, category=?, content=?, keywords=?, source_type=?, api_url_ciphertext=?, updated_at=?
               WHERE id=? AND owner_id=?""",
            (title, category, content, keywords, source_type, api_url_ciphertext, utc_now(), material_id, owner_id)
        )
        conn.commit()
        affected = cursor.rowcount > 0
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
        conn = self._get_conn()
        cursor = conn.execute("DELETE FROM materials WHERE id = ? AND owner_id = ?", (material_id, owner_id))
        conn.commit()
        affected = cursor.rowcount > 0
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
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM materials WHERE owner_id = ? AND source_type = ? ORDER BY id DESC LIMIT ?",
            (owner_id, LIVE_API_SOURCE_TYPE, limit)
        ).fetchall()
        return [self._public_material(row) for row in rows]

    def list_material_database(self, owner_id: int, keyword: str = "", category: str = "", limit: int = 10) -> List[Dict[str, Any]]:
        conn = self._get_conn()
        query = "SELECT * FROM materials WHERE owner_id = ?"
        params = [owner_id]
        if category:
            query += " AND LOWER(category) = ?"
            params.append(category.lower())
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        return [self._public_material(row) for row in rows]

    def _public_material(self, row) -> Dict[str, Any]:
        if isinstance(row, sqlite3.Row):
            row = dict(row)
        api_url = ""
        if row.get("api_url_ciphertext"):
            api_url = decrypt_secret(row["api_url_ciphertext"]) or ""
        masked_api = mask_secret(api_url) if api_url else ""
        return {
            "id": row["id"],
            "title": row.get("title", ""),
            "category": row.get("category", ""),
            "content": row.get("content", ""),
            "keywords": row.get("keywords", ""),
            "owner_id": row.get("owner_id", 0),
            "source_type": row.get("source_type", ""),
            "api_url": api_url,
            "masked_api_url": masked_api,
            "api_label": masked_api,
        }

    # ── XiaoZhi Tokens (MCP, Maksimal 3 Slot per Akun) ─────────────────────
