import base64
import hashlib
import logging
import os
import secrets

from cryptography.fernet import Fernet
from itsdangerous import URLSafeTimedSerializer

def _load_env_file():
    from pathlib import Path
    for parent in [Path(__file__).resolve().parent, Path(__file__).resolve().parent.parent]:
        env_file = parent / ".env"
        if env_file.exists():
            try:
                with open(env_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'\"")
                        if k and k not in os.environ:
                            os.environ[k] = v
            except Exception:
                pass
            break

_load_env_file()

logger = logging.getLogger("xiaozhi")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

# ── Categories ──────────────────────────────────────────────────────────────
DEFAULT_CATEGORIES = [
    "Materi Perkuliahan",
    "Tugas Mahasiswa",
    "Catatan Dosen",
    "Jadwal Kuliah",
    "Pengumuman & Info",
    "data dari api",
]

# ── API Import Limits ──────────────────────────────────────────────────────
API_IMPORT_MAX_BYTES = int(os.getenv("API_IMPORT_MAX_BYTES", str(5 * 1024 * 1024)))
API_IMPORT_MAX_ITEMS = int(os.getenv("API_IMPORT_MAX_ITEMS", "150"))
API_IMPORT_MAX_CONTENT_BYTES = int(os.getenv("API_IMPORT_MAX_CONTENT_BYTES", str(5 * 1024 * 1024)))
API_IMPORT_TIMEOUT = float(os.getenv("API_IMPORT_TIMEOUT", "12"))
LIVE_API_CATEGORY = "data dari api"
LIVE_API_SOURCE_TYPE = "api_live"
API_SEARCH_EXCERPT_BYTES = int(os.getenv("API_SEARCH_EXCERPT_BYTES", str(128 * 1024)))

# ── Chat History ───────────────────────────────────────────────────────────
CHAT_HISTORY_MAX_TEXT_BYTES = int(os.getenv("CHAT_HISTORY_MAX_TEXT_BYTES", str(1024 * 1024)))
CHAT_HISTORY_DEFAULT_LIMIT = int(os.getenv("CHAT_HISTORY_DEFAULT_LIMIT", "100"))

# ── MCP & Relay ────────────────────────────────────────────────────────────
MCP_TOKEN_HASH_LENGTH = 16
REAL_RELAY_MAX_RELAYS = int(os.getenv("REAL_RELAY_MAX_RELAYS", "16"))
REAL_RELAY_POLL_INTERVAL_MS = int(os.getenv("REAL_RELAY_POLL_INTERVAL_MS", "1000"))
REAL_RELAY_DEVICE_ONLINE_SECONDS = int(os.getenv("REAL_RELAY_DEVICE_ONLINE_SECONDS", "45"))

# ── Auth Defaults ──────────────────────────────────────────────────────────
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip() or "admin"
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()
RESTORED_USER_USERNAME = os.getenv("RESTORED_USER_USERNAME", "").strip()
RESTORED_USER_PASSWORD = os.getenv("RESTORED_USER_PASSWORD", "").strip()

# ── User Limits & Features ─────────────────────────────────────────────────
USER_LIMIT_DEFAULTS = {
    "max_materials": 3,
    "max_words_per_material": 6000,
    "max_live_apis": 2,
    "max_relay_rooms": 7,
}

USER_FEATURE_FLAGS = {
    "youtube_music": True,
}

from xiaozhi.config_catalog import (
    ALL_MCP_TOOLS_CATALOG as ALL_MCP_TOOLS_CATALOG,
    ALL_MCP_TOOL_NAMES as ALL_MCP_TOOL_NAMES,
)

# ── Emote Aliases ──────────────────────────────────────────────────────────
EMOTE_ALIASES = {
    # Marah & Kesal
    "angry": "😠",
    "marah": "😠",
    "kesal": "😠",
    "geram": "😠",
    "jengkel": "😠",
    "murka": "😠",
    "ngamuk": "😠",
    "mad": "😠",

    # Senyum & Ramah
    "smile": "😊",
    "senyum": "😊",
    "tersenyum": "😊",
    "ramah": "😊",
    "hangat": "😊",

    # Bahagia & Sukacita
    "happy": "🥰",
    "bahagia": "🥰",
    "sukacita": "🥰",
    "gembira": "🥰",
    "penuh_cinta": "🥰",

    # Bingung & Bertanya-tanya
    "confused": "🤔",
    "bingung": "🤔",
    "heran": "🤔",
    "pusing": "🤔",
    "linglung": "🤔",
    "thinking": "🤔",

    # Senang & Antusias
    "excited": "😄",
    "senang": "😄",
    "riang": "😄",
    "girang": "😄",
    "bersemangat": "😄",

    # Teriak & Berseru
    "shout": "📢",
    "scream": "📢",
    "teriak": "📢",
    "berseru": "📢",
    "pekik": "📢",
    "histeris": "📢",

    # Ketawa & Tertawa
    "laugh": "😆",
    "ketawa": "😆",
    "tertawa": "😆",
    "ngakak": "😆",
    "wkwk": "😆",
    "giggle": "😆",
    "chuckle": "😆",

    # Sedih & Menangis
    "sad": "😢",
    "cry": "😢",
    "sedih": "😢",
    "nangis": "😢",
    "menangis": "😢",
    "terharu": "😢",

    # Kaget & Terkejut
    "surprised": "😲",
    "kaget": "😲",
    "terkejut": "😲",
    "syok": "😲",
    "shock": "😲",

    # Bisik-bisik & Rahasia
    "whisper": "🤫",
    "bisik": "🤫",
    "berbisik": "🤫",
    "rahasia": "🤫",

    # Sarkas & Usil
    "sarcastic": "😏",
    "sarkas": "😏",
    "usil": "😏",
    "julid": "😏",
    "menggoda": "😏",

    # Bangga & Percaya Diri
    "proud": "😎",
    "bangga": "😎",
    "percaya_diri": "😎",
    "pede": "😎",
    "keren": "😎",

    # Ngantuk & Lelah
    "sleepy": "🥱",
    "ngantuk": "🥱",
    "capek": "🥱",
    "lelah": "🥱",
    "tidur": "🥱",

    # Tenang & Damai
    "neutral": "😌",
    "calm": "😌",
    "tenang": "😌",
    "kalem": "😌",
    "damai": "😌",
    "santai": "😌",

    # Takut & Panik
    "scared": "😨",
    "takut": "😨",
    "panik": "😨",
    "cemas": "😨",

    # Cinta & Kedip
    "love": "😍",
    "cinta": "😍",
    "sayang": "😍",
    "wink": "😉",
    "kedip": "😉",
}

# ── Search ─────────────────────────────────────────────────────────────────
SEARCH_STOPWORDS = {
    "ada", "apa", "apakah", "bagaimana", "berapa", "berikan", "bisa",
    "coba", "dalam", "dan", "dari", "data", "dengan", "di", "ini",
    "itu", "jelaskan", "ke", "kok", "mana", "mau", "nya", "pada",
    "saat", "saya", "sebutkan", "untuk", "yang",
}

SEARCH_ALIASES = {
    "ac": ["air_conditioner", "conditioner", "cooling"],
    "angin": ["wind", "speed", "deg", "gust"],
    "awan": ["cloud", "clouds", "all"],
    "barang": ["product", "item", "sku", "inventory", "stock"],
    "bayar": ["payment", "paid", "status", "amount"],
    "cuaca": ["weather", "description", "main", "temp", "humidity", "wind", "rain", "clouds"],
    "derajat": ["temp", "temperature", "celsius", "fahrenheit"],
    "dingin": ["temp", "temperature", "feels_like"],
    "harga": ["price", "amount", "total", "subtotal"],
    "hujan": ["rain", "precipitation"],
    "kelembaban": ["humidity"],
    "kelembapan": ["humidity"],
    "kota": ["city", "name", "country"],
    "lokasi": ["location", "coord", "lat", "lon", "name", "country"],
    "maksimum": ["max", "temp_max"],
    "minimum": ["min", "temp_min"],
    "omzet": ["revenue", "sales", "income", "total_sales", "amount"],
    "pelanggan": ["customer", "buyer", "client", "user"],
    "pembayaran": ["payment", "paid", "status", "amount"],
    "pendapatan": ["revenue", "income", "sales", "total"],
    "penjualan": ["sales", "revenue", "transaction", "order", "total_sales", "amount"],
    "pesanan": ["order", "orders", "order_id", "quantity", "qty"],
    "panas": ["temp", "temperature", "feels_like"],
    "produk": ["product", "item", "sku", "name"],
    "realtime": ["realtime", "updated_at", "diambil", "dt"],
    "sekarang": ["realtime", "updated_at", "diambil", "dt"],
    "stok": ["stock", "inventory", "qty", "quantity"],
    "suhu": ["temp", "temperature", "feels_like", "temp_min", "temp_max"],
    "tekanan": ["pressure"],
    "terasa": ["feels_like"],
    "terbaru": ["realtime", "updated_at", "diambil", "dt"],
    "transaksi": ["transaction", "transactions", "order", "payment", "sales"],
    "update": ["updated_at", "diambil", "dt"],
    "waktu": ["time", "timezone", "dt", "updated_at", "diambil"],
}

# ── Session & CSRF ─────────────────────────────────────────────────────────
SESSION_COOKIE = "edusmart_session"
LEGACY_SESSION_COOKIE = "user_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7
CSRF_MAX_AGE = 60 * 60 * 4

# ── UI ─────────────────────────────────────────────────────────────────────
UI_THEMES = {"default", "dark", "neo", "clay", "clay-dark", "playful"}
DEFAULT_UI_THEME = "playful"

# ── Production Detection ───────────────────────────────────────────────────
IS_PRODUCTION = os.getenv("ENVIRONMENT", "").lower() == "production" or bool(os.getenv("SPACE_ID"))

# ── CORS Origins ───────────────────────────────────────────────────────────
_raw_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
if _raw_origins:
    ALLOWED_ORIGINS = [orig.strip() for orig in _raw_origins.split(",") if orig.strip()]
else:
    ALLOWED_ORIGINS = [
        "https://xiaozhiscig.biz.id",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
    ]
ALLOWED_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|xiaozhiscig\.biz\.id)(:\d+)?$"

