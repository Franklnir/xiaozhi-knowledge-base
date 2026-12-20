"""Secure SHA-256 hashed + Fernet-encrypted MQTT token storage for Clova ON+ devices."""

import hashlib
import hmac
import secrets
from typing import Any

from xiaozhi.core.security import decrypt_secret, encrypt_secret, mask_secret
from xiaozhi.core.utils import normalize_mac_address, utc_now

CLOVA_TOKEN_PREFIX = "clv_live_"
MAX_CLOVA_TOKENS = 5


def hash_clova_mqtt_token(plain_token: str) -> str:
    """Return full 64-char SHA-256 hex digest of a Clova MQTT token."""
    return hashlib.sha256(plain_token.strip().encode("utf-8")).hexdigest()


def generate_clova_mqtt_token() -> tuple[str, str, str]:
    """Generate (plain_token, display_prefix, sha256_hash)."""
    secret_part = secrets.token_hex(24)  # 192-bit entropy
    plain = f"{CLOVA_TOKEN_PREFIX}{secret_part}"
    prefix = f"{CLOVA_TOKEN_PREFIX}{secret_part[:8]}"
    return plain, prefix, hash_clova_mqtt_token(plain)


def build_clova_mqtt_url(cloud_base_url: str, plain_token: str) -> str:
    """Build 1-line MQTT over WSS URL for pasting into Clova offline hotspot portal."""
    base = (cloud_base_url or "https://xiaozhiscig.biz.id").strip().rstrip("/")
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://"):]
    elif base.startswith(("wss://", "ws://")):
        ws_base = base
    else:
        ws_base = "wss://" + base
    return f"{ws_base}/ws/device/clova?token={plain_token}"


def _clean_label(label: str) -> str:
    cleaned = (label or "").strip()[:80]
    return cleaned or "Clova ON+"


def _clean_mac(mac: str) -> str:
    raw = (mac or "").strip()
    if not raw:
        return ""
    return normalize_mac_address(raw) or ""


