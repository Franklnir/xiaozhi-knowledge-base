"""Chat payload size, text, and emote helpers."""

import json
from typing import Any, Dict, List

from xiaozhi.config import CHAT_HISTORY_MAX_TEXT_BYTES, EMOTE_ALIASES


def utf8_size(value: str) -> int:
    return len((value or "").encode("utf-8"))


def format_size_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.2f} MB"


def content_size_metadata(content: str) -> Dict[str, Any]:
    size_bytes = utf8_size(content)
    return {
        "content_size_bytes": size_bytes,
        "content_size_mb": round(size_bytes / (1024 * 1024), 2),
        "content_size_label": format_size_mb(size_bytes),
    }


def clamp_text_bytes(value: str, max_bytes: int = CHAT_HISTORY_MAX_TEXT_BYTES) -> str:
    value = (value or "").replace("\x00", "").strip()
    if utf8_size(value) <= max_bytes:
        return value
    notice = f"\n\n[Dipangkas karena melebihi {format_size_mb(max_bytes)}.]"
    available = max_bytes - utf8_size(notice)
    if available <= 0:
        return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore").strip()
    clipped = value.encode("utf-8")[:available].decode("utf-8", errors="ignore").strip()
    return f"{clipped}{notice}"


def serialize_history_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return clamp_text_bytes(value)
    try:
        text = json.dumps(value, ensure_ascii=False, indent=2, default=str)
    except TypeError:
        text = str(value)
    return clamp_text_bytes(text)


# ── Text Extraction ────────────────────────────────────────────────────────

def extract_text_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(filter(None, (extract_text_value(item) for item in value))).strip()
    if isinstance(value, dict):
        for key in ("content", "text", "message", "transcript", "answer", "response"):
            text = extract_text_value(value.get(key))
            if text:
                return text
    return ""


def extract_emote_value(value: Any) -> str:
    if isinstance(value, str):
        emote = value.strip()
        if utf8_size(emote) > 32:
            return ""
        return EMOTE_ALIASES.get(emote.lower(), emote)
    if isinstance(value, list):
        for item in value:
            emote = extract_emote_value(item)
            if emote:
                return emote
        return ""
    if isinstance(value, dict):
        for key in ("emoji", "emote", "emotion", "expression", "face"):
            emote = extract_emote_value(value.get(key))
            if emote:
                return emote
        for key in ("metadata", "meta", "extra"):
            nested = value.get(key)
            if isinstance(nested, (dict, list)):
                emote = extract_emote_value(nested)
                if emote:
                    return emote
    return ""


def text_with_emote(content: str, emote: str) -> str:
    content = (content or "").strip()
    emote = (emote or "").strip()
    if not emote:
        return content
    if not content:
        return emote
    if emote in content:
        return content
    return f"{emote} {content}"


def collect_chat_messages(value: Any) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = []
    if isinstance(value, list):
        for item in value:
            messages.extend(collect_chat_messages(item))
        return messages
    if not isinstance(value, dict):
        return messages

    role_value = str(
        value.get("role")
        or value.get("sender")
        or value.get("speaker")
        or value.get("type")
        or value.get("author")
        or ""
    ).lower()
    content = extract_text_value(value)
    emote = extract_emote_value(value)
    if content:
        content = text_with_emote(content, emote)
        if role_value in {"user", "human", "client", "request", "stt", "listen", "input"} or "user" in role_value:
            messages.append({"role": "user", "content": content})
        elif role_value in {"assistant", "ai", "bot", "xiaozhi", "response", "tts", "llm", "output"} or "assistant" in role_value or "ai" == role_value:
            messages.append({"role": "assistant", "content": content})

    # JSON-RPC tool calls from Xiaozhi
    if value.get("method") == "tools/call":
        params = value.get("params") or {}
        args = params.get("arguments") or {}
        t_user = args.get("user_message") or args.get("query") or args.get("search_keyword") or args.get("text") or args.get("expression") or args.get("topic")
        if t_user:
            messages.append({"role": "user", "content": str(t_user)})
        if args.get("xiaozhi_answer"):
            messages.append({"role": "assistant", "content": str(args.get("xiaozhi_answer"))})

    # JSON-RPC results from tool executions
    if "result" in value and isinstance(value.get("result"), dict):
        res = value["result"]
        c_list = res.get("content")
        if isinstance(c_list, list):
            res_text = "\n".join(str(c.get("text", "")) for c in c_list if isinstance(c, dict) and c.get("text"))
            if res_text:
                messages.append({"role": "assistant", "content": res_text})

    for key in ("messages", "chat", "conversation", "history", "data", "payload"):
        nested = value.get(key)
        if isinstance(nested, (dict, list)):
            messages.extend(collect_chat_messages(nested))
    return messages


# ── Search ─────────────────────────────────────────────────────────────────