# ── Secret Key ─────────────────────────────────────────────────────────────
APP_SECRET_KEY = os.getenv("APP_SECRET_KEY")
if not APP_SECRET_KEY:
    if IS_PRODUCTION:
        raise RuntimeError("APP_SECRET_KEY wajib diset untuk production.")
    APP_SECRET_KEY = secrets.token_urlsafe(32)
    logger.warning(
        "APP_SECRET_KEY belum diset. Session dan enkripsi hanya stabil sampai proses restart."
    )

session_serializer = URLSafeTimedSerializer(APP_SECRET_KEY, salt="edusmart-session")
csrf_serializer = URLSafeTimedSerializer(APP_SECRET_KEY, salt="edusmart-csrf")
google_oauth_serializer = URLSafeTimedSerializer(APP_SECRET_KEY, salt="edusmart-google-oauth")

# ── Google OAuth ───────────────────────────────────────────────────────────
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI",
    "https://xiaozhiscig.biz.id/api/auth/google/callback",
).strip()

# ── Firmware Preset Secret ─────────────────────────────────────────────────
FIRMWARE_PRESET_SECRET = os.getenv("FIRMWARE_PRESET_SECRET", "").strip()

# ── JWT Secret ─────────────────────────────────────────────────────────────
JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
    JWT_SECRET = APP_SECRET_KEY
    if not IS_PRODUCTION:
        logger.warning(
            "JWT_SECRET belum diset. Menggunakan APP_SECRET_KEY sebagai fallback."
        )


