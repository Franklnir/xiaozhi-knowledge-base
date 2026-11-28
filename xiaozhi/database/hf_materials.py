"""Category and material persistence for HFJsonStore."""

from typing import Any, Dict, List, Optional, Tuple

from xiaozhi.config import API_IMPORT_MAX_CONTENT_BYTES, LIVE_API_SOURCE_TYPE
from xiaozhi.core.security import decrypt_secret, encrypt_secret
from xiaozhi.core.utils import (
    clean_multiline, clean_text, combine_live_api_content,
    content_size_metadata, is_live_api_category, preview_live_api_content,
    safe_api_label, truncate_material_content, utc_now,
    validate_external_api_url,
)
from xiaozhi.database.dashboard_materials import PAGE_SIZE, PREVIEW_LENGTH, clamp_page


class HFMaterialsMixin:
    def list_categories(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            seeded = self._ensure_live_api_category(data, owner_id)
            categories = [
                {"id": int(cat["id"]), "name": cat["name"]}
                for cat in data["categories"]
                if int(cat.get("owner_id", 0)) == int(owner_id)
            ]
            if seeded:
                self._commit(data, "Ensure live api category")
            return sorted(categories, key=lambda item: item["name"].lower())

    def add_category(self, owner_id: int, name: str) -> None:
        name = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
        with self._lock:
            data = self._load()
            duplicate = any(
                int(cat.get("owner_id", 0)) == int(owner_id) and cat.get("name", "").lower() == name.lower()
                for cat in data["categories"]
            )
            if duplicate:
                raise ValueError("Kategori sudah ada.")
            data["categories"].append(
                {
                    "id": self._next_id(data, "categories"),
                    "owner_id": int(owner_id),
                    "name": name,
                    "created_at": utc_now(),
                }
            )
            self._commit(data, "Add category")

    def ensure_categories(self, owner_id: int, names: List[str]) -> List[str]:
        cleaned_names = []
        for name in names:
            cleaned = clean_text(name, max_len=80, min_len=2, field="Nama kategori")
            if cleaned.lower() not in {item.lower() for item in cleaned_names}:
                cleaned_names.append(cleaned)
        with self._lock:
            data = self._load()
            self._ensure_live_api_category(data, owner_id)
            existing_lookup = {
                cat.get("name", "").lower(): cat.get("name", "")
                for cat in data["categories"]
                if int(cat.get("owner_id", 0)) == int(owner_id)
            }
            changed = False
            final_names = []
            for name in cleaned_names:
                existing = existing_lookup.get(name.lower())
                if existing:
                    final_names.append(existing)
                    continue
                data["categories"].append(
                    {
                        "id": self._next_id(data, "categories"),
                        "owner_id": int(owner_id),
                        "name": name,
                        "created_at": utc_now(),
                    }
                )
                existing_lookup[name.lower()] = name
                final_names.append(name)
                changed = True
            if changed:
                self._commit(data, "Ensure API import categories")
            return final_names

    def delete_category(self, owner_id: int, category_id: int) -> bool:
        with self._lock:
            data = self._load()
            target = next(
                (
                    cat
                    for cat in data["categories"]
                    if int(cat.get("id", 0)) == int(category_id) and int(cat.get("owner_id", 0)) == int(owner_id)
                ),
                None,
            )
            if not target:
                return False
            if is_live_api_category(target.get("name", "")):
                raise ValueError("Kategori data dari api bersifat permanen.")
            before = len(data["categories"])
            data["categories"] = [
                cat
                for cat in data["categories"]
                if not (int(cat.get("id", 0)) == int(category_id) and int(cat.get("owner_id", 0)) == int(owner_id))
            ]
            changed = len(data["categories"]) != before
            if changed:
                self._commit(data, "Delete category")
            return changed

    def list_materials(self, owner_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            materials = [
                self._public_material(item)
                for item in data["materials"]
                if int(item.get("owner_id", 0)) == int(owner_id)
            ]
            return sorted(materials, key=lambda item: int(item["id"]), reverse=True)

    def dashboard_material_page(self, owner_id, query, category, page):
        with self._lock:
            owned = [row for row in self._load()["materials"] if int(row.get("owner_id", 0)) == int(owner_id)]
        stats = {"total": len(owned)}
        for field in ("tugas", "pengumuman", "materi"):
            stats[field] = sum(field in str(row.get("category") or "").lower() for row in owned)
        needle = query.lower()
        filtered = [
            row for row in owned
            if (not category or row.get("category") == category)
            and (not needle or needle in " ".join(
                str(row.get(field) or "") for field in ("title", "category", "content", "keywords")
            ).lower())
        ]
        page = clamp_page(len(filtered), page)
        offset = (page - 1) * PAGE_SIZE
        filtered.sort(key=lambda row: int(row["id"]), reverse=True)
        rows = [self._public_material({**row, "content": str(row.get("content") or "")[:PREVIEW_LENGTH + 1]})
                for row in filtered[offset:offset + PAGE_SIZE]]
        return rows, stats, len(filtered), page

    def get_material(
        self,
        owner_id: int,
        material_id: int,
        *,
        include_live_api: bool = False,
        previous_live_hash: str = "",
    ) -> Optional[Dict[str, Any]]:
        with self._lock:
            data = self._load()
            row = next(
                (
                    dict(item)
                    for item in data["materials"]
                    if int(item.get("id", 0)) == int(material_id) and int(item.get("owner_id", 0)) == int(owner_id)
                ),
                None,
            )
        if not row:
            return None
        return self._public_material(row, include_live_api=include_live_api, previous_live_hash=previous_live_hash)

    @staticmethod
    def _material_api_url(item: Dict[str, Any]) -> str:
        encrypted = item.get("api_url_ciphertext", "")
        if encrypted:
            return decrypt_secret(encrypted) or ""
        return item.get("api_url", "")

    def _public_material(
        self,
        item: Dict[str, Any],
        *,
        include_live_api: bool = False,
        previous_live_hash: str = "",
    ) -> Dict[str, Any]:
        result = {
            "id": int(item["id"]),
            "title": item.get("title", ""),
            "category": item.get("category", ""),
            "content": item.get("content", ""),
            "keywords": item.get("keywords", ""),
            "owner_id": int(item.get("owner_id", 0)),
        }
        if item.get("source_type") == LIVE_API_SOURCE_TYPE:
            api_url = self._material_api_url(item)
            result.update(
                {
                    "source_type": LIVE_API_SOURCE_TYPE,
                    "api_url": api_url,
                    "api_label": safe_api_label(api_url) if api_url else "",
                }
            )
            if include_live_api and api_url:
                stored_content = result.get("content", "")
                result["stored_content"] = stored_content
                try:
                    preview = preview_live_api_content(api_url, previous_live_hash)
                    live_content = preview["content"]
                    result["live_content"] = live_content
                    result["live_content_hash"] = preview["content_hash"]
                    result["live_changed"] = preview["changed"]
                    if preview["changed"]:
                        result["content"] = combine_live_api_content(stored_content, live_content)
                        result.update(content_size_metadata(result["content"]))
                    result["live_updated_at"] = preview["updated_at"]
                    result["live_total_items"] = preview["total_items"]
                except ValueError as exc:
                    result["content"] = truncate_material_content(
                        "Data realtime dari API tidak bisa dibaca saat ini.\n"
                        f"Endpoint: {safe_api_label(api_url)}\n"
                        f"Error: {exc}\n\n"
                        "Data tersimpan sebelumnya:\n"
                        f"{stored_content or '-'}"
                    )
                    result["live_content"] = ""
                    result["live_content_hash"] = ""
                    result.update(content_size_metadata(result["content"]))
        if "content_size_bytes" not in result:
            result.update(content_size_metadata(result.get("content", "")))
        return result

    @staticmethod
    def _clean_material(title: str, category: str, content: str, keywords: str, api_url: str = "") -> Dict[str, str]:
        clean_category = clean_text(category, max_len=80, min_len=2, field="Kategori")
        payload = {
            "title": clean_text(title, max_len=160, min_len=3, field="Judul"),
            "category": clean_category,
            "keywords": clean_text(keywords, max_len=300, field="Kata kunci"),
        }
        if is_live_api_category(clean_category):
            clean_api_url = validate_external_api_url(api_url)
            content_value = content.strip() or f"Data realtime dari API: {safe_api_label(clean_api_url)}"
            payload["content"] = clean_multiline(
                content_value,
                max_bytes=API_IMPORT_MAX_CONTENT_BYTES,
                min_len=5,
                field="Isi data",
            )
            payload["api_url"] = clean_api_url
        else:
            payload["content"] = clean_multiline(
                content,
                max_bytes=API_IMPORT_MAX_CONTENT_BYTES,
                min_len=5,
                field="Isi data",
            )
        return payload

    def add_material(self, owner_id: int, title: str, category: str, content: str, keywords: str, api_url: str = "") -> int:
        payload = self._clean_material(title, category, content, keywords, api_url)
        clean_api_url = payload.pop("api_url", "")
        with self._lock:
            data = self._load()
            self._enforce_material_total_limit_unlocked(data, owner_id, additional=1)
            self._enforce_material_word_limit_unlocked(data, owner_id, payload.get("content", ""))
            if clean_api_url:
                self._enforce_live_api_limit_unlocked(data, owner_id, additional=1)
            row = {
                "id": self._next_id(data, "materials"),
                "owner_id": int(owner_id),
                **payload,
                "created_at": utc_now(),
                "updated_at": utc_now(),
            }
            if clean_api_url:
                row["source_type"] = LIVE_API_SOURCE_TYPE
                row["api_url_ciphertext"] = encrypt_secret(clean_api_url)
            data["materials"].append(row)
            self._commit(data, "Add material")
            return row["id"]

    def upsert_api_materials(self, owner_id: int, materials: List[Dict[str, str]]) -> Dict[str, int]:
        if not materials:
            return {"created": 0, "updated": 0, "skipped": 0, "total": 0}
        self.ensure_categories(owner_id, [item.get("category", "") for item in materials])
        created = updated = skipped = 0
        with self._lock:
            data = self._load()
            existing_by_source: Dict[Tuple[str, str], Dict[str, Any]] = {}
            for item in data["materials"]:
                if int(item.get("owner_id", 0)) != int(owner_id):
                    continue
                if item.get("source_type") == "api" and item.get("source_hash") and item.get("source_key"):
                    existing_by_source[(str(item.get("source_hash")), str(item.get("source_key")))] = item

            prepared_materials = []
            potential_creates = 0
            for material in materials:
                payload = self._clean_material(
                    material.get("title", ""),
                    material.get("category", ""),
                    material.get("content", ""),
                    material.get("keywords", ""),
                )
                self._enforce_material_word_limit_unlocked(data, owner_id, payload.get("content", ""))
                source_hash = clean_text(material.get("source_hash", ""), max_len=80, min_len=16, field="Source API")
                source_key = clean_text(material.get("source_key", ""), max_len=80, min_len=16, field="ID data API")
                existing = existing_by_source.get((source_hash, source_key))
                if not existing:
                    potential_creates += 1
                prepared_materials.append((payload, source_hash, source_key, existing))

            self._enforce_material_total_limit_unlocked(data, owner_id, additional=potential_creates)

            for payload, source_hash, source_key, existing in prepared_materials:
                if existing:
                    changed = any(existing.get(key) != value for key, value in payload.items())
                    if changed:
                        existing.update(payload)
                        existing["updated_at"] = utc_now()
                        updated += 1
                    else:
                        skipped += 1
                    continue
                data["materials"].append(
                    {
                        "id": self._next_id(data, "materials"),
                        "owner_id": int(owner_id),
                        **payload,
                        "source_type": "api",
                        "source_hash": source_hash,
                        "source_key": source_key,
                        "created_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
                created += 1
            if created or updated:
                self._commit(data, "Import API materials")
        return {"created": created, "updated": updated, "skipped": skipped, "total": len(materials)}

    def update_material(
        self,
        owner_id: int,
        material_id: int,
        title: str,
        category: str,
        content: str,
        keywords: str,
        api_url: str = "",
    ) -> bool:
        payload = self._clean_material(title, category, content, keywords, api_url)
        clean_api_url = payload.pop("api_url", "")
        with self._lock:
            data = self._load()
            for item in data["materials"]:
                if int(item.get("id", 0)) == int(material_id) and int(item.get("owner_id", 0)) == int(owner_id):
                    self._enforce_material_word_limit_unlocked(data, owner_id, payload.get("content", ""))
                    was_live_api = item.get("source_type") == LIVE_API_SOURCE_TYPE
                    if clean_api_url and not was_live_api:
                        self._enforce_live_api_limit_unlocked(data, owner_id, additional=1)
                    item.update(payload)
                    if clean_api_url:
                        item["source_type"] = LIVE_API_SOURCE_TYPE
                        item["api_url_ciphertext"] = encrypt_secret(clean_api_url)
                        item.pop("api_url", None)
                    else:
                        item.pop("source_type", None)
                        item.pop("api_url_ciphertext", None)
                        item.pop("api_url", None)
                    item["updated_at"] = utc_now()
                    self._commit(data, "Update material")
                    return True
            return False

    def delete_material(self, owner_id: int, material_id: int) -> bool:
        with self._lock:
            data = self._load()
            before = len(data["materials"])
            data["materials"] = [
                item
                for item in data["materials"]
                if not (int(item.get("id", 0)) == int(material_id) and int(item.get("owner_id", 0)) == int(owner_id))
            ]
            changed = len(data["materials"]) != before
            if changed:
                self._commit(data, "Delete material")
            return changed
