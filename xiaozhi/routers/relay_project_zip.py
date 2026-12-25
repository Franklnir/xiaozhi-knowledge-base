"""Arduino project archive download for a user's relay room."""

import io
import os
from pathlib import Path
import re
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from xiaozhi.core.utils import (
    slugify_topic_part,
)
from xiaozhi.dependencies import (
    get_current_user,
    get_store,
)


router = APIRouter()


def _cpp_escape(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "")
    )


def _relay_mqtt_device_credentials() -> tuple[str, str]:
    username = os.getenv("MQTT_DEVICE_USERNAME", "xiaozhi_device").strip() or "xiaozhi_device"
    password = os.getenv("MQTT_DEVICE_PASSWORD", "").strip()
    return _cpp_escape(username), _cpp_escape(password)


@router.api_route("/api/relay-nyata/{room_id}/download-project-zip", methods=["GET", "POST"])
async def download_arduino_project_zip(room_id: int, request: Request):
    """
    Generate fully self-contained Plug-and-Play Arduino project .ZIP
    including the custom .ino sketch and pre-bundled libraries (ArduinoJson & PubSubClient).
    Supports both POST (with custom edited code from web UI) and GET.
    """
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Silakan login terlebih dahulu.")

    store = get_store()
    room = store.get_relay_room(user["id"], room_id)
    if not room:
        raise HTTPException(status_code=404, detail="Ruangan tidak ditemukan.")

    body = {}
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}

    code = body.get("code", "")
    board_name = body.get("board", "ESP32-C3 (RISC-V)")
    room_name = room.get("nama_tempat", "Smart_Home")
    folder_slug = re.sub(r'[^a-zA-Z0-9_]+', '_', room_name).strip('_') or f"Room_{room_id}"
    topic_slug = slugify_topic_part(str(room.get("api_slug") or room_name))
    folder_name = f"{folder_slug}_ESP32_Relay"

    if not code:
        board_lower = board_name.lower()
        if "esp01" in board_lower or "esp-01" in board_lower or "01s" in board_lower:
            default_pins = [0]  # ESP-01 / ESP-01S WAJIB HANYA 1 RELAY (GPIO 0)
            led_pin = 2
            led_active_low = "true"
        elif "n16r8" in board_lower or ("s3" in board_lower and "16" in board_lower):
            default_pins = [1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21]
            led_pin = 21
            led_active_low = "false"
        elif "s2" in board_lower:
            default_pins = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
            led_pin = 15
            led_active_low = "false"
        elif "s3" in board_lower:
            default_pins = [1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17]
            led_pin = 21
            led_active_low = "false"
        elif "c3" in board_lower:
            default_pins = [4, 5, 6, 7, 10, 3, 1, 0]
            led_pin = 8
            led_active_low = "true"
        elif "8266" in board_lower:
            default_pins = [5, 4, 14, 12, 13]  # Pin aman ESP8266 (bebas strapping 0, 2, 15)
            led_pin = 2
            led_active_low = "true"
        else:
            default_pins = [4, 16, 17, 18, 19, 21, 22, 23, 25, 26, 27, 32, 33, 5, 13, 14]
            led_pin = 2
            led_active_low = "false"

        wifi_include = "#include <ESP8266WiFi.h>" if ("8266" in board_lower or "esp01" in board_lower or "esp-01" in board_lower or "01s" in board_lower) else "#include <WiFi.h>"
        num_relays = max(1, min(len(room.get("relays", [])) or int(room.get("jumlah_relay", 2) or 2), len(default_pins)))
        pins_str = ", ".join(str(p) for p in default_pins[:num_relays])
        states_str = ", ".join(["false"] * num_relays)
        mqtt_user, mqtt_pass = _relay_mqtt_device_credentials()

        code = f"""/*
 * ============================================================
 * FIRMWARE RELAY NYATA XIAOZHI AI (HYBRID GO + MQTT)
 * ============================================================
 * Mikrokontroler: {board_name}
 * Fitur:
 * 1. Hybrid Environment: Auto-detect Wokwi Simulator vs Hardware Fisik
 * 2. Event-Driven MQTT ke Mosquitto (Xiaozhi Gateway)
 * 3. 2-Way Hardware Feedback & LWT (Last Will & Testament)
 * 4. Deduplikasi Command ID (Anti retransmisi)
 * 5. Serial CLI Control: 'status', 'all on', 'all off', '1 on', dll.
 * ============================================================
 */

{wifi_include}
#include <PubSubClient.h>
#include <ArduinoJson.h>
#if defined(ESP32)
#include <esp_wifi.h>
#endif

// ============================================================
// 1. KONFIGURASI WIFI RUMAH
// ============================================================
const char* WIFI_SSID     = "WIFI_RUMAH_ANDA";
const char* WIFI_PASSWORD = "PASSWORD_WIFI";

// ============================================================
// 2. KONFIGURASI MQTT BROKER MOSQUITTO (XIAOZHI GATEWAY)
// ============================================================
const char* MQTT_BROKER   = "mqtt.xiaozhiscig.biz.id";
const int   MQTT_PORT     = 1883;
const char* MQTT_USERNAME = "{mqtt_user}";
const char* MQTT_PASSWORD = "{mqtt_pass}";
const char* CLIENT_ID     = "{room.get('api_client_id', 'esp32_relay')}";
const char* DEVICE_TOKEN  = "{room.get('api_token', '')}";

const char* TOPIC_COMMAND      = "xiaozhi/relay/{topic_slug}/set";
const char* TOPIC_STATE        = "xiaozhi/relay/{topic_slug}/state";
const char* TOPIC_AVAILABILITY = "xiaozhi/relay/{topic_slug}/availability";
const char* TOPIC_ERROR        = "xiaozhi/relay/{topic_slug}/err";

// ============================================================
// 3. KONFIGURASI PIN RELAY {board_name}
// ============================================================
const int NUM_RELAYS = {num_relays};
const int RELAY_PINS[NUM_RELAYS] = {{ {pins_str} }};

// ACTIVE LOW: Relay menyala saat pin bernilai LOW (GND)
const bool RELAY_ACTIVE_LOW = true;

bool relayStates[NUM_RELAYS] = {{ {states_str} }};

// Ring buffer untuk deduplikasi command ID
const int DEDUP_SLOTS = 10;
String processedCmds[DEDUP_SLOTS];
int dedupHead = 0;

WiFiClient espClient;
PubSubClient mqttClient(espClient);

unsigned long lastMqttRetry = 0;
unsigned long lastHeartbeat = 0;
unsigned long lastStatusPrint = 0;
unsigned long wifiDisconnectSince = 0;

// ============================================================
// 4. INDIKATOR STATUS & AKTIVITAS LED ONBOARD
// ============================================================
const int STATUS_LED_PIN = {led_pin};
const bool STATUS_LED_ACTIVE_LOW = {led_active_low};

unsigned long ledActivityUntil = 0;
int ledActivityBlinks = 0;

void setStatusLed(bool on) {{
    if (STATUS_LED_PIN < 0) return;
    digitalWrite(STATUS_LED_PIN, STATUS_LED_ACTIVE_LOW ? (on ? LOW : HIGH) : (on ? HIGH : LOW));
}}

void triggerActivityLed(int numBlinks = 2) {{
    ledActivityBlinks = numBlinks * 2;
    ledActivityUntil = millis();
}}

void updateStatusLed() {{
    if (STATUS_LED_PIN < 0) return;
    unsigned long now = millis();

    // 1. Jika OFFLINE (WiFi atau MQTT terputus): LED mati total (tidak berkedip)
    if (WiFi.status() != WL_CONNECTED || !mqttClient.connected()) {{
        setStatusLed(false);
        return;
    }}

    // 2. Jika ada aktivitas data masuk / keluar: Kedip cepat (60ms ON / 60ms OFF)
    if (ledActivityBlinks > 0) {{
        if (now >= ledActivityUntil) {{
            bool turnOn = (ledActivityBlinks % 2 != 0);
            setStatusLed(turnOn);
            ledActivityBlinks--;
            ledActivityUntil = now + 60;
        }}
        return;
    }}

    // 3. Jika ONLINE normal (Standby): Denyut halus (Heartbeat: 80ms ON tiap 1.5 detik)
    unsigned long cycle = now % 1500;
    if (cycle < 80) {{
        setStatusLed(true);
    }} else {{
        setStatusLed(false);
    }}
}}

bool isDuplicate(const String& id) {{
    if (id.length() == 0) return false;
    for (int i = 0; i < DEDUP_SLOTS; i++) {{
        if (processedCmds[i] == id) return true;
    }}
    return false;
}}

void markProcessed(const String& id) {{
    if (id.length() == 0) return;
    processedCmds[dedupHead] = id;
    dedupHead = (dedupHead + 1) % DEDUP_SLOTS;
}}

void applyRelay(int index, bool turnOn) {{
    if (index < 0 || index >= NUM_RELAYS) return;
    uint8_t level = RELAY_ACTIVE_LOW ? (turnOn ? LOW : HIGH) : (turnOn ? HIGH : LOW);
    digitalWrite(RELAY_PINS[index], level);
    relayStates[index] = turnOn;
    Serial.printf("[STATUS RELAY] ⚡ CH %d (GPIO %d) -> %s (Pin Level: %s)\\n",
                  index + 1, RELAY_PINS[index], turnOn ? "🟢 ON (Menyala)" : "⚪ OFF (Padam)", level == HIGH ? "HIGH" : "LOW");
}}

void printSystemStatus() {{
    Serial.println("\\n============================================================");
    Serial.println("   📊 STATUS REAL-TIME: XIAOZHI ESP32 SMART RELAY (24/7)");
    Serial.println("============================================================");
    unsigned long upSec = millis() / 1000;
    unsigned long upDays = upSec / 86400;
    unsigned long upHours = (upSec % 86400) / 3600;
    unsigned long upMins = (upSec % 3600) / 60;
    unsigned long upSecs = upSec % 60;
    if (upDays > 0) {{
        Serial.printf("⏱️  Uptime        : %lu hari, %lu jam, %lu menit, %lu detik\\n", upDays, upHours, upMins, upSecs);
    }} else {{
        Serial.printf("⏱️  Uptime        : %lu jam, %lu menit, %lu detik\\n", upHours, upMins, upSecs);
    }}
    #if defined(ESP32) || defined(ESP8266)
    Serial.printf("💾 RAM Bebas (Heap): %u bytes (Stabil)\\n", ESP.getFreeHeap());
    #endif
    Serial.printf("📶 WiFi Status   : %s\\n", (WiFi.status() == WL_CONNECTED) ? "TERHUBUNG (Online)" : "TERPUTUS (Offline)");
    if (WiFi.status() == WL_CONNECTED) {{
        Serial.printf("🌐 IP Address    : %s\\n", WiFi.localIP().toString().c_str());
        Serial.printf("📡 Sinyal (RSSI) : %d dBm\\n", WiFi.RSSI());
    }}
    Serial.printf("🔌 MQTT Broker   : %s (%s:%d)\\n", mqttClient.connected() ? "TERHUBUNG (Online)" : "TERPUTUS (Offline)", MQTT_BROKER, MQTT_PORT);
    Serial.printf("🏠 Ruangan       : %s\\n", "{room_name}");
    Serial.printf("🆔 Client ID     : %s\\n", CLIENT_ID);
    Serial.println("------------------------------------------------------------");
    Serial.println("⚡ STATUS CHANNEL RELAY SAAT INI:");
    for (int i = 0; i < NUM_RELAYS; i++) {{
        Serial.printf("   • Channel %d (GPIO %2d) : %s\\n", 
                      i + 1, RELAY_PINS[i], relayStates[i] ? "🟢 [ON  / MENYALA]" : "⚪ [OFF / PADAM]");
    }}
    Serial.println("============================================================");
    Serial.println("💡 Bantuan: Ketik 'status' di Serial Monitor untuk cek status kapan saja.");
    Serial.println("💡 Kontrol: Ketik '1 on', '1 off', 'all on', atau 'all off' untuk uji coba.");
    Serial.println("============================================================\\n");
}}

void publishState(int relayIndex, const String& cmdId) {{
    if (!mqttClient.connected()) return;

    StaticJsonDocument<256> doc;
    doc["cmd_id"] = cmdId;
    doc["relay"] = relayIndex + 1;
    doc["status"] = relayStates[relayIndex] ? "ON" : "OFF";
    doc["uptime_sec"] = millis() / 1000;
    doc["rssi"] = WiFi.RSSI();

    char buffer[256];
    size_t len = serializeJson(doc, buffer);
    mqttClient.publish(TOPIC_STATE, (uint8_t*)buffer, len, false);
    triggerActivityLed(2);
    Serial.printf("[STATUS MQTT] 📤 State terkirim ke Broker: CH %d = %s (Cmd: %s)\\n", 
                  relayIndex + 1, relayStates[relayIndex] ? "ON" : "OFF", cmdId.c_str());
}}

void mqttCallback(char* topic, byte* payload, unsigned int length) {{
    triggerActivityLed(2);
    Serial.printf("[MQTT RECV] Pesan diterima di topic [%s]\\n", topic);

    StaticJsonDocument<512> doc;
    DeserializationError err = deserializeJson(doc, payload, length);
    if (err) {{
        Serial.printf("[MQTT ERR] Gagal parse JSON payload: %s\\n", err.c_str());
        return;
    }}

    String cmdId = doc["cmd_id"] | "";
    int relayNum = doc["relay"] | 0;
    String action = doc["action"] | "";
    action.toUpperCase();

    int idx = relayNum - 1;
    if (idx < 0 || idx >= NUM_RELAYS) {{
        Serial.printf("[WARN] Channel %d di luar batas konfigurasi (Max: %d)\\n", relayNum, NUM_RELAYS);
        return;
    }}

    if (isDuplicate(cmdId)) {{
        Serial.printf("[DEDUP] Perintah %s sudah pernah diproses. Mengirim state ulang.\\n", cmdId.c_str());
        publishState(idx, cmdId);
        return;
    }}

    if (action == "ON") {{
        applyRelay(idx, true);
    }} else if (action == "OFF") {{
        applyRelay(idx, false);
    }} else if (action == "TOGGLE") {{
        applyRelay(idx, !relayStates[idx]);
    }} else {{
        return;
    }}

    markProcessed(cmdId);
    publishState(idx, cmdId);
}}

void connectWiFi() {{
    if (WiFi.status() == WL_CONNECTED) return;

    Serial.println("\\n[WIFI] Memulai pemindaian access point...");

    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    #if defined(ESP32)
    // Keep Wi-Fi power save disabled in both simulator and hardware modes to protect MQTT keepalive.
    WiFi.setSleep(false);
    #endif
    WiFi.disconnect(true, true);
    delay(100);

    #if defined(ESP32)
    // Buka frekuensi region Indonesia (Channel 1-13)
    wifi_country_t country = {{
        .cc = "ID",
        .schan = 1,
        .nchan = 13,
        .max_tx_power = 78,
        .policy = WIFI_COUNTRY_POLICY_AUTO
    }};
    esp_wifi_set_country(&country);

    WiFi.setTxPower(WIFI_POWER_18_5dBm);
    #endif

    int n = WiFi.scanNetworks(false, true);
    bool isWokwi = false;
    int targetIndex = -1;

    for (int i = 0; i < n; ++i) {{
        String ssidFound = WiFi.SSID(i);
        if (ssidFound == "Wokwi-GUEST") {{
            isWokwi = true;
        }}
        if (ssidFound == WIFI_SSID) {{
            targetIndex = i;
        }}
    }}

    if (isWokwi && targetIndex == -1) {{
        // Lingkungan Simulator Wokwi
        Serial.println("[WIFI] Lingkungan terdeteksi: SIMULATOR WOKWI");
        Serial.println("[WIFI] Menghubungkan ke access point virtual 'Wokwi-GUEST'...");
        WiFi.scanDelete();
        WiFi.begin("Wokwi-GUEST", "", 6);
    }} else if (targetIndex != -1) {{
        // Lingkungan Hardware Nyata
        int chan = WiFi.channel(targetIndex);
        uint8_t bssid[6] = {{0}};
        memcpy(bssid, WiFi.BSSID(targetIndex), sizeof(bssid));
        Serial.printf("[WIFI] Lingkungan terdeteksi: HARDWARE FISIK NYATA\\n");
        Serial.printf("[WIFI] Mengunci ke '%s' (Kanal: %d, RSSI: %d dBm)...\\n", WIFI_SSID, chan, WiFi.RSSI(targetIndex));
        WiFi.scanDelete();
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD, chan, bssid);
    }} else {{
        // Fallback tangguh: jika SSID belum muncul di scan (sinyal lambat/hidden/cold-boot), tetap hubungkan langsung
        Serial.printf("[WIFI] ⚠️ SSID '%s' belum muncul di scan; mencoba koneksi langsung...\\n", WIFI_SSID);
        WiFi.scanDelete();
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }}

    int timeout = 0;
    while (WiFi.status() != WL_CONNECTED && timeout < 35) {{
        delay(500);
        Serial.print(".");
        timeout++;
    }}
    Serial.println();

    if (WiFi.status() == WL_CONNECTED) {{
        Serial.println("[WIFI] ✅ BERHASIL TERHUBUNG!");
        Serial.printf("[WIFI] IP Address  : %s\\n", WiFi.localIP().toString().c_str());
        Serial.printf("[WIFI] Gateway     : %s\\n", WiFi.gatewayIP().toString().c_str());
        Serial.printf("[WIFI] Signal RSSI : %d dBm\\n\\n", WiFi.RSSI());
    }} else {{
        Serial.printf("[WIFI] ❌ Gagal terhubung (Status: %d)\\n", WiFi.status());
    }}
}}

void reconnectMQTT() {{
    if (mqttClient.connected()) return;
    if (WiFi.status() != WL_CONNECTED) return;

    Serial.print("[MQTT] Menghubungkan ke broker Mosquitto...");
    espClient.stop();
    delay(50);

    // Dynamic Client ID: sertakan ID chip hardware unik agar jika 2 board memakai slug sama tidak saling kick
    char dynamicClientId[64];
    #if defined(ESP32)
    uint32_t chipId = (uint32_t)ESP.getEfuseMac();
    snprintf(dynamicClientId, sizeof(dynamicClientId), "%s-%06X", CLIENT_ID, chipId & 0xFFFFFF);
    #elif defined(ESP8266)
    snprintf(dynamicClientId, sizeof(dynamicClientId), "%s-%06X", CLIENT_ID, ESP.getChipId() & 0xFFFFFF);
    #else
    snprintf(dynamicClientId, sizeof(dynamicClientId), "%s", CLIENT_ID);
    #endif

    // LWT: Jika koneksi putus mendadak, Mosquitto otomatis mempublikasikan "offline"
    bool mqttConnected = false;
    if (MQTT_USERNAME[0] != '\\0' && MQTT_PASSWORD[0] != '\\0') {{
        mqttConnected = mqttClient.connect(
            dynamicClientId,
            MQTT_USERNAME,
            MQTT_PASSWORD,
            TOPIC_AVAILABILITY,
            1,
            true,
            "offline"
        );
    }} else {{
        mqttConnected = mqttClient.connect(dynamicClientId, TOPIC_AVAILABILITY, 1, true, "offline");
    }}
    if (mqttConnected) {{
        triggerActivityLed(3);
        Serial.printf(" BERHASIL! (ID: %s, Auth: %s)\\n", dynamicClientId, (MQTT_USERNAME[0] != '\\0' && MQTT_PASSWORD[0] != '\\0') ? MQTT_USERNAME : "anonymous");
        mqttClient.publish(TOPIC_AVAILABILITY, "online", true);
        mqttClient.subscribe(TOPIC_COMMAND, 1);
        Serial.printf("[MQTT] Subscribed ke topic: %s\\n", TOPIC_COMMAND);

        for (int i = 0; i < NUM_RELAYS; i++) {{
            publishState(i, "init_boot");
        }}
        Serial.println("[MQTT] ✅ Status awal seluruh relay berhasil dipublikasikan.");
    }} else {{
        Serial.printf(" GAGAL (rc=%d). Coba lagi dalam 5 detik.\\n", mqttClient.state());
    }}
}}

void handleSerialInput() {{
    if (!Serial.available()) return;
    String cmd = Serial.readStringUntil('\\n');
    cmd.trim();
    if (cmd.length() == 0) return;

    if (cmd.equalsIgnoreCase("status") || cmd.equalsIgnoreCase("s")) {{
        printSystemStatus();
    }} else if (cmd.equalsIgnoreCase("help") || cmd.equalsIgnoreCase("?")) {{
        Serial.println("\\n--- DAFTAR PERINTAH SERIAL MONITOR ---");
        Serial.println("status          : Tampilkan ringkasan status sistem & relay lengkap");
        Serial.println("all on          : Nyalakan semua channel relay");
        Serial.println("all off         : Matikan semua channel relay");
        Serial.println("<no> on         : Contoh '1 on' untuk menyalakan Channel 1");
        Serial.println("<no> off        : Contoh '1 off' untuk mematikan Channel 1");
        Serial.println("<no> toggle     : Contoh '1 toggle' untuk toggle Channel 1");
        Serial.println("---------------------------------------\\n");
    }} else if (cmd.equalsIgnoreCase("all on")) {{
        Serial.println("[SERIAL] ⚡ Menyalakan SEMUA channel relay...");
        for (int i = 0; i < NUM_RELAYS; i++) {{ 
            applyRelay(i, true); 
            publishState(i, "serial_all_on"); 
        }}
        printSystemStatus();
    }} else if (cmd.equalsIgnoreCase("all off")) {{
        Serial.println("[SERIAL] ⚡ Mematikan SEMUA channel relay...");
        for (int i = 0; i < NUM_RELAYS; i++) {{ 
            applyRelay(i, false); 
            publishState(i, "serial_all_off"); 
        }}
        printSystemStatus();
    }} else {{
        int spaceIdx = cmd.indexOf(' ');
        int ch = 0;
        String act = "";
        if (spaceIdx > 0) {{
            ch = cmd.substring(0, spaceIdx).toInt();
            act = cmd.substring(spaceIdx + 1);
            act.trim();
            act.toUpperCase();
        }} else {{
            // Tanpa aksi eksplisit (misal hanya angka 1 akibat noise/glitch serial RX),
            // abaikan demi keamanan anti-glitch agar relay tidak ter-toggle sendiri.
            ch = cmd.toInt();
            act = "";
        }}

        int idx = ch - 1;
        if (idx >= 0 && idx < NUM_RELAYS) {{
            if (act == "ON") {{
                applyRelay(idx, true);
                publishState(idx, "serial_cmd");
            }} else if (act == "OFF") {{
                applyRelay(idx, false);
                publishState(idx, "serial_cmd");
            }} else if (act == "TOGGLE") {{
                applyRelay(idx, !relayStates[idx]);
                publishState(idx, "serial_toggle");
            }} else {{
                Serial.printf("[SERIAL WARN] Perintah tidak lengkap untuk channel %d. Gunakan '%d on', '%d off', atau '%d toggle'. Diabaikan demi keamanan.\\n", ch, ch, ch, ch);
            }}
        }} else {{
            Serial.printf("[SERIAL] Perintah '%s' tidak dikenal. Ketik 'help' atau 'status'.\\n", cmd.c_str());
        }}
    }}
}}

void setup() {{
    Serial.begin(115200);
#if defined(ESP32)
    Serial.setTxTimeoutMs(0); // Non-blocking jika dihidupkan dengan charger tanpa PC
#endif
    Serial.setTimeout(50);

    // Sinkronisasi port USB CDC Serial
    unsigned long startSerial = millis();
    while (!Serial && (millis() - startSerial < 3000)) {{
        delay(10);
    }}
    delay(400);

    // Inisialisasi pin relay dengan proteksi anti-chattering saat startup
    for (int i = 0; i < NUM_RELAYS; i++) {{
        digitalWrite(RELAY_PINS[i], RELAY_ACTIVE_LOW ? HIGH : LOW);
        pinMode(RELAY_PINS[i], OUTPUT);
        relayStates[i] = false;
    }}

    // Inisialisasi pin status LED bawaan board
    if (STATUS_LED_PIN >= 0) {{
        pinMode(STATUS_LED_PIN, OUTPUT);
        setStatusLed(false);
    }}

    Serial.println("\\n==========================================");
    Serial.printf(" XIAOZHI SMART RELAY (%s) BOOTED\\n", "{board_name}");
    Serial.printf(" Client ID      : %s\\n", CLIENT_ID);
    Serial.printf(" Active Channels: %d\\n", NUM_RELAYS);
    Serial.println("==========================================");

    connectWiFi();

    mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
    mqttClient.setCallback(mqttCallback);
    mqttClient.setBufferSize(512);
    mqttClient.setKeepAlive(30);

    if (WiFi.status() == WL_CONNECTED) {{
        reconnectMQTT();
    }}

    printSystemStatus();
}}

void loop() {{
    updateStatusLed();
    unsigned long now = millis();

    // Service MQTT first so serial input or other work cannot starve keepalive packets.
    if (mqttClient.connected() && !mqttClient.loop()) {{
        Serial.printf("[MQTT] Loop terputus (state=%d); reconnect akan dicoba.\\n", mqttClient.state());
    }}

    handleSerialInput();

    // Reconnect Wi-Fi berkala jika koneksi terputus (Failsafe 24/7)
    if (WiFi.status() != WL_CONNECTED) {{
        if (wifiDisconnectSince == 0) {{
            wifiDisconnectSince = now;
        }} else if (now - wifiDisconnectSince >= 300000) {{ // 5 menit terputus total
            Serial.println("\\n[FAILSAFE 24/7] Wi-Fi terputus > 5 menit. Merestart mikrokontroler demi stabilitas...");
            delay(500);
            ESP.restart();
        }}
        if (now - lastMqttRetry >= 10000) {{
            lastMqttRetry = now;
            connectWiFi();
        }}
        return;
    }} else {{
        wifiDisconnectSince = 0;
    }}

    // Reconnect MQTT berkala
    if (!mqttClient.connected()) {{
        if (now - lastMqttRetry >= 5000) {{
            lastMqttRetry = now;
            reconnectMQTT();
        }}
    }} else {{
        // Heartbeat berkala tiap 15 detik (menjaga NAT router firewall tetap terbuka 24/7)
        if (now - lastHeartbeat >= 15000) {{
            lastHeartbeat = now;
            mqttClient.publish(TOPIC_AVAILABILITY, "online", true);
        }}
    }}

    // Tampilkan ringkasan status di Serial Monitor tiap 30 detik
    if (now - lastStatusPrint >= 30000) {{
        lastStatusPrint = now;
        #if defined(ESP32) || defined(ESP8266)
        uint32_t freeRam = ESP.getFreeHeap();
        #else
        uint32_t freeRam = 0;
        #endif
        Serial.printf("[STATUS LIVE] ⏱️ %lus | RAM: %uB | RSSI: %d dBm | MQTT: %s | Relay: [", 
                      now / 1000, freeRam, WiFi.RSSI(), 
                      mqttClient.connected() ? "ONLINE" : "OFFLINE");
        for (int i = 0; i < NUM_RELAYS; i++) {{
            Serial.printf("CH%d:%s%s", i + 1, relayStates[i] ? "ON" : "OFF", (i < NUM_RELAYS - 1) ? " " : "");
        }}
        Serial.println("]");
    }}
}}
"""

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        # 1. Custom Sketch .ino
        ino_filename = f"{folder_name}/{folder_name}.ino"
        zf.writestr(ino_filename, code.encode("utf-8"))

        # 2. README Plug & Play
        readme_content = f"""====================================================================
  PANDUAN LENGKAP PLUG & PLAY: ESP32 SMART RELAY XIAOZHI
  Ruangan : {room_name} ({board_name})
  Broker  : 163.61.58.235:1883 (Mosquitto)
====================================================================

Langkah 1: Pasang Library ke Arduino IDE (Hanya 1x Saja)
-------------------------------------------------------
Di dalam folder 'libraries/' sudah tersedia 2 file library:
1. 'ArduinoJson.zip'
2. 'PubSubClient.zip'

Cara Pasang:
a. Buka aplikasi Arduino IDE di komputer / laptop Anda.
b. Klik Menu: Sketch -> Include Library -> Add .ZIP Library...
c. Pilih file 'ArduinoJson.zip' dari folder libraries ini.
d. Ulangi untuk file 'PubSubClient.zip'.

Langkah 2: Buka dan Upload Kodingan
-------------------------------------------------------
a. Buka file '{folder_name}.ino' di Arduino IDE.
b. Pada menu 'Tools' -> 'Board', pilih board ESP32 Anda ({board_name}).
c. Hubungkan kabel USB ESP32 ke laptop, lalu pilih Port COM yang muncul.
d. Klik tombol panah kanan (Upload).

SELESAI!
ESP32 Anda otomatis menyambung ke Wi-Fi dan langsung sinkron
dengan website https://xiaozhiscig.biz.id/relay-nyata
====================================================================
"""
        zf.writestr(f"{folder_name}/README_PANDUAN_PLUG_PLAY.txt", readme_content.encode("utf-8"))

        # 3. Include official library zips
        static_libs_dir = Path(__file__).resolve().parent.parent / "static" / "download" / "arduino_libs"
        lib_arduinojson = static_libs_dir / "ArduinoJson.zip"
        lib_pubsub = static_libs_dir / "PubSubClient.zip"

        if lib_arduinojson.exists():
            zf.write(lib_arduinojson, f"{folder_name}/libraries/ArduinoJson.zip")
        if lib_pubsub.exists():
            zf.write(lib_pubsub, f"{folder_name}/libraries/PubSubClient.zip")

    zip_buffer.seek(0)
    zip_bytes = zip_buffer.getvalue()

    filename = f"{folder_slug}_esp32_relay_complete.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-cache",
        }
    )
