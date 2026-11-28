"""Match real relay voice commands and build account-scoped relay status."""

import re

from xiaozhi.dependencies import get_store


NUMBER_WORDS_MAP = {
    "nol": "0", "satu": "1", "dua": "2", "tiga": "3", "empat": "4",
    "lima": "5", "enam": "6", "tujuh": "7", "delapan": "8", "sembilan": "9",
    "sepuluh": "10", "sebelas": "11", "dua belas": "12", "tiga belas": "13",
    "empat belas": "14", "lima belas": "15", "enam belas": "16",
}

_NUMBER_WORDS_DESC = sorted(NUMBER_WORDS_MAP.items(), key=lambda item: len(item[0]), reverse=True)
_ON_ACTION_WORDS = {
    "nyalakan", "nyala", "nyalain", "hidupkan", "hidup", "hidupin",
    "aktifkan", "aktifin", "buka", "bukain", "fungsikan", "operasikan", "bunyikan",
    "dinginkan", "on", "start",
    # Solenoid, servo, valve, lock, motor verbs
    "tarik", "tarikin", "dorong", "dorongin", "putar", "putarin",
    "geser", "geserin", "angkat", "naikkan", "naik", "naikin", "pencet", "tekan",
}
_OFF_ACTION_WORDS = {
    "matikan", "mati", "matiin", "padamkan", "padam", "padamin",
    "nonaktifkan", "nonaktifin", "tutup", "tutupin", "hentikan", "senyapkan", "diamkan", "off",
    "stop", "setop", "close",
    # Solenoid, servo, valve, lock, motor verbs
    "lepas", "lepasin", "kunci", "kunciin", "turunkan", "turun", "turunin",
}
_FILLER_WORDS = {"tolong", "dong", "xiaozhi", "coba", "mohon", "silakan", "sekarang", "ya", "yah", "turn"}
_ACTION_AND_FILLER_WORDS = _ON_ACTION_WORDS | _OFF_ACTION_WORDS | _FILLER_WORDS
_GENERIC_DEVICE_WORDS = {
    "lampu", "lamp", "saklar", "switch", "relay", "channel", "ch",
    "saluran", "nomor", "stopkontak", "kontak", "perangkat", "alat",
}
_CHANNEL_SPECIFIER_WORDS = {"relay", "channel", "ch", "saluran", "nomor", "saklar", "pin", "tombol", "port"}
_CONNECTOR_WORDS = {"di", "pada", "ke", "dalam"}
_COMPOUND_SPLIT_RE = re.compile(r"\s*(?:,|\b(?:dan|serta|lalu|kemudian|terus)\b)\s*")


def normalize_smart_text(text: str) -> str:
    t = (text or "").lower()
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\b(?:no|nomer)\b", "nomor", t)
    t = re.sub(r"\btdk\b", "tidak", t)
    t = re.sub(r"\bsdh\b", "sudah", t)
    t = re.sub(r"\bsy\b", "saya", t)
    t = re.sub(r"\bdong\b", "", t)
    t = re.sub(r"\btolong\b", "", t)

    # Replace longer spelled-out numbers (12-16) before base units (1-9).
    for word, digit in _NUMBER_WORDS_DESC:
        t = re.sub(r"\b" + re.escape(word) + r"\b", digit, t)

    return re.sub(r"\s+", " ", t).strip()


def detect_relay_action(text: str) -> str:
    norm = normalize_smart_text(text)
    # Check multi-word compound actions first
    if _has_phrase(norm, "buka kunci") or _has_phrase(norm, "unlock"):
        return "ON"
    if _has_phrase(norm, "tutup kunci") or _has_phrase(norm, "kunci kembali"):
        return "OFF"

    words = norm.split()
    for w in words:
        if w in _OFF_ACTION_WORDS:
            return "OFF"
        if w in _ON_ACTION_WORDS:
            return "ON"
    return "ON"


def _has_explicit_action(text: str) -> bool:
    words = normalize_smart_text(text).split()
    return any(w in _ON_ACTION_WORDS or w in _OFF_ACTION_WORDS for w in words)