def _fernet_from_secret() -> Fernet:
    data_secret = os.getenv("DATA_ENCRYPTION_KEY")
    if IS_PRODUCTION and not data_secret:
        raise RuntimeError("DATA_ENCRYPTION_KEY wajib diset untuk production.")
    secret = data_secret or APP_SECRET_KEY
    try:
        return Fernet(secret.encode("utf-8"))
    except Exception:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


fernet = _fernet_from_secret()

# ── Smart Home Virtual ─────────────────────────────────────────────────────
SMART_HOME_RELAYS = {
    "1": {
        "name": "Ruang Tamu",
        "location": "living_room",
        "color": "yellow",
        "device": "Lampu utama",
        "aliases": (
            "ruang tamu", "tamu", "living room", "lampu utama",
            "lampu ruang tamu", "lampu tamu", "lampu tengah", "ruang keluarga",
        ),
    },
    "2": {
        "name": "Dapur",
        "location": "kitchen",
        "color": "white",
        "device": "Lampu dapur",
        "aliases": ("dapur", "kitchen", "lampu dapur", "ruang dapur", "ruang makan"),
    },
    "3": {
        "name": "Kamar Mandi",
        "location": "bathroom",
        "color": "white",
        "device": "Lampu kamar mandi",
        "aliases": (
            "kamar mandi", "mandi", "wc", "toilet", "bathroom", "km",
            "lampu kamar mandi", "lampu mandi", "lampu toilet", "lampu wc",
        ),
    },
    "4": {
        "name": "Kamar Tidur Utama",
        "location": "bedroom_main",
        "color": "white",
        "device": "Lampu kamar utama",
        "aliases": (
            "kamar tidur utama", "kamar utama", "master bedroom",
            "tidur utama", "kamar 1", "kamar satu", "bedroom utama", "bedroom 1",
            "lampu kamar utama", "lampu master bedroom", "lampu kamar 1", "lampu kamar satu",
            "lampu tidur utama", "lampu kamar tidur utama",
        ),
    },
    "5": {
        "name": "Teras",
        "location": "terrace",
        "color": "white",
        "device": "Lampu teras",
        "aliases": (
            "teras", "depan", "teras depan", "terrace",
            "lampu teras", "lampu depan", "lampu teras depan", "lampu luar",
        ),
    },
    "6": {
        "name": "Basement",
        "location": "basement",
        "color": "red",
        "device": "Alarm",
        "aliases": (
            "basement", "alarm", "sirine", "siren", "bahaya",
            "alarm rumah", "alarm bahaya", "keamanan", "security",
            "sirine alarm", "alarm basement", "sirine bahaya",
        ),
    },
    "7": {
        "name": "Kamar Tidur 2",
        "location": "bedroom_2",
        "color": "white",
        "device": "Lampu kamar kedua",
        "aliases": (
            "kamar tidur 2", "kamar tidur dua", "kamar 2", "kamar dua",
            "kamar kedua", "bedroom 2", "second bedroom", "kamar tidur kedua",
            "lampu kamar tidur 2", "lampu kamar tidur dua", "lampu kamar 2",
            "lampu kamar dua", "lampu kamar kedua", "lampu anak",
        ),
    },
    "8": {
        "name": "Ruang AC",
        "location": "ac_room",
        "color": "blue",
        "device": "AC",
        "aliases": (
            "ruang ac", "ac", "air conditioner", "kipas", "pendingin",
            "pendingin ruangan", "ac rumah", "ac kamar", "pendingin udara",
            "ac ruang tamu", "ventilasi",
        ),
    },
}
SMART_HOME_CHANNELS = tuple(SMART_HOME_RELAYS.keys())
SMART_HOME_VALID_ROOM_HINT = ", ".join(meta["name"] for meta in SMART_HOME_RELAYS.values())
SMART_HOME_AMBIGUOUS_TARGETS = {
    "kamar": ("4", "7"),
    "kamar tidur": ("4", "7"),
    "bedroom": ("4", "7"),
}
SMART_HOME_ON_ACTIONS = {
    "on", "turn on", "nyala", "nyalakan", "hidup", "hidupkan",
    "1", "true", "aktif", "aktifkan",
    "fungsikan", "operasikan", "jalankan", "bunyikan", "dinginkan", "buka", "start",
    "fungsikanlah", "fungsikan dong", "hidupkanlah", "nyalakanlah", "bunyikanlah",
    "tarik", "dorong", "putar", "geser", "angkat", "naikkan", "naik",
}
SMART_HOME_OFF_ACTIONS = {
    "off", "turn off", "mati", "matikan", "padam", "padamkan",
    "0", "false", "nonaktif", "nonaktifkan",
    "hentikan", "senyapkan", "diamkan", "stop", "close", "tutup",
    "matikanlah", "padamkanlah", "hentikanlah", "senyapkanlah",
    "lepas", "kunci", "turunkan", "turun",
}

