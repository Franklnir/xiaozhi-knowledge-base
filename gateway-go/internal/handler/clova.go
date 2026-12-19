package handler

import (
	"crypto/subtle"
	"encoding/json"
	"fmt"
	"log"
	"net/http"
	"strconv"
	"strings"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

// ClovaMQTTPublisher abstracts MQTT publishing for testability.
type ClovaMQTTPublisher interface {
	PublishClovaCommand(ownerID int64, mac string, payload []byte) error
}

// ClovaHandler exposes tenant-scoped internal endpoints for Clova ON+ telemetry and commands.
type ClovaHandler struct {
	cfg           *config.Config
	deviceHub     *hub.DeviceHub
	userEventHub  *hub.UserEventHub
	mqttPub       ClovaMQTTPublisher
	tokenVerifier ClovaTokenVerifier
}

func NewClovaHandler(cfg *config.Config, deviceHub *hub.DeviceHub) *ClovaHandler {
	return &ClovaHandler{cfg: cfg, deviceHub: deviceHub}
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
	writeJSON(w, http.StatusOK, map[string]any{
		"success":    true,
		"request_id": reqID,
		"count":      len(devices),
		"devices":    devices,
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
	if !ok {
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success":    false,
			"error":      "clova device not connected for this owner",
			"request_id": reqID,
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"success":    true,
		"request_id": reqID,
		"mac":        resolvedMAC,
		"logs":       logs,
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
		OwnerID   int64  `json:"owner_id"`
		MAC       string `json:"mac"`
		Action    string `json:"action"`
		Confirmed bool   `json:"confirmed"`
		Volume    *int   `json:"volume,omitempty"`
		EQ        []int  `json:"eq,omitempty"`
		Lines     int    `json:"lines,omitempty"`
		Component string `json:"component,omitempty"`
		URL       string `json:"url,omitempty"`
		SHA256    string `json:"sha256,omitempty"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8192)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json", "request_id": reqID})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required", "request_id": reqID})
		return
	}

	action := strings.ToLower(strings.TrimSpace(req.Action))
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
			if band < -12 || band > 12 {
				writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "each eq band must be between -12 and 12", "request_id": reqID})
				return
			}
		}
		cmdObj["eq"] = req.EQ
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
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success":    false,
			"error":      "clova device not connected for this owner",
			"request_id": reqID,
		})
		return
	}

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
			"error":      "failed to dispatch command to clova device",
			"request_id": reqID,
		})
		return
	}

	log.Printf("[%s] [CLOVA] Dispatched action=%s owner=%d mac=%s transport=%s", reqID, action, req.OwnerID, ownedDev.MAC, transport)
	entry := h.deviceHub.AppendClovaLog(ownedDev.MAC, "cmd", fmt.Sprintf("Perintah %s dikirim (%s)", action, transport), reqID)
	if h.userEventHub != nil {
		h.userEventHub.Broadcast(req.OwnerID, "clova_log", map[string]any{
			"mac":   ownedDev.MAC,
			"entry": entry,
		})
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"success":    true,
		"request_id": reqID,
		"mac":        ownedDev.MAC,
		"action":     action,
		"transport":  transport,
	})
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