def _has_phrase(haystack: str, needle: str) -> bool:
    if not haystack or not needle:
        return False
    return f" {needle} " in f" {haystack} "


def _format_action_verb(relay: dict, target_status: str) -> str:
    target_voice = relay.get("voice_command_on", "") if target_status == "ON" else relay.get("voice_command_off", "")
    v_norm = normalize_smart_text(target_voice)
    words = v_norm.split()
    if not words:
        return "dinyalakan" if target_status == "ON" else "dimatikan"

    if _has_phrase(v_norm, "buka kunci"):
        return "dibuka kuncinya"
    first = words[0]
    if first in ("buka", "bukain"):
        return "dibuka"
    if first in ("tutup", "tutupin"):
        return "ditutup"
    if first in ("kunci", "kunciin"):
        return "dikunci"
    if first in ("tarik", "tarikin"):
        return "ditarik"
    if first in ("lepas", "lepasin"):
        return "dilepas"
    if first in ("putar", "putarin"):
        return "diputar"
    if first in ("dorong", "dorongin"):
        return "didorong"
    if first in ("aktifkan", "aktifin"):
        return "diaktifkan"
    if first in ("nonaktifkan", "nonaktifin"):
        return "dinonaktifkan"
    if first in ("angkat", "naikkan", "naik", "naikin"):
        return "dinaikkan"
    if first in ("turunkan", "turun", "turunin"):
        return "diturunkan"

    return "dinyalakan" if target_status == "ON" else "dimatikan"


def _room_has_standalone_d_relay(room: dict) -> bool:
    for relay in room.get("relays", []):
        r_tokens = normalize_smart_text(relay.get("nama_relay", "")).split()
        if "d" in r_tokens:
            return True
    return False


def _strip_optional_nya(tokens: list[str], known_tokens: set[str]) -> list[str]:
    result = []
    for tok in tokens:
        if tok.endswith("nya") and len(tok) > 4 and tok[:-3] in known_tokens:
            result.append(tok[:-3])
        else:
            result.append(tok)
    return result


class _RoomMentionResult(tuple):
    def __new__(cls, explicit_rooms, unprefixed_rooms, explicit_phrases, excluded_rooms=None):
        obj = super().__new__(cls, (explicit_rooms, unprefixed_rooms, explicit_phrases))
        obj.excluded_rooms = excluded_rooms or []
        return obj


def _get_room_matching_aliases(room: dict) -> list[str]:
    raw_name = normalize_smart_text(room.get("nama_tempat", ""))
    slug = normalize_smart_text(room.get("api_slug", ""))
    aliases = set()
    if raw_name:
        aliases.add(raw_name)
        stem = re.sub(r"^(?:di|pada|ke|dalam|d)\s+", "", raw_name).strip()
        if stem and len(stem) >= 2:
            aliases.add(stem)
        c_stem = re.sub(r"^(?:ruangan?|kamar|rumah|gedung|kantor|pos|lokasi|tempat|area)\s+", "", stem).strip()
        if c_stem and len(c_stem) >= 2:
            aliases.add(c_stem)
    if slug:
        aliases.add(slug)
    return sorted(aliases, key=len, reverse=True)