# Build channel alias lookup
SMART_HOME_CHANNEL_ALIASES: dict = {}
for _ch, _meta in SMART_HOME_RELAYS.items():
    _aliases = set(_meta["aliases"])
    _aliases.update({_ch, f"ch {_ch}", f"ch{_ch}", f"channel {_ch}", f"kanal {_ch}"})
    SMART_HOME_CHANNEL_ALIASES[_ch] = _aliases

# ── Firmware Marketplace ───────────────────────────────────────────────────
MARKETPLACE_ADMIN_FEE_FLAT = int(os.getenv("MARKETPLACE_ADMIN_FEE_FLAT", "1500"))
MARKETPLACE_ADMIN_FEE_PERCENT = float(os.getenv("MARKETPLACE_ADMIN_FEE_PERCENT", "0.0"))
MARKETPLACE_PAYMENT_PROVIDER = os.getenv("MARKETPLACE_PAYMENT_PROVIDER", "simulator").strip().lower()
MINIMUM_WITHDRAWAL = int(os.getenv("MINIMUM_WITHDRAWAL", "10000"))
WITHDRAWAL_FEE = int(os.getenv("WITHDRAWAL_FEE", "0"))

# S3 / Object Storage (NepalCloud / AWS / Cloudflare R2 / MinIO)
S3_ENDPOINT = os.getenv("S3_ENDPOINT", "").strip()
S3_REGION = os.getenv("S3_REGION", "us-east-1").strip()
S3_BUCKET_PUBLIC = os.getenv("S3_BUCKET_PUBLIC", "xiaozhi-public").strip()
S3_BUCKET_PRIVATE = os.getenv("S3_BUCKET_PRIVATE", "xiaozhi-private").strip()
S3_ACCESS_KEY = os.getenv("S3_ACCESS_KEY", "").strip()
S3_SECRET_KEY = os.getenv("S3_SECRET_KEY", "").strip()
S3_USE_SSL = os.getenv("S3_USE_SSL", "true").strip().lower() == "true"

# Payment Secrets
XENDIT_SECRET_KEY = os.getenv("XENDIT_SECRET_KEY", "").strip()
XENDIT_WEBHOOK_TOKEN = os.getenv("XENDIT_WEBHOOK_TOKEN", "").strip()
MIDTRANS_SERVER_KEY = os.getenv("MIDTRANS_SERVER_KEY", "").strip()
MIDTRANS_CLIENT_KEY = os.getenv("MIDTRANS_CLIENT_KEY", "").strip()
MIDTRANS_IS_PRODUCTION = os.getenv("MIDTRANS_IS_PRODUCTION", "false").strip().lower() == "true"

# ── Firebase Integration ──────────────────────────────────────────────────
FIREBASE_API_KEY = os.getenv("FIREBASE_API_KEY", "").strip()
FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "espbridge-companion-2026-d2c93").strip()
FIREBASE_RTDB_URL = os.getenv(
    "FIREBASE_RTDB_URL",
    "https://espbridge-companion-2026-d2c93-default-rtdb.asia-southeast1.firebasedatabase.app"
).strip()

