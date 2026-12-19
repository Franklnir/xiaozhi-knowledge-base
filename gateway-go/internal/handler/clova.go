package handler

import (
	"crypto/subtle"
	"encoding/json"
	"net/http"
	"strconv"
	"strings"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

// ClovaHandler exposes tenant-scoped internal endpoints for Clova ON+ telemetry and commands.
type ClovaHandler struct {
	cfg       *config.Config
	deviceHub *hub.DeviceHub
}

func NewClovaHandler(cfg *config.Config, deviceHub *hub.DeviceHub) *ClovaHandler {
	return &ClovaHandler{cfg: cfg, deviceHub: deviceHub}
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

// HandleClovaStatus handles GET /api/internal/clova/status?owner_id=<id>
func (h *ClovaHandler) HandleClovaStatus(w http.ResponseWriter, r *http.Request) {
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized"})
		return
	}
	ownerID, err := strconv.ParseInt(strings.TrimSpace(r.URL.Query().Get("owner_id")), 10, 64)
	if err != nil || ownerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required"})
		return
	}
	devices := h.deviceHub.ListByOwner(ownerID, "clova")
	writeJSON(w, http.StatusOK, map[string]any{
		"success": true,
		"count":   len(devices),
		"devices": devices,
	})
}

// HandleClovaCommand handles POST /api/internal/clova/command
// Body: {"owner_id": 123, "mac": "C0:84:7D:...", "action": "reset_wifi", "confirmed": true}
func (h *ClovaHandler) HandleClovaCommand(w http.ResponseWriter, r *http.Request) {
	if !h.authorizeInternal(r) {
		writeJSON(w, http.StatusUnauthorized, map[string]any{"success": false, "error": "unauthorized"})
		return
	}
	var req struct {
		OwnerID   int64  `json:"owner_id"`
		MAC       string `json:"mac"`
		Action    string `json:"action"`
		Confirmed bool   `json:"confirmed"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "invalid json"})
		return
	}
	if req.OwnerID <= 0 {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "valid owner_id is required"})
		return
	}
	if req.Action != "reset_wifi" {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "unsupported action"})
		return
	}
	if !req.Confirmed {
		writeJSON(w, http.StatusBadRequest, map[string]any{"success": false, "error": "explicit confirmation required"})
		return
	}

	targetMAC := store.NormalizeMAC(req.MAC)
	payload, _ := json.Marshal(map[string]any{
		"type":   "clova_cmd",
		"action": "reset_wifi",
	})
	mac, ok := h.deviceHub.EnqueueCommandForOwner(req.OwnerID, targetMAC, "clova", payload)
	if !ok {
		writeJSON(w, http.StatusNotFound, map[string]any{
			"success": false,
			"error":   "clova device not connected for this owner",
		})
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"success": true,
		"mac":     mac,
		"action":  req.Action,
	})
}