def _fmt_ts(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


class PostgresClovaTokenMixin:
    def create_clova_mqtt_token(
        self,
        owner_id: int,
        label: str = "",
        mac: str = "",
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any]:
        oid = int(owner_id)
        plain, prefix, t_hash = generate_clova_mqtt_token()
        t_enc = encrypt_secret(plain)
        lbl = _clean_label(label)
        norm_mac = _clean_mac(mac)
        topic_prefix = f"clova/{oid}/{norm_mac.replace(':', '').lower()}" if norm_mac else f"clova/{oid}"
        now = utc_now()
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO clova_mqtt_tokens
                        (owner_id, label, mac, token_prefix, token_hash, token_encrypted, topic_prefix, is_active, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE, %s)
                    RETURNING id, owner_id, label, mac, token_prefix, topic_prefix, is_active, created_at
                    """,
                    (oid, lbl, norm_mac, prefix, t_hash, t_enc, topic_prefix, now),
                )
                row = cur.fetchone()
            conn.commit()
        mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
        return {
            "id": int(row["id"]),
            "owner_id": int(row["owner_id"]),
            "label": row["label"],
            "mac": row["mac"] or "",
            "token_prefix": row["token_prefix"],
            "topic_prefix": row["topic_prefix"],
            "is_active": bool(row["is_active"]),
            "can_reveal": True,
            "created_at": _fmt_ts(row["created_at"]),
            "plain_token": plain,
            "mqtt_url": mqtt_url,
            "masked_url": mask_secret(mqtt_url),
        }

    def list_clova_mqtt_tokens(self, owner_id: int) -> list[dict[str, Any]]:
        oid = int(owner_id)
        with self._get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                    SELECT id, owner_id, label, mac, token_prefix, topic_prefix,
                           is_active, last_used_at, created_at, revoked_at,
                           (COALESCE(token_encrypted, '') <> '') AS has_encrypted
                    FROM clova_mqtt_tokens
                    WHERE owner_id = %s
                    ORDER BY is_active DESC, id DESC
                    LIMIT 30
                    """,
                (oid,),
            )
            rows = cur.fetchall() or []
        return [
            {
                "id": int(r["id"]),
                "owner_id": int(r["owner_id"]),
                "label": r["label"],
                "mac": r["mac"] or "",
                "token_prefix": r["token_prefix"],
                "topic_prefix": r["topic_prefix"],
                "is_active": bool(r["is_active"]),
                "can_reveal": bool(r["is_active"]) and bool(r.get("has_encrypted")),
                "last_used_at": _fmt_ts(r["last_used_at"]),
                "created_at": _fmt_ts(r["created_at"]),
                "revoked_at": _fmt_ts(r["revoked_at"]),
            }
            for r in rows
        ]

    def reveal_clova_mqtt_token(
        self,
        owner_id: int,
        token_id: int,
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, owner_id, label, token_prefix, token_hash, token_encrypted
                FROM clova_mqtt_tokens
                WHERE id = %s AND owner_id = %s AND is_active = TRUE
                LIMIT 1
                """,
                (tid, oid),
            )
            r = cur.fetchone()
        if not r or not (r.get("token_encrypted") or "").strip():
            return None
        plain = decrypt_secret(str(r["token_encrypted"]))
        if not plain or not hmac.compare_digest(hash_clova_mqtt_token(plain), str(r["token_hash"] or "")):
            return None
        mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
        return {
            "id": int(r["id"]),
            "label": r["label"],
            "token_prefix": r["token_prefix"],
            "mqtt_url": mqtt_url,
            "masked_url": mask_secret(mqtt_url),
        }

    def count_active_clova_mqtt_tokens(self, owner_id: int) -> int:
        oid = int(owner_id)
        with self._get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM clova_mqtt_tokens WHERE owner_id = %s AND is_active = TRUE",
                (oid,),
            )
            row = cur.fetchone()
            return int(row["cnt"]) if row else 0

    def get_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._get_conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, owner_id, label, mac, token_hash, is_active
                FROM clova_mqtt_tokens
                WHERE id = %s AND owner_id = %s
                LIMIT 1
                """,
                (tid, oid),
            )
            r = cur.fetchone()
            if not r:
                return None
            return {
                "id": int(r["id"]),
                "owner_id": int(r["owner_id"]),
                "label": r["label"],
                "mac": r["mac"] or "",
                "token_hash": r["token_hash"] or "",
                "is_active": bool(r["is_active"]),
            }

    def rename_clova_mqtt_token(self, owner_id: int, token_id: int, label: str) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        lbl = _clean_label(label)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE clova_mqtt_tokens SET label = %s WHERE id = %s AND owner_id = %s",
                    (lbl, tid, oid),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def delete_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM clova_mqtt_tokens
                    WHERE id = %s AND owner_id = %s
                    RETURNING id, label, mac, token_hash
                    """,
                    (tid, oid),
                )
                r = cur.fetchone()
            conn.commit()
        if not r:
            return None
        return {
            "id": int(r["id"]),
            "label": r["label"],
            "mac": r["mac"] or "",
            "token_hash": r["token_hash"] or "",
        }

    def revoke_clova_mqtt_token(self, owner_id: int, token_id: int) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        now = utc_now()
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE clova_mqtt_tokens
                    SET is_active = FALSE, revoked_at = %s, token_encrypted = ''
                    WHERE id = %s AND owner_id = %s AND is_active = TRUE
                    """,
                    (now, tid, oid),
                )
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def verify_clova_mqtt_token(self, plain_token: str) -> dict[str, Any] | None:
        if not plain_token or not plain_token.strip().startswith(CLOVA_TOKEN_PREFIX):
            return None
        t_hash = hash_clova_mqtt_token(plain_token)
        now = utc_now()
        with self._get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, owner_id, label, mac, token_prefix, topic_prefix
                    FROM clova_mqtt_tokens
                    WHERE token_hash = %s AND is_active = TRUE
                    LIMIT 1
                    """,
                    (t_hash,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                cur.execute(
                    "UPDATE clova_mqtt_tokens SET last_used_at = %s WHERE id = %s",
                    (now, int(row["id"])),
                )
            conn.commit()
        return {
            "id": int(row["id"]),
            "owner_id": int(row["owner_id"]),
            "label": row["label"],
            "mac": row["mac"] or "",
            "token_prefix": row["token_prefix"],
            "topic_prefix": row["topic_prefix"],
        }


class SQLiteClovaTokenMixin:
    def create_clova_mqtt_token(
        self,
        owner_id: int,
        label: str = "",
        mac: str = "",
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any]:
        oid = int(owner_id)
        plain, prefix, t_hash = generate_clova_mqtt_token()
        t_enc = encrypt_secret(plain)
        lbl = _clean_label(label)
        norm_mac = _clean_mac(mac)
        topic_prefix = f"clova/{oid}/{norm_mac.replace(':', '').lower()}" if norm_mac else f"clova/{oid}"
        now = utc_now()
        conn = self._get_conn()
        cur = conn.execute(
            """
            INSERT INTO clova_mqtt_tokens
                (owner_id, label, mac, token_prefix, token_hash, token_encrypted, topic_prefix, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (oid, lbl, norm_mac, prefix, t_hash, t_enc, topic_prefix, now),
        )
        conn.commit()
        mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
        return {
            "id": int(cur.lastrowid),
            "owner_id": oid,
            "label": lbl,
            "mac": norm_mac,
            "token_prefix": prefix,
            "topic_prefix": topic_prefix,
            "is_active": True,
            "can_reveal": True,
            "created_at": now,
            "plain_token": plain,
            "mqtt_url": mqtt_url,
            "masked_url": mask_secret(mqtt_url),
        }

    def list_clova_mqtt_tokens(self, owner_id: int) -> list[dict[str, Any]]:
        oid = int(owner_id)
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT id, owner_id, label, mac, token_prefix, topic_prefix,
                   is_active, last_used_at, created_at, revoked_at,
                   CASE WHEN COALESCE(token_encrypted, '') != '' THEN 1 ELSE 0 END AS has_encrypted
            FROM clova_mqtt_tokens
            WHERE owner_id = ?
            ORDER BY is_active DESC, id DESC
            LIMIT 30
            """,
            (oid,),
        ).fetchall()
        return [
            {
                "id": int(r["id"]),
                "owner_id": int(r["owner_id"]),
                "label": r["label"],
                "mac": r["mac"] or "",
                "token_prefix": r["token_prefix"],
                "topic_prefix": r["topic_prefix"],
                "is_active": bool(r["is_active"]),
                "can_reveal": bool(r["is_active"]) and bool(r["has_encrypted"]),
                "last_used_at": r["last_used_at"] or "",
                "created_at": r["created_at"] or "",
                "revoked_at": r["revoked_at"] or "",
            }
            for r in rows
        ]

    def reveal_clova_mqtt_token(
        self,
        owner_id: int,
        token_id: int,
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        conn = self._get_conn()
        r = conn.execute(
            """
            SELECT id, owner_id, label, token_prefix, token_hash, token_encrypted
            FROM clova_mqtt_tokens
            WHERE id = ? AND owner_id = ? AND is_active = 1
            LIMIT 1
            """,
            (tid, oid),
        ).fetchone()
        if not r or not (r["token_encrypted"] or "").strip():
            return None
        plain = decrypt_secret(str(r["token_encrypted"]))
        if not plain or not hmac.compare_digest(hash_clova_mqtt_token(plain), str(r["token_hash"] or "")):
            return None
        mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
        return {
            "id": int(r["id"]),
            "label": r["label"],
            "token_prefix": r["token_prefix"],
            "mqtt_url": mqtt_url,
            "masked_url": mask_secret(mqtt_url),
        }

    def count_active_clova_mqtt_tokens(self, owner_id: int) -> int:
        oid = int(owner_id)
        conn = self._get_conn()
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM clova_mqtt_tokens WHERE owner_id = ? AND is_active = 1",
            (oid,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def get_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        conn = self._get_conn()
        r = conn.execute(
            """
            SELECT id, owner_id, label, mac, token_hash, is_active
            FROM clova_mqtt_tokens
            WHERE id = ? AND owner_id = ?
            LIMIT 1
            """,
            (tid, oid),
        ).fetchone()
        if not r:
            return None
        return {
            "id": int(r["id"]),
            "owner_id": int(r["owner_id"]),
            "label": r["label"],
            "mac": r["mac"] or "",
            "token_hash": r["token_hash"] or "",
            "is_active": bool(r["is_active"]),
        }

    def rename_clova_mqtt_token(self, owner_id: int, token_id: int, label: str) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        lbl = _clean_label(label)
        conn = self._get_conn()
        cur = conn.execute(
            "UPDATE clova_mqtt_tokens SET label = ? WHERE id = ? AND owner_id = ?",
            (lbl, tid, oid),
        )
        conn.commit()
        return cur.rowcount > 0

    def delete_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        rec = self.get_clova_mqtt_token(oid, tid)
        if not rec:
            return None
        conn = self._get_conn()
        cur = conn.execute(
            "DELETE FROM clova_mqtt_tokens WHERE id = ? AND owner_id = ?",
            (tid, oid),
        )
        conn.commit()
        if cur.rowcount <= 0:
            return None
        return rec

    def revoke_clova_mqtt_token(self, owner_id: int, token_id: int) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        now = utc_now()
        conn = self._get_conn()
        cur = conn.execute(
            """
            UPDATE clova_mqtt_tokens
            SET is_active = 0, revoked_at = ?, token_encrypted = ''
            WHERE id = ? AND owner_id = ? AND is_active = 1
            """,
            (now, tid, oid),
        )
        conn.commit()
        return cur.rowcount > 0

    def verify_clova_mqtt_token(self, plain_token: str) -> dict[str, Any] | None:
        if not plain_token or not plain_token.strip().startswith(CLOVA_TOKEN_PREFIX):
            return None
        t_hash = hash_clova_mqtt_token(plain_token)
        now = utc_now()
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT id, owner_id, label, mac, token_prefix, topic_prefix
            FROM clova_mqtt_tokens
            WHERE token_hash = ? AND is_active = 1
            LIMIT 1
            """,
            (t_hash,),
        ).fetchone()
        if not row:
            return None
        conn.execute(
            "UPDATE clova_mqtt_tokens SET last_used_at = ? WHERE id = ?",
            (now, int(row["id"])),
        )
        conn.commit()
        return {
            "id": int(row["id"]),
            "owner_id": int(row["owner_id"]),
            "label": row["label"],
            "mac": row["mac"] or "",
            "token_prefix": row["token_prefix"],
            "topic_prefix": row["topic_prefix"],
        }