def _extract_room_mentions(rooms: list, norm_msg: str) -> _RoomMentionResult:
    """
    Identify rooms mentioned in norm_msg, separating explicit prepositional
    references ('di rumah singosari', 'd ruang 1', 'pada papan') from unprefixed mentions,
    while safely supporting exclusions ('tanpa yang di rumah b', 'kecuali di singosari')
    and focused intents ('hanya di rumah a saja').
    Matches longest room/phrase spans first without overlapping.
    """
    explicit_rooms = []
    unprefixed_rooms = []
    excluded_rooms = []
    explicit_phrases: list[str] = []
    occupied_spans: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in occupied_spans)

    matches = []
    for room in rooms:
        preps = ["di", "pada", "ke", "dalam"]
        if not _room_has_standalone_d_relay(room):
            preps.append("d")
        prep_group = "|".join(preps)
        container_group = r"(?:ruangan?|kamar|rumah|gedung|kantor|pos|lokasi|tempat|area)\s+"

        aliases = _get_room_matching_aliases(room)
        for alias in aliases:
            # 1. Excluded pattern (tanpa, kecuali, selain, bukan, jangan)
            excl_re = re.compile(
                rf"(?<!\w)(?:tanpa|kecuali|selain|bukan|jangan)\s+(?:yang\s+)?(?:ada\s+)?(?:(?:{prep_group})\s+)?(?:{container_group})?{re.escape(alias)}(?!\w)"
            )
            for m in excl_re.finditer(norm_msg):
                matches.append({
                    "room": room,
                    "alias": alias,
                    "start": m.start(),
                    "end": m.end(),
                    "priority": 4,
                    "type": "excluded",
                    "text": m.group(0),
                })

            # 2. Focused pattern (hanya, cuma)
            focus_re = re.compile(
                rf"(?<!\w)(?:hanya|cuma)\s+(?:yang\s+)?(?:ada\s+)?(?:(?:{prep_group})\s+)?(?:{container_group})?{re.escape(alias)}(?!\w)"
            )
            for m in focus_re.finditer(norm_msg):
                matches.append({
                    "room": room,
                    "alias": alias,
                    "start": m.start(),
                    "end": m.end(),
                    "priority": 3,
                    "type": "focused",
                    "text": m.group(0),
                })

            # 3. Explicit prepositional pattern
            prep_re = re.compile(
                rf"(?<!\w)(?:{prep_group})\s+(?:{container_group})?{re.escape(alias)}(?!\w)"
            )
            for m in prep_re.finditer(norm_msg):
                matches.append({
                    "room": room,
                    "alias": alias,
                    "start": m.start(),
                    "end": m.end(),
                    "priority": 2,
                    "type": "explicit",
                    "text": m.group(0),
                })

            # 4. Bare pattern
            bare_re = re.compile(rf"(?<!\w){re.escape(alias)}(?!\w)")
            for m in bare_re.finditer(norm_msg):
                matches.append({
                    "room": room,
                    "alias": alias,
                    "start": m.start(),
                    "end": m.end(),
                    "priority": 1,
                    "type": "bare",
                    "text": m.group(0),
                })

    # Sort matches: higher priority first, then longer matched span first
    matches.sort(key=lambda x: (x["priority"], x["end"] - x["start"]), reverse=True)

    resolved = []
    for m in matches:
        if not _overlaps(m["start"], m["end"]):
            occupied_spans.append((m["start"], m["end"]))
            resolved.append(m)

    excluded_ids = set()
    for m in resolved:
        if m["type"] == "excluded":
            r_id = m["room"].get("id", id(m["room"]))
            if r_id not in excluded_ids:
                excluded_ids.add(r_id)
                excluded_rooms.append(m["room"])

    explicit_ids = set()
    for m in resolved:
        if m["type"] in ("focused", "explicit"):
            r_id = m["room"].get("id", id(m["room"]))
            if r_id not in excluded_ids and r_id not in explicit_ids:
                explicit_ids.add(r_id)
                explicit_rooms.append(m["room"])
                explicit_phrases.append(m["text"])

    unprefixed_ids = set()
    for m in resolved:
        if m["type"] == "bare":
            r_id = m["room"].get("id", id(m["room"]))
            if r_id not in excluded_ids and r_id not in explicit_ids and r_id not in unprefixed_ids:
                unprefixed_ids.add(r_id)
                unprefixed_rooms.append(m["room"])

    return _RoomMentionResult(explicit_rooms, unprefixed_rooms, explicit_phrases, excluded_rooms)


def _replace_phrases_with_sentinel(text: str, phrases: list[str], sentinel: str = " __room__ ") -> str:
    updated = f" {text} "
    for phrase in sorted(set(phrases), key=len, reverse=True):
        if phrase:
            updated = re.sub(rf"(?<!\w){re.escape(phrase)}(?!\w)", sentinel, updated)
    return re.sub(r"\s+", " ", updated).strip()


