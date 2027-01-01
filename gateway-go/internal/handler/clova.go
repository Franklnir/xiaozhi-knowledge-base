package handler

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"strconv"
	"strings"
	"time"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

// ClovaMQTTPublisher abstracts MQTT publishing for testability.
type ClovaMQTTPublisher interface {
	PublishClovaCommand(ownerID int64, mac string, payload []byte) error
}

// ClovaAlarmSyncer loads owner+device-scoped alarm schedules for zero-polling WSS sync.
type ClovaAlarmSyncer interface {
	GetOwnerAlarms(ctx context.Context, ownerID int64, mac string) ([]store.ClovaAlarmSlot, error)
}

// ClovaHandler exposes tenant-scoped internal endpoints for Clova ON+ telemetry and commands.
type ClovaHandler struct {
	cfg           *config.Config
	deviceHub     *hub.DeviceHub
	userEventHub  *hub.UserEventHub
	mqttPub       ClovaMQTTPublisher
	tokenVerifier ClovaTokenVerifier
	audioStore    *store.AudioStore
	alarmStore    ClovaAlarmSyncer
	playlists     *clovaPlaylistManager
}

func NewClovaHandler(cfg *config.Config, deviceHub *hub.DeviceHub) *ClovaHandler {
	return &ClovaHandler{
		cfg:       cfg,
		deviceHub: deviceHub,
		playlists: newClovaPlaylistManager(),
	}
}

func (h *ClovaHandler) AttachAudioStore(audioStore *store.AudioStore) {
	h.audioStore = audioStore
}

func (h *ClovaHandler) AttachAlarmStore(alarmStore ClovaAlarmSyncer) {
	h.alarmStore = alarmStore
}

func (h *ClovaHandler) AttachRealtime(userEventHub *hub.UserEventHub, mqttPub ClovaMQTTPublisher) {
	h.userEventHub = userEventHub
	h.mqttPub = mqttPub
}

func (h *ClovaHandler) authorizeInternal(r *http.Request) bool {
	if h.cfg == nil || strings.TrimSpace(h.cfg.InternalAPIKey) == "" {
		// Allow loopback-only when no internal key is configured (local dev safety)
		remote := strings.TrimSpace(r.RemoteAddr)
		return strings.HasPrefix(remote, "127.0.0.1:") || strings.HasPrefix(remote, "[::1]:")
	}
	got := strings.TrimSpace(r.Header.Get("X-Internal-Key"))
	if got == "" {
		return false
	}
	return subtle.ConstantTimeCompare([]byte(got), []byte(h.cfg.InternalAPIKey)) == 1
}

func reqIDFrom(r *http.Request) string {
	return strings.TrimSpace(r.Header.Get("X-Request-ID"))
}

func isValidHexSHA256(s string) bool {
	if len(s) != 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F')) {
			return false
		}
	}
	return true
}

// HandleClovaStatus handles GET /api/internal/clova/status?owner_id=<id>
func (h *ClovaHandler) HandleClovaStatus(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	ownerID, err := strconv.ParseInt(strings.TrimSpace(r.URL.Query().Get("owner_id")), 10, 64)
	if err != nil || ownerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}
	devices := h.deviceHub.ListByOwner(ownerID, "clova")
	plStates := make(map[string]ClovaPlaylistStateSnapshot, len(devices))
	for _, dev := range devices {
		plStates[dev.MAC] = h.GetClovaPlaylistState(ownerID, dev.MAC)
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"success":         true,
		"request_id":      reqID,
		"count":           len(devices),
		"devices":         devices,
		"playlist_states": plStates,
	})
}

// HandleClovaLogs handles GET /api/internal/clova/logs?owner_id=<id>&mac=<mac>
func (h *ClovaHandler) HandleClovaLogs(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	ownerID, err := strconv.ParseInt(strings.TrimSpace(r.URL.Query().Get("owner_id")), 10, 64)
	if err != nil || ownerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}
	targetMAC := store.NormalizeMAC(r.URL.Query().Get("mac"))
	logs, resolvedMAC, ok := h.deviceHub.GetClovaLogsForOwner(ownerID, targetMAC)
	deviceLogs, controlLogs, _, _ := h.deviceHub.GetClovaLogsSplitForOwner(ownerID, targetMAC)
	if !ok {
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success":    false,
			"error":      "clova device not connected for this owner",
			"request_id": reqID,
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"success":      true,
		"request_id":   reqID,
		"mac":          resolvedMAC,
		"logs":         logs,
		"device_logs":  deviceLogs,
		"control_logs": controlLogs,
	})
}