class HFClovaTokenMixin:
    def create_clova_mqtt_token(
        self,
        owner_id: int,
        label: str = "",
        mac: str = "",
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any]:
        oid = int(owner_id)
        plain, prefix, t_hash = generate_clova_mqtt_token()
        t_enc = encrypt_secret(plain)
        lbl = _clean_label(label)
        norm_mac = _clean_mac(mac)
        topic_prefix = f"clova/{oid}/{norm_mac.replace(':', '').lower()}" if norm_mac else f"clova/{oid}"
        now = utc_now()
        with self._lock:
            data = self._load()
            items = data.setdefault("clova_mqtt_tokens", [])
            next_id = max((int(i.get("id", 0)) for i in items), default=0) + 1
            rec = {
                "id": next_id,
                "owner_id": oid,
                "label": lbl,
                "mac": norm_mac,
                "token_prefix": prefix,
                "token_hash": t_hash,
                "token_encrypted": t_enc,
                "topic_prefix": topic_prefix,
                "is_active": True,
                "last_used_at": "",
                "created_at": now,
                "revoked_at": "",
            }
            items.append(rec)
            self._save(data)
        mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
        return {
            "id": next_id,
            "owner_id": oid,
            "label": lbl,
            "mac": norm_mac,
            "token_prefix": prefix,
            "topic_prefix": topic_prefix,
            "is_active": True,
            "can_reveal": True,
            "created_at": now,
            "plain_token": plain,
            "mqtt_url": mqtt_url,
            "masked_url": mask_secret(mqtt_url),
        }

    def list_clova_mqtt_tokens(self, owner_id: int) -> list[dict[str, Any]]:
        oid = int(owner_id)
        with self._lock:
            data = self._load()
            items = [i for i in data.get("clova_mqtt_tokens", []) if int(i.get("owner_id", 0)) == oid]
        items.sort(key=lambda x: (bool(x.get("is_active")), int(x.get("id", 0))), reverse=True)
        return [
            {
                "id": int(i["id"]),
                "owner_id": int(i["owner_id"]),
                "label": i.get("label", "Clova ON+"),
                "mac": i.get("mac", ""),
                "token_prefix": i.get("token_prefix", ""),
                "topic_prefix": i.get("topic_prefix", ""),
                "is_active": bool(i.get("is_active")),
                "can_reveal": bool(i.get("is_active")) and bool((i.get("token_encrypted") or "").strip()),
                "last_used_at": i.get("last_used_at", ""),
                "created_at": i.get("created_at", ""),
                "revoked_at": i.get("revoked_at", ""),
            }
            for i in items[:30]
        ]

    def reveal_clova_mqtt_token(
        self,
        owner_id: int,
        token_id: int,
        cloud_base_url: str = "https://xiaozhiscig.biz.id",
    ) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._lock:
            data = self._load()
            for item in data.get("clova_mqtt_tokens", []):
                if int(item.get("id", 0)) == tid and int(item.get("owner_id", 0)) == oid and item.get("is_active"):
                    t_enc = str(item.get("token_encrypted") or "").strip()
                    if not t_enc:
                        return None
                    plain = decrypt_secret(t_enc)
                    if not plain or not hmac.compare_digest(hash_clova_mqtt_token(plain), str(item.get("token_hash") or "")):
                        return None
                    mqtt_url = build_clova_mqtt_url(cloud_base_url, plain)
                    return {
                        "id": int(item["id"]),
                        "label": item.get("label", "Clova ON+"),
                        "token_prefix": item.get("token_prefix", ""),
                        "mqtt_url": mqtt_url,
                        "masked_url": mask_secret(mqtt_url),
                    }
        return None

    def count_active_clova_mqtt_tokens(self, owner_id: int) -> int:
        oid = int(owner_id)
        with self._lock:
            data = self._load()
            return sum(
                1 for i in data.get("clova_mqtt_tokens", [])
                if int(i.get("owner_id", 0)) == oid and i.get("is_active")
            )

    def get_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._lock:
            data = self._load()
            for item in data.get("clova_mqtt_tokens", []):
                if int(item.get("id", 0)) == tid and int(item.get("owner_id", 0)) == oid:
                    return {
                        "id": int(item["id"]),
                        "owner_id": int(item["owner_id"]),
                        "label": item.get("label", "Clova ON+"),
                        "mac": item.get("mac", ""),
                        "token_hash": item.get("token_hash", ""),
                        "is_active": bool(item.get("is_active")),
                    }
        return None

    def rename_clova_mqtt_token(self, owner_id: int, token_id: int, label: str) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        lbl = _clean_label(label)
        with self._lock:
            data = self._load()
            changed = False
            for item in data.get("clova_mqtt_tokens", []):
                if int(item.get("id", 0)) == tid and int(item.get("owner_id", 0)) == oid:
                    item["label"] = lbl
                    changed = True
                    break
            if changed:
                self._save(data)
            return changed

    def delete_clova_mqtt_token(self, owner_id: int, token_id: int) -> dict[str, Any] | None:
        oid = int(owner_id)
        tid = int(token_id)
        with self._lock:
            data = self._load()
            items = data.get("clova_mqtt_tokens", [])
            removed = None
            kept = []
            for item in items:
                if removed is None and int(item.get("id", 0)) == tid and int(item.get("owner_id", 0)) == oid:
                    removed = {
                        "id": int(item["id"]),
                        "label": item.get("label", "Clova ON+"),
                        "mac": item.get("mac", ""),
                        "token_hash": item.get("token_hash", ""),
                    }
                else:
                    kept.append(item)
            if removed is not None:
                data["clova_mqtt_tokens"] = kept
                self._save(data)
            return removed

    def revoke_clova_mqtt_token(self, owner_id: int, token_id: int) -> bool:
        oid = int(owner_id)
        tid = int(token_id)
        now = utc_now()
        with self._lock:
            data = self._load()
            changed = False
            for item in data.get("clova_mqtt_tokens", []):
                if int(item.get("id", 0)) == tid and int(item.get("owner_id", 0)) == oid and item.get("is_active"):
                    item["is_active"] = False
                    item["revoked_at"] = now
                    item["token_encrypted"] = ""
                    changed = True
                    break
            if changed:
                self._save(data)
            return changed

    def verify_clova_mqtt_token(self, plain_token: str) -> dict[str, Any] | None:
        if not plain_token or not plain_token.strip().startswith(CLOVA_TOKEN_PREFIX):
            return None
        t_hash = hash_clova_mqtt_token(plain_token)
        now = utc_now()
        with self._lock:
            data = self._load()
            for item in data.get("clova_mqtt_tokens", []):
                if item.get("token_hash") == t_hash and item.get("is_active"):
                    item["last_used_at"] = now
                    self._save(data)
                    return {
                        "id": int(item["id"]),
                        "owner_id": int(item["owner_id"]),
                        "label": item.get("label", "Clova ON+"),
                        "mac": item.get("mac", ""),
                        "token_prefix": item.get("token_prefix", ""),
                        "topic_prefix": item.get("topic_prefix", ""),
                    }
        return None