def _score_relay_candidate(
    *,
    norm_msg: str,
    room: dict,
    relay: dict,
    action: str,
    has_explicit_rooms: bool,
    is_explicit_room: bool,
    is_unprefixed_room: bool,
    explicit_phrases: list[str],
    known_tokens: set[str],
) -> int:
    """
    Score a single (room, relay) candidate for a voice utterance.
    Full relay-name phrases and explicit channel specifiers strictly outrank
    incidental digits inside unrelated relay names or cross-room mentions.
    """
    r_name = normalize_smart_text(room.get("nama_tempat", ""))
    r_slug = normalize_smart_text(room.get("api_slug", ""))
    room_tokens = set(r_name.split())

    relay_num = str(relay.get("relay_number", "")).strip()
    relay_name = normalize_smart_text(relay.get("nama_relay", ""))
    voice_on = normalize_smart_text(relay.get("voice_command_on", ""))
    voice_off = normalize_smart_text(relay.get("voice_command_off", ""))
    target_voice = voice_on if action == "ON" else voice_off

    if has_explicit_rooms and not is_explicit_room:
        return -9999

    room_score = 200 if is_explicit_room else (80 if is_unprefixed_room else 0)

    # Normalize optional possessive '-nya' only when the stem is a known room/relay token.
    norm_tokens = _strip_optional_nya(norm_msg.split(), known_tokens)
    norm_clean = " ".join(norm_tokens)

    # Isolate digits that aren't part of room names when matching channel numbers.
    room_phrases_to_mask = list(explicit_phrases)
    if r_name:
        room_phrases_to_mask.append(r_name)
    if r_slug:
        room_phrases_to_mask.append(r_slug)
    rem_msg = _replace_phrases_with_sentinel(norm_clean, room_phrases_to_mask)
    rem_tokens = rem_msg.split()

    # Keep the room name when the relay's own name contains it (e.g. "Lampu Dapur" in "Dapur").
    name_mask = list(explicit_phrases)
    if r_name and not _has_phrase(relay_name, r_name):
        name_mask.append(r_name)
    msg_for_name = _replace_phrases_with_sentinel(norm_clean, name_mask)
    msg_no_nomor = re.sub(r"\bnomor\s+(?=\d+\b)", "", msg_for_name)
    msg_no_nomor = re.sub(r"\s+", " ", msg_no_nomor).strip()

    # 1. Relay name scoring
    name_score = 0
    relay_tokens = relay_name.split() if relay_name else []
    non_generic_relay = [t for t in relay_tokens if t not in _GENERIC_DEVICE_WORDS]
    generic_count = len(relay_tokens) - len(non_generic_relay)

    if relay_name:
        if _has_phrase(msg_for_name, relay_name) or _has_phrase(msg_no_nomor, relay_name):
            if non_generic_relay:
                name_score = 220 + (25 * len(non_generic_relay)) + (10 * generic_count)
            else:
                name_score = 100
        elif non_generic_relay:
            name_tokens_pool = set(rem_tokens) | set(msg_for_name.split())
            matched_ng = [t for t in non_generic_relay if t in name_tokens_pool]
            # Require at least one alphabetic identifier so a bare digit never poses as a name match.
            if matched_ng and any(not t.isdigit() for t in matched_ng):
                if len(matched_ng) == len(non_generic_relay):
                    name_score = 170 + (20 * len(non_generic_relay))
                else:
                    name_score = 90 + (15 * (len(matched_ng) - 1))

    # 2. Voice command phrase scoring
    voice_score = 0
    if target_voice:
        target_tokens = target_voice.split()
        # Strip optional connectors/generic words only when they are absent from the saved command.
        optional_skip = (_CONNECTOR_WORDS | (_GENERIC_DEVICE_WORDS - set(target_tokens)))
        filtered_msg_for_voice = " ".join(
            t for t in norm_clean.split() if t not in optional_skip and t != "__room__"
        )
        filtered_voice = " ".join(t for t in target_tokens if t not in _CONNECTOR_WORDS)

        if target_voice == norm_clean:
            voice_score = 350
        elif filtered_voice and filtered_msg_for_voice == filtered_voice:
            voice_score = 260
        elif _has_phrase(norm_clean, target_voice):
            voice_score = 240
        elif filtered_voice and _has_phrase(filtered_msg_for_voice, filtered_voice):
            voice_score = 220
        else:
            core_voice_tokens = [
                t for t in target_tokens
                if t not in _ACTION_AND_FILLER_WORDS
                and t not in room_tokens
                and t not in _CONNECTOR_WORDS
            ]
            has_substance = any(t not in _GENERIC_DEVICE_WORDS for t in core_voice_tokens)
            core_voice = " ".join(core_voice_tokens)
            if core_voice and has_substance:
                if _has_phrase(msg_for_name, core_voice) or _has_phrase(msg_no_nomor, core_voice):
                    voice_score = 210

    # 3. Channel number scoring (strictly distinguish explicit cues vs bare vs noun-bound digits)
    number_score = 0
    if relay_num:
        for idx, tok in enumerate(rem_tokens):
            if tok != relay_num:
                continue
            prev_tok = rem_tokens[idx - 1] if idx > 0 else ""
            if prev_tok in _CHANNEL_SPECIFIER_WORDS:
                number_score = max(number_score, 150)
            elif prev_tok == "" or prev_tok in _ACTION_AND_FILLER_WORDS or prev_tok in _GENERIC_DEVICE_WORDS:
                number_score = max(number_score, 65)

    # 4. Prevent digit conflict (e.g., "nyalakan garasi 2" must not hit "Garasi 1")
    conflict_penalty = 0
    relay_digits = {t for t in relay_tokens if t.isdigit()}
    rem_digits = {t for t in rem_tokens if t.isdigit()}
    if number_score < 150 and relay_digits and rem_digits and not (relay_digits & rem_digits):
        conflict_penalty = 200

    relay_signal_score = name_score + voice_score + number_score - conflict_penalty
    if relay_signal_score < 60:
        return -9999

    return relay_signal_score + room_score