// HandleClovaCommand handles POST /api/internal/clova/command
// Whitelisted actions: reset_wifi, set_volume, set_eq, req_log, ota.
func (h *ClovaHandler) HandleClovaCommand(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	var req struct {
		OwnerID      int64                `json:"owner_id"`
		MAC          string               `json:"mac"`
		Action       string               `json:"action"`
		Confirmed    bool                 `json:"confirmed"`
		Volume       *int                 `json:"volume,omitempty"`
		EQ           []int                `json:"eq,omitempty"`
		EQEnabled    *bool                `json:"eq_enabled,omitempty"`
		EQPreset     string               `json:"eq_preset,omitempty"`
		LED          string               `json:"led,omitempty"`
		Muted        *bool                `json:"muted,omitempty"`
		Enabled      *bool                `json:"enabled,omitempty"`
		Mode         string               `json:"mode,omitempty"`
		Lines        int                  `json:"lines,omitempty"`
		Component    string               `json:"component,omitempty"`
		URL          string               `json:"url,omitempty"`
		SHA256       string               `json:"sha256,omitempty"`
		WaitAck      *bool                `json:"wait_ack,omitempty"`
		Preset       string               `json:"preset,omitempty"`
		SoundSource  string               `json:"sound_source,omitempty"`
		VideoID      string               `json:"video_id,omitempty"`
		Title        string               `json:"title,omitempty"`
		DurationSec  int                  `json:"duration_sec,omitempty"`
		StationID    string               `json:"station_id,omitempty"`
		StreamURL    string               `json:"stream_url,omitempty"`
		Tracks       []ClovaPlaylistTrack `json:"tracks,omitempty"`
		StartTrackID int64                `json:"start_track_id,omitempty"`
		StartIndex   int                  `json:"start_index,omitempty"`
		Shuffle      *bool                `json:"shuffle,omitempty"`
		RepeatCount  *int                 `json:"repeat_count,omitempty"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 65536)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json", "request_id": reqID})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}

	action := strings.ToLower(strings.TrimSpace(req.Action))
	// Remote Clova alarm presets OR Direct YouTube playlist alarm test
	if action == "alarm_play" {
		type alarmPresetMeta struct {
			Label    string
			Duration string
		}
		allowedPresets := map[string]alarmPresetMeta{
			"classic_bell":      {Label: "Bel Klasik", Duration: "00:08"},
			"digital_beep":      {Label: "Beep Digital", Duration: "00:08"},
			"morning_chime":     {Label: "Melodi Pagi", Duration: "00:08"},
			"siren_alert":       {Label: "Sirine Darurat", Duration: "00:08"},
			"doorbell_dingdong": {Label: "Bel Panggil", Duration: "00:06"},
			"mosque_chime":      {Label: "Chime Pengingat", Duration: "00:08"},
		}
		soundSource := strings.ToLower(strings.TrimSpace(req.SoundSource))
		if soundSource == "" {
			soundSource = "preset"
		}
		presetID := strings.ToLower(strings.TrimSpace(req.Preset))
		if presetID == "" && soundSource == "playlist" {
			presetID = "classic_bell"
		}
		meta, ok := allowedPresets[presetID]
		if !ok {
			if soundSource == "playlist" {
				presetID = "classic_bell"
				meta = allowedPresets[presetID]
			} else {
				writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "preset alarm tidak dikenal", "request_id": reqID})
				return
			}
		}
		targetMAC := store.NormalizeMAC(req.MAC)
		ownedDev, owned := h.deviceHub.FindOwnedClova(req.OwnerID, targetMAC)
		if !owned {
			writeJSON(w, http.StatusNotFound, map[string]any{
				"success":    false,
				"error":      "clova device not connected for this owner",
				"request_id": reqID,
			})
			return
		}

		var audioPayload []byte
		var alarmTitle string
		var logLabel string

		if soundSource == "playlist" {
			if strings.EqualFold(strings.TrimSpace(ownedDev.AudioMode), "server") {
				writeJSON(w, http.StatusConflict, map[string]any{
					"success":              false,
					"requires_direct_mode": true,
					"error":                "Fitur alarm dari Playlist Musik hanya mendukung mode Via Clova (Direct). Silakan aktifkan Via Clova (Direct) terlebih dahulu.",
					"request_id":           reqID,
				})
				return
			}
			vid := strings.TrimSpace(req.VideoID)
			if vid == "" || strings.HasPrefix(strings.ToLower(vid), "tt_") || strings.HasPrefix(strings.ToLower(vid), "radio:") {
				writeJSON(w, http.StatusBadRequest, map[string]any{
					"success":    false,
					"error":      "Alarm Playlist Direct hanya mendukung video YouTube yang valid.",
					"request_id": reqID,
				})
				return
			}
			cleanTitle := strings.TrimSpace(req.Title)
			if cleanTitle == "" {
				cleanTitle = "YouTube " + vid
			}
			durSec := req.DurationSec
			if durSec < 5 {
				durSec = 20
			} else if durSec > 300 {
				durSec = 300
			}
			alarmTitle = "Alarm Playlist: " + cleanTitle
			logLabel = "Playlist Direct: " + cleanTitle
			audioPayload, _ = json.Marshal(map[string]any{
				"type":                  "audio_command",
				"action":                "play",
				"mode":                  "clova",
				"is_alarm":              true,
				"sound_source":          "playlist",
				"alarm_fallback_preset": presetID,
				"video_id":              vid,
				"title":                 alarmTitle,
				"duration_sec":          durSec,
			})
		} else {
			baseURL := ""
			if h.cfg != nil {
				baseURL = strings.TrimRight(strings.TrimSpace(h.cfg.ServerBaseURL), "/")
			}
			if baseURL == "" {
				baseURL = "https://xiaozhiscig.biz.id"
			}
			alarmTitle = "Alarm: " + meta.Label
			logLabel = meta.Label
			audioPayload, _ = json.Marshal(map[string]any{
				"type":       "audio_command",
				"action":     "play",
				"mode":       "server",
				"video_id":   "alarm_" + presetID,
				"title":      alarmTitle,
				"stream_url": fmt.Sprintf("%s/api/clova/alarm/%s.mp3?fmt=mp3", baseURL, presetID),
				"duration":   meta.Duration,
			})
		}
		transport := ""
		sent := false
		if _, ok := h.deviceHub.EnqueueCommandForOwner(req.OwnerID, ownedDev.MAC, "clova", audioPayload); ok {
			sent = true
			transport = "ws"
		}
		if h.mqttPub != nil {
			if err := h.mqttPub.PublishClovaCommand(req.OwnerID, ownedDev.MAC, audioPayload); err == nil {
				sent = true
				if transport == "" {
					transport = "mqtt"
				} else {
					transport = "ws+mqtt"
				}
			}
		}
		if !sent {
			writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "error": "gagal mengirim perintah alarm ke Clova", "request_id": reqID})
			return
		}
		entry := h.deviceHub.AppendClovaLogWithSource(ownedDev.MAC, "control", "cmd", fmt.Sprintf("→ Alarm (%s) dikirim (%s)", logLabel, transport), reqID)
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
				"mac":    ownedDev.MAC,
				"source": "control",
				"entry":  entry,
			})
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"success":      true,
			"verified":     false,
			"ack_status":   "sent",
			"request_id":   reqID,
			"mac":          ownedDev.MAC,
			"action":       action,
			"sound_source": soundSource,
			"preset":       presetID,
			"title":        alarmTitle,
			"transport":    transport,
		})
		return
	}
	// Clova Direct Live Radio (streams MP3 directly on Clova ON+, zero VPS bandwidth, BT-safe)
	if action == "radio_play" {
		targetMAC := store.NormalizeMAC(req.MAC)
		ownedDev, owned := h.deviceHub.FindOwnedClova(req.OwnerID, targetMAC)
		if !owned {
			writeJSON(w, http.StatusNotFound, map[string]any{
				"success":    false,
				"error":      "clova device not connected for this owner",
				"request_id": reqID,
			})
			return
		}
		if ownedDev.BluetoothActive {
			writeJSON(w, http.StatusConflict, map[string]any{
				"success":          false,
				"bluetooth_active": true,
				"error":            "Mode Bluetooth sedang aktif. Matikan Mode Bluetooth terlebih dahulu sebelum memutar radio agar Wi-Fi dan audio tidak bentrok.",
				"request_id":       reqID,
			})
			return
		}
		stationID := strings.ToLower(strings.TrimSpace(req.StationID))
		if stationID == "" {
			stationID = strings.ToLower(strings.TrimSpace(req.VideoID))
		}
		streamURL := strings.TrimSpace(req.StreamURL)
		if !strings.HasPrefix(stationID, "radio_") || (!strings.HasPrefix(streamURL, "https://") && !strings.HasPrefix(streamURL, "http://")) {
			writeJSON(w, http.StatusBadRequest, map[string]any{
				"success":    false,
				"error":      "station_id atau stream_url radio tidak valid",
				"request_id": reqID,
			})
			return
		}
		title := strings.TrimSpace(req.Title)
		if title == "" {
			title = stationID
		}
		// Stop any active YouTube Direct playlist auto-advance so it never hijacks live radio
		h.StopClovaPlaylist(req.OwnerID, ownedDev.MAC)

		audioPayload, _ := json.Marshal(map[string]any{
			"type":       "audio_command",
			"action":     "play",
			"mode":       "radio_direct",
			"is_radio":   true,
			"video_id":   stationID,
			"stream_url": streamURL,
			"title":      title,
		})
		transport := ""
		sent := false
		if _, ok := h.deviceHub.EnqueueCommandForOwner(req.OwnerID, ownedDev.MAC, "clova", audioPayload); ok {
			sent = true
			transport = "ws"
		}
		if h.mqttPub != nil {
			if err := h.mqttPub.PublishClovaCommand(req.OwnerID, ownedDev.MAC, audioPayload); err == nil {
				sent = true
				if transport == "" {
					transport = "mqtt"
				} else {
					transport = "ws+mqtt"
				}
			}
		}
		if !sent {
			writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "error": "gagal mengirim perintah radio ke Clova", "request_id": reqID})
			return
		}
		entry := h.deviceHub.AppendClovaLogWithSource(ownedDev.MAC, "control", "cmd", fmt.Sprintf("→ Radio Direct (%s) dikirim (%s)", title, transport), reqID)
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
				"mac":    ownedDev.MAC,
				"source": "control",
				"entry":  entry,
			})
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"success":    true,
			"verified":   false,
			"ack_status": "sent",
			"request_id": reqID,
			"mac":        ownedDev.MAC,
			"action":     action,
			"station_id": stationID,
			"title":      title,
			"transport":  transport,
		})
		return
	}
	// Clova-only Direct Playlist actions (strictly isolated from ESP32 audio_queue)
	if action == "playlist_play" || action == "playlist_next" || action == "playlist_prev" || action == "playlist_mode" {
		targetMAC := store.NormalizeMAC(req.MAC)
		ownedDev, owned := h.deviceHub.FindOwnedClova(req.OwnerID, targetMAC)
		if !owned {
			writeJSON(w, http.StatusNotFound, map[string]any{
				"success":    false,
				"error":      "clova device not connected for this owner",
				"request_id": reqID,
			})
			return
		}
		switch action {
		case "playlist_play":
			if len(req.Tracks) == 0 {
				writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "playlist kosong", "request_id": reqID})
				return
			}
			shuf := false
			if req.Shuffle != nil {
				shuf = *req.Shuffle
			}
			rep := 1
			if req.RepeatCount != nil {
				rep = clampClovaRepeat(*req.RepeatCount)
			}
			snap, transport, sent := h.StartClovaDirectPlaylist(req.OwnerID, ownedDev.MAC, req.Tracks, req.StartTrackID, req.StartIndex, shuf, rep, reqID)
			if !sent {
				writeJSON(w, http.StatusBadGateway, map[string]any{"success": false, "error": "gagal mengirim lagu playlist ke Clova", "request_id": reqID})
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{
				"success":        true,
				"verified":       true,
				"request_id":     reqID,
				"mac":            ownedDev.MAC,
				"action":         action,
				"transport":      transport,
				"playlist_state": snap,
			})
			return
		case "playlist_next", "playlist_prev":
			delta := 1
			if action == "playlist_prev" {
				delta = -1
			}
			snap, transport, ok, errMsg := h.StepClovaDirectPlaylist(req.OwnerID, ownedDev.MAC, delta, reqID)
			if !ok {
				writeJSON(w, http.StatusConflict, map[string]any{"success": false, "error": errMsg, "request_id": reqID})
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{
				"success":        true,
				"verified":       true,
				"request_id":     reqID,
				"mac":            ownedDev.MAC,
				"action":         action,
				"transport":      transport,
				"playlist_state": snap,
			})
			return
		case "playlist_mode":
			snap, ok := h.UpdateClovaDirectPlaylistMode(req.OwnerID, ownedDev.MAC, req.Shuffle, req.RepeatCount)
			if !ok {
				writeJSON(w, http.StatusNotFound, map[string]any{"success": false, "error": "belum ada sesi playlist Clova yang aktif", "request_id": reqID})
				return
			}
			writeJSON(w, http.StatusOK, map[string]any{
				"success":        true,
				"verified":       true,
				"request_id":     reqID,
				"mac":            ownedDev.MAC,
				"action":         action,
				"playlist_state": snap,
			})
			return
		}
	}
	cmdObj := map[string]any{
		"type":       "clova_cmd",
		"action":     action,
		"request_id": reqID,
	}

	switch action {
	case "reset_wifi":
		if !req.Confirmed {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required", "request_id": reqID})
			return
		}
	case "set_volume":
		if req.Volume == nil || *req.Volume < 0 || *req.Volume > 100 {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "volume must be between 0 and 100", "request_id": reqID})
			return
		}
		cmdObj["volume"] = *req.Volume
	case "set_eq":
		if len(req.EQ) != 5 {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "eq must contain exactly 5 bands", "request_id": reqID})
			return
		}
		for _, band := range req.EQ {
			if band < -15 || band > 15 {
				writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "each eq band must be between -15 and 15", "request_id": reqID})
				return
			}
		}
		cmdObj["eq"] = req.EQ
		if req.EQEnabled != nil {
			cmdObj["eq_enabled"] = *req.EQEnabled
		}
		if p := strings.TrimSpace(req.EQPreset); p != "" && len(p) <= 32 {
			cmdObj["eq_preset"] = p
		}
	case "set_led":
		color := strings.ToLower(strings.TrimSpace(req.LED))
		allowed := map[string]bool{
			"green": true, "blue": true, "purple": true, "magenta": true,
			"yellow": true, "red": true, "cyan": true, "white": true, "off": true,
		}
		if !allowed[color] {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "unsupported led color", "request_id": reqID})
			return
		}
		cmdObj["led"] = color
	case "set_mute":
		if req.Muted == nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "muted boolean is required", "request_id": reqID})
			return
		}
		cmdObj["muted"] = *req.Muted
	case "set_bluetooth":
		if req.Enabled == nil {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "enabled boolean is required", "request_id": reqID})
			return
		}
		cmdObj["enabled"] = *req.Enabled
	case "listen":
		// Triggers active listening ('o') on clova-xiaozhi-rs
	case "abort":
		// Aborts current TTS playback on clova-xiaozhi-rs
	case "play_test":
		// Plays short test prompt through softvol so user can verify volume immediately
	case "test_mic":
		// Captures short 1s mic sample in RAM and returns RMS dB + peak %
	case "audio_pause", "audio_resume", "audio_stop":
		// Controls YouTube audio playback on Clova ON+
	case "set_audio_mode":
		mode := strings.ToLower(strings.TrimSpace(req.Mode))
		if mode != "server" && mode != "clova" {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "audio mode must be 'server' or 'clova'", "request_id": reqID})
			return
		}
		cmdObj["mode"] = mode
	case "restart_xiaozhi":
		if !req.Confirmed {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required for restart_xiaozhi", "request_id": reqID})
			return
		}
	case "reboot":
		if !req.Confirmed {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required for reboot", "request_id": reqID})
			return
		}
	case "req_log":
		lines := req.Lines
		if lines <= 0 {
			lines = 50
		}
		if lines > 100 {
			lines = 100
		}
		cmdObj["lines"] = lines
	case "ota":
		if !req.Confirmed {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required for ota", "request_id": reqID})
			return
		}
		comp := strings.TrimSpace(req.Component)
		if comp != "clova-xiaozhi-rs" && comp != "clova-agent" {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "unsupported ota component", "request_id": reqID})
			return
		}
		otaURL := strings.TrimSpace(req.URL)
		if !strings.HasPrefix(otaURL, "https://") || len(otaURL) > 512 {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "ota url must use https://", "request_id": reqID})
			return
		}
		sha := strings.ToLower(strings.TrimSpace(req.SHA256))
		if !isValidHexSHA256(sha) {
			writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid 64-char sha256 checksum is required", "request_id": reqID})
			return
		}
		cmdObj["component"] = comp
		cmdObj["url"] = otaURL
		cmdObj["sha256"] = sha
	default:
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "unsupported action", "request_id": reqID})
		return
	}

	targetMAC := store.NormalizeMAC(req.MAC)
	ownedDev, owned := h.deviceHub.FindOwnedClova(req.OwnerID, targetMAC)
	if !owned {
		errMsg := "clova device not connected for this owner"
		if action == "ota" {
			errMsg = "Perangkat Clova Anda sedang offline. Pastikan Clova menyala dan terhubung sebelum memasang update firmware."
		}
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success":    false,
			"error":      errMsg,
			"request_id": reqID,
		})
		return
	}
	if action == "set_audio_mode" {
		mState := strings.ToLower(strings.TrimSpace(ownedDev.MusicState))
		plSnap := h.GetClovaPlaylistState(req.OwnerID, ownedDev.MAC)
		requestedMode := strings.ToLower(strings.TrimSpace(req.Mode))
		if (mState == "playing" || mState == "paused" || plSnap.Active) && requestedMode != strings.ToLower(strings.TrimSpace(ownedDev.AudioMode)) {
			writeJSON(w, http.StatusConflict, map[string]any{
				"success":    false,
				"error":      "Harap stop lagu terlebih dahulu sebelum mengubah mode pemutaran.",
				"request_id": reqID,
			})
			return
		}
	}
	if action == "audio_stop" {
		h.StopClovaPlaylist(req.OwnerID, ownedDev.MAC)
	}

	waitAck := true
	if req.WaitAck != nil {
		waitAck = *req.WaitAck
	}
	var ackCh <-chan hub.ClovaAck
	if waitAck && reqID != "" {
		ackCh = h.deviceHub.RegisterClovaAck(reqID)
		defer h.deviceHub.CancelClovaAck(reqID)
	}

	startedAt := time.Now()
	payload, _ := json.Marshal(cmdObj)
	transport := ""
	sent := false

	if _, ok := h.deviceHub.EnqueueCommandForOwner(req.OwnerID, ownedDev.MAC, "clova", payload); ok {
		sent = true
		transport = "ws"
	}
	if h.mqttPub != nil {
		if err := h.mqttPub.PublishClovaCommand(req.OwnerID, ownedDev.MAC, payload); err == nil {
			sent = true
			if transport == "" {
				transport = "mqtt"
			} else {
				transport = "ws+mqtt"
			}
		}
	}

	if !sent {
		writeJSON(w, http.StatusBadGateway, map[string]any{
			"success":    false,
			"verified":   false,
			"error":      "failed to dispatch command to clova device",
			"request_id": reqID,
		})
		return
	}

	log.Printf("[%s] [CLOVA] Dispatched action=%s owner=%d mac=%s transport=%s", reqID, action, req.OwnerID, ownedDev.MAC, transport)
	entry := h.deviceHub.AppendClovaLogWithSource(ownedDev.MAC, "control", "cmd", fmt.Sprintf("→ %s dikirim (%s)", action, transport), reqID)
	if h.userEventHub != nil {
		h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
			"mac":    ownedDev.MAC,
			"source": "control",
			"entry":  entry,
		})
	}

	if !waitAck || ackCh == nil {
		writeJSON(w, http.StatusOK, map[string]any{
			"success":    true,
			"verified":   false,
			"ack_status": "sent",
			"request_id": reqID,
			"mac":        ownedDev.MAC,
			"action":     action,
			"transport":  transport,
		})
		return
	}

	ackTimeout := clovaAckTimeout(action)
	select {
	case ack := <-ackCh:
		rttMs := time.Since(startedAt).Milliseconds()
		status := strings.ToLower(strings.TrimSpace(ack.Status))
		if status == "ok" || status == "downloading" {
			writeJSON(w, http.StatusOK, map[string]any{
				"success":    true,
				"verified":   true,
				"ack_status": status,
				"ack_detail": ack.Detail,
				"rtt_ms":     rttMs,
				"request_id": reqID,
				"mac":        ownedDev.MAC,
				"action":     action,
				"transport":  transport,
			})
			return
		}
		writeJSON(w, http.StatusBadGateway, map[string]any{
			"success":    false,
			"verified":   false,
			"ack_status": status,
			"ack_detail": ack.Detail,
			"rtt_ms":     rttMs,
			"error":      fmt.Sprintf("Clova menolak/gagal menjalankan %s: %s", action, ack.Detail),
			"request_id": reqID,
			"mac":        ownedDev.MAC,
			"action":     action,
			"transport":  transport,
		})
		return
	case <-time.After(ackTimeout):
		timeoutMsg := fmt.Sprintf("TIMEOUT: Clova tidak merespons konfirmasi %s dalam %d detik", action, int(ackTimeout/time.Second))
		log.Printf("[%s] [CLOVA] %s (owner=%d mac=%s)", reqID, timeoutMsg, req.OwnerID, ownedDev.MAC)
		errEntry := h.deviceHub.AppendClovaLogWithSource(ownedDev.MAC, "control", "timeout", timeoutMsg, reqID)
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
				"mac":    ownedDev.MAC,
				"source": "control",
				"entry":  errEntry,
			})
		}
		writeJSON(w, http.StatusGatewayTimeout, map[string]any{
			"success":    false,
			"verified":   false,
			"ack_status": "timeout",
			"error":      timeoutMsg,
			"request_id": reqID,
			"mac":        ownedDev.MAC,
			"action":     action,
			"transport":  transport,
		})
		return
	}
}

func clovaAckTimeout(action string) time.Duration {
	if strings.EqualFold(strings.TrimSpace(action), "set_bluetooth") {
		return 22 * time.Second
	}
	return 6 * time.Second
}

// HandleClovaUnclaimed handles GET /api/internal/clova/unclaimed
func (h *ClovaHandler) HandleClovaUnclaimed(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	devices := h.deviceHub.ListUnclaimed("clova")
	writeJSON(w, http.StatusOK, map[string]any{
		"success":    true,
		"request_id": reqID,
		"count":      len(devices),
		"devices":    devices,
	})
}

// HandleClovaClaim handles POST /api/internal/clova/claim
// Body: {"owner_id": 123, "mac": "", "confirmed": true}
func (h *ClovaHandler) HandleClovaClaim(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	var req struct {
		OwnerID   int64  `json:"owner_id"`
		MAC       string `json:"mac"`
		Confirmed bool   `json:"confirmed"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json", "request_id": reqID})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}
	if !req.Confirmed {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required", "request_id": reqID})
		return
	}

	targetMAC := store.NormalizeMAC(req.MAC)
	dev, status, count := h.deviceHub.ClaimUnclaimedForOwner(req.OwnerID, targetMAC, "clova")
	switch status {
	case "claimed", "already_yours":
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(req.OwnerID, "clova_update", map[string]any{
				"mac":    dev.MAC,
				"online": true,
				"device": dev,
			})
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"success":    true,
			"request_id": reqID,
			"status":     status,
			"mac":        dev.MAC,
			"lan_ip":     dev.LANIP,
			"ssid":       dev.SSID,
		})
	case "ambiguous":
		writeJSON(w, http.StatusConflict, map[string]any{
			"success":    false,
			"request_id": reqID,
			"status":     status,
			"count":      count,
			"error":      "multiple unclaimed clova devices online",
		})
	case "already_owned":
		writeJSON(w, http.StatusConflict, map[string]any{
			"success":    false,
			"request_id": reqID,
			"status":     status,
			"error":      "device already owned by another account",
		})
	default:
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success":    false,
			"request_id": reqID,
			"status":     "none",
			"error":      "no unclaimed clova device connected",
		})
	}
}