def smart_match_real_relay_detailed(rooms: list, user_message: str) -> dict:
    """
    Match user_message to a real relay room/channel, returning either:
    - single match dict {'room', 'relay', 'command', 'score'}
    - all-room batch dict {'is_all': True, 'room', 'relay': None, 'command'}
    - ambiguous tie dict {'ambiguous': True, 'command', 'candidates', 'message'}
    - None when no candidate matches confidently.
    """
    norm_msg = normalize_smart_text(user_message)
    if not norm_msg or not rooms:
        return None

    action = detect_relay_action(norm_msg)
    is_all = any(w in norm_msg.split() for w in ("semua", "seluruh", "all"))

    mention_result = _extract_room_mentions(rooms, norm_msg)
    explicit_rooms, unprefixed_rooms, explicit_phrases = mention_result
    excluded_rooms = getattr(mention_result, "excluded_rooms", [])
    excluded_ids = {r.get("id", id(r)) for r in excluded_rooms}

    if is_all:
        target_room = explicit_rooms[0] if explicit_rooms else (unprefixed_rooms[0] if unprefixed_rooms else None)
        if target_room and target_room.get("id", id(target_room)) in excluded_ids:
            target_room = None
        return {
            "is_all": True,
            "room": target_room,
            "relay": None,
            "command": action,
        }

    # Step 0: Priority match against user's custom saved voice commands (voice_command_on / voice_command_off)
    # This guarantees ANY user-configured custom terms (including dialect / arbitrary verbs) work 100%.
    custom_matches = []
    for r in rooms:
        if r.get("id", id(r)) in excluded_ids:
            continue
        for relay in r.get("relays", []):
            v_off = normalize_smart_text(relay.get("voice_command_off", ""))
            v_on = normalize_smart_text(relay.get("voice_command_on", ""))
            if v_off and (v_off == norm_msg or _has_phrase(norm_msg, v_off)):
                custom_matches.append({
                    "room": r,
                    "relay": relay,
                    "command": "OFF",
                    "score": 380 + len(v_off),
                })
            elif v_on and (v_on == norm_msg or _has_phrase(norm_msg, v_on)):
                custom_matches.append({
                    "room": r,
                    "relay": relay,
                    "command": "ON",
                    "score": 380 + len(v_on),
                })

    if len(custom_matches) == 1:
        return custom_matches[0]
    elif len(custom_matches) > 1:
        if explicit_rooms:
            exp_id_set = {r.get("id", id(r)) for r in explicit_rooms}
            in_exp = [m for m in custom_matches if m["room"].get("id", id(m["room"])) in exp_id_set]
            if in_exp:
                in_exp.sort(key=lambda m: m["score"], reverse=True)
                return in_exp[0]
        custom_matches.sort(key=lambda m: m["score"], reverse=True)
        return custom_matches[0]

    known_tokens: set[str] = set()
    for room in rooms:
        known_tokens.update(normalize_smart_text(room.get("nama_tempat", "")).split())
        for relay in room.get("relays", []):
            known_tokens.update(normalize_smart_text(relay.get("nama_relay", "")).split())

    has_explicit_rooms = bool(explicit_rooms)
    explicit_ids = {r.get("id", id(r)) for r in explicit_rooms}
    unprefixed_ids = {r.get("id", id(r)) for r in unprefixed_rooms}

    scored_candidates = []
    seen_keys = set()
    for room in rooms:
        r_id = room.get("id", id(room))
        if r_id in excluded_ids:
            continue
        is_exp = r_id in explicit_ids
        is_unp = r_id in unprefixed_ids
        if has_explicit_rooms and not is_exp:
            continue
        for relay in room.get("relays", []):
            key = (room.get("id", id(room)), relay.get("relay_number"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            score = _score_relay_candidate(
                norm_msg=norm_msg,
                room=room,
                relay=relay,
                action=action,
                has_explicit_rooms=has_explicit_rooms,
                is_explicit_room=is_exp,
                is_unprefixed_room=is_unp,
                explicit_phrases=explicit_phrases,
                known_tokens=known_tokens,
            )
            if score >= 60:
                scored_candidates.append({
                    "room": room,
                    "relay": relay,
                    "command": action,
                    "score": score,
                })

    if not scored_candidates:
        return None

    scored_candidates.sort(key=lambda item: item["score"], reverse=True)
    top_score = scored_candidates[0]["score"]
    tied_top = [item for item in scored_candidates if item["score"] == top_score]
    if len(tied_top) > 1:
        options_text = ", ".join(
            f"{item['relay'].get('nama_relay', 'Relay')} ({item['room'].get('nama_tempat', '')})"
            for item in tied_top[:4]
        )
        return {
            "ambiguous": True,
            "command": action,
            "candidates": tied_top,
            "message": f"Perintah suara masih ambigu antara: {options_text}. Sebutkan nama lengkap atau nomornya.",
        }

    return scored_candidates[0]


def smart_match_real_relay(rooms: list, user_message: str) -> dict:
    result = smart_match_real_relay_detailed(rooms, user_message)
    if result and result.get("ambiguous"):
        return None
    return result


def smart_match_real_relay_commands(rooms: list, user_message: str) -> list[dict]:
    """
    Resolve either a single relay utterance or a compound command joined by
    connectors like 'dan'/'lalu' (e.g. 'nyalakan lampu sanggar 1 dan sanggar 2').
    """
    norm_msg = normalize_smart_text(user_message)
    if not norm_msg or not rooms:
        return []

    has_literal_connector_name = False
    for room in rooms:
        r_name = normalize_smart_text(room.get("nama_tempat", ""))
        if _COMPOUND_SPLIT_RE.search(r_name) and _has_phrase(norm_msg, r_name):
            has_literal_connector_name = True
            break
        for relay in room.get("relays", []):
            r_relay = normalize_smart_text(relay.get("nama_relay", ""))
            if _COMPOUND_SPLIT_RE.search(r_relay) and _has_phrase(norm_msg, r_relay):
                has_literal_connector_name = True
                break

    if not has_literal_connector_name and _COMPOUND_SPLIT_RE.search(user_message or ""):
        raw_parts = [p.strip() for p in _COMPOUND_SPLIT_RE.split(user_message) if p and p.strip()]
        if len(raw_parts) >= 2:
            clause_rooms = [_extract_room_mentions(rooms, normalize_smart_text(p))[0] for p in raw_parts]
            unique_exp_rooms = {r.get("id", id(r)): r for rs in clause_rooms for r in rs}
            shared_room_suffix = ""
            if len(unique_exp_rooms) == 1:
                only_room = next(iter(unique_exp_rooms.values()))
                shared_room_suffix = f" di {only_room.get('nama_tempat', '')}"

            resolved_parts = []
            seen_targets = set()
            last_action = detect_relay_action(norm_msg)
            all_valid = True
            for idx, part in enumerate(raw_parts):
                clause = part
                if _has_explicit_action(clause):
                    last_action = detect_relay_action(clause)
                else:
                    verb = "nyalakan" if last_action == "ON" else "matikan"
                    clause = f"{verb} {clause}"
                if shared_room_suffix and not clause_rooms[idx]:
                    clause = f"{clause}{shared_room_suffix}"

                res = smart_match_real_relay_detailed(rooms, clause)
                if not res or res.get("ambiguous") or res.get("is_all"):
                    all_valid = False
                    break
                key = (res["room"].get("id", id(res["room"])), res["relay"].get("relay_number"))
                if key in seen_targets:
                    all_valid = False
                    break
                seen_targets.add(key)
                resolved_parts.append(res)

            if all_valid and len(resolved_parts) >= 2:
                return resolved_parts

    single = smart_match_real_relay_detailed(rooms, user_message)
    return [single] if single else []


def smart_match_real_relay_for_target(rooms: list, *, target: str = "", action: str = "", channel: int = None) -> dict:
    cmd = detect_relay_action(action or target)
    norm_target = normalize_smart_text(target)

    if channel is not None:
        try:
            ch_num = int(channel)
        except (ValueError, TypeError):
            ch_num = None

        if ch_num is not None:
            target_room = None
            if norm_target:
                best_room = None
                best_match_len = 0
                for r in rooms:
                    aliases = _get_room_matching_aliases(r)
                    for alias in aliases:
                        if alias and (_has_phrase(norm_target, alias) or _has_phrase(alias, norm_target)):
                            if len(alias) > best_match_len:
                                best_match_len = len(alias)
                                best_room = r
                target_room = best_room

            search_rooms = [target_room] if target_room else rooms
            for r in search_rooms:
                for relay in r.get("relays", []):
                    if int(relay.get("relay_number", 0)) == ch_num:
                        return {"room": r, "relay": relay, "command": cmd}

    return smart_match_real_relay(rooms, f"{action} {target}".strip())


def match_real_relay_command(owner_id: int, user_message: str) -> dict:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    return smart_match_real_relay(rooms, user_message)


def match_real_relay_actions(owner_id: int, user_message: str) -> list[dict]:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    return smart_match_real_relay_commands(rooms, user_message)


def match_real_relay_for_target(owner_id: int, *, target: str = "", action: str = "", channel: int = None) -> dict:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    return smart_match_real_relay_for_target(rooms, target=target, action=action, channel=channel)


def match_real_relay_for_target_detailed(owner_id: int, *, target: str = "", action: str = "", channel: int = None) -> dict:
    store = get_store()
    rooms = store.list_relay_rooms(owner_id)
    if channel is not None:
        direct = smart_match_real_relay_for_target(rooms, target=target, action=action, channel=channel)
        if direct:
            return direct
    return smart_match_real_relay_detailed(rooms, f"{action} {target}".strip())