// HandleClovaDisconnect handles POST /api/internal/clova/disconnect
// Immediately terminates active Clova WSS sessions when a token is revoked or permanently deleted.
func (h *ClovaHandler) HandleClovaDisconnect(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	var req struct {
		OwnerID   int64  `json:"owner_id"`
		MAC       string `json:"mac"`
		TokenHash string `json:"token_hash"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json", "request_id": reqID})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}
	targetMAC := store.NormalizeMAC(req.MAC)
	n := h.deviceHub.DisconnectClova(req.OwnerID, targetMAC, strings.TrimSpace(req.TokenHash))
	log.Printf("[%s] [CLOVA] Force-disconnected %d active session(s) for owner=%d mac=%s", reqID, n, req.OwnerID, targetMAC)
	writeJSON(w, http.StatusOK, map[string]any{
		"success":      true,
		"request_id":   reqID,
		"disconnected": n,
	})
}

func buildClovaAlarmSyncPayload(alarms []store.ClovaAlarmSlot, reqID string) []byte {
	if alarms == nil {
		alarms = []store.ClovaAlarmSlot{}
	}
	payload := map[string]any{
		"type":           "alarm_sync",
		"action":         "alarm_sync",
		"request_id":     reqID,
		"server_unix_ms": time.Now().UnixMilli(),
		"tz_offset_sec":  25200,
		"alarms":         alarms,
	}
	b, _ := json.Marshal(payload)
	return b
}

// HandleClovaAlarmSync handles POST /api/internal/clova/alarms/sync
// Pushes compact JSON alarm schedules + server_unix_ms clock reference to online Clova device(s).
func (h *ClovaHandler) HandleClovaAlarmSync(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized", "request_id": reqID})
		return
	}
	var req struct {
		OwnerID int64                  `json:"owner_id"`
		MAC     string                 `json:"mac"`
		Alarms  []store.ClovaAlarmSlot `json:"alarms"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json", "request_id": reqID})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}

	targetMAC := store.NormalizeMAC(req.MAC)
	alarms := req.Alarms
	if len(alarms) == 0 && h.alarmStore != nil {
		if loaded, err := h.alarmStore.GetOwnerAlarms(r.Context(), req.OwnerID, targetMAC); err == nil {
			alarms = loaded
		}
	}
	syncBytes := buildClovaAlarmSyncPayload(alarms, reqID)

	devs := h.deviceHub.ListByOwner(req.OwnerID, "clova")
	syncedCount := 0
	for _, d := range devs {
		if targetMAC != "" && !strings.EqualFold(d.MAC, targetMAC) {
			continue
		}
		if _, ok := h.deviceHub.EnqueueCommandForOwner(req.OwnerID, d.MAC, "clova", syncBytes); ok {
			syncedCount++
			if h.mqttPub != nil {
				_ = h.mqttPub.PublishClovaCommand(req.OwnerID, d.MAC, syncBytes)
			}
			entry := h.deviceHub.AppendClovaLogWithSource(d.MAC, "control", "cmd", fmt.Sprintf("→ Sinkron jadwal alarm (%d slot)", len(alarms)), reqID)
			if h.userEventHub != nil {
				h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
					"mac":    d.MAC,
					"source": "control",
					"entry":  entry,
				})
			}
		}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"success":        true,
		"request_id":     reqID,
		"synced_devices": syncedCount,
		"server_unix_ms": time.Now().UnixMilli(),
	})
}
