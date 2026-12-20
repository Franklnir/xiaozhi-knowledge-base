package handler

import (
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

// ClovaTokenVerifier verifies a 1-line Clova WSS/MQTT token and returns the owning user_id and optional bound MAC.
type ClovaTokenVerifier interface {
	VerifyToken(ctx context.Context, plainToken string) (ownerID int64, boundMAC string, err error)
}

func (h *ClovaHandler) AttachTokenVerifier(v ClovaTokenVerifier) {
	h.tokenVerifier = v
}

// HandleClovaMQTTWS serves authenticated WSS connections at GET /mqtt?token=clv_live_...
// Enforces strict SHA-256 token verification & owner_id isolation before WebSocket upgrade.
func (h *ClovaHandler) HandleClovaMQTTWS(w http.ResponseWriter, r *http.Request) {
	reqID := reqIDFrom(r)
	token := strings.TrimSpace(r.URL.Query().Get("token"))
	if token == "" && strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
		token = strings.TrimSpace(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
	}
	if h.tokenVerifier == nil || token == "" {
		writeJSON(w, http.StatusUnauthorized, map[string]any{
			"success":    false,
			"error":      "missing or invalid clova token",
			"request_id": reqID,
		})
		return
	}

	ownerID, boundMAC, err := h.tokenVerifier.VerifyToken(r.Context(), token)
	if err != nil || ownerID <= 0 {
		writeJSON(w, http.StatusUnauthorized, map[string]any{
			"success":    false,
			"error":      "invalid or revoked clova token",
			"request_id": reqID,
		})
		return
	}

	rawMAC := strings.TrimSpace(r.Header.Get("X-Clova-MAC"))
	if rawMAC == "" {
		rawMAC = strings.TrimSpace(r.URL.Query().Get("mac"))
	}
	normMAC := store.NormalizeMAC(rawMAC)
	cleanMAC := store.CleanHexMAC(rawMAC)

	if boundMAC != "" {
		normBound := store.NormalizeMAC(boundMAC)
		if normMAC != "" && normBound != "" && normMAC != normBound {
			writeJSON(w, http.StatusForbidden, map[string]any{
				"success":    false,
				"error":      "token is bound to a different clova mac",
				"request_id": reqID,
			})
			return
		}
		if normMAC == "" && normBound != "" {
			normMAC = normBound
			cleanMAC = store.CleanHexMAC(normBound)
		}
	}
	if normMAC == "" {
		normMAC = fmt.Sprintf("CLOVA-%d", ownerID)
		cleanMAC = fmt.Sprintf("clova%d", ownerID)
	}

	conn, err := upgrader.Upgrade(w, r, nil)
	if err != nil {
		log.Printf("[%s] [CLOVA-WSS] Upgrade failed for owner=%d mac=%s: %v", reqID, ownerID, normMAC, err)
		return
	}
	defer conn.Close()

	now := time.Now()
	dev := &hub.ConnectedDevice{
		MAC:         normMAC,
		CleanMAC:    cleanMAC,
		IP:          r.RemoteAddr,
		Chip:        "clova",
		OwnerID:     ownerID,
		ConnectedAt: now,
		LastPing:    now,
		Transport:   "mqtt-wss",
		TokenHash:   store.HashClovaToken(token),
	}
	dev.SetCloseFunc(func() {
		_ = conn.Close()
	})
	h.deviceHub.Register(dev)
	log.Printf("[%s] [CLOVA-WSS] Connected owner=%d mac=%s remote=%s", reqID, ownerID, normMAC, r.RemoteAddr)

	if h.userEventHub != nil {
		h.userEventHub.Broadcast(ownerID, "clova_update", map[string]any{
			"mac":    normMAC,
			"online": true,
			"device": dev,
		})
	}

	defer func() {
		h.deviceHub.Unregister(normMAC)
		log.Printf("[%s] [CLOVA-WSS] Disconnected owner=%d mac=%s", reqID, ownerID, normMAC)
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(ownerID, "clova_update", map[string]any{
				"mac":    normMAC,
				"online": false,
				"status": "offline",
			})
		}
	}()

	var writeMu sync.Mutex
	done := make(chan struct{})
	defer close(done)

	_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
	conn.SetPongHandler(func(string) error {
		_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
		h.deviceHub.UpdatePing(normMAC)
		return nil
	})
	conn.SetPingHandler(func(appData string) error {
		_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
		h.deviceHub.UpdatePing(normMAC)
		writeMu.Lock()
		defer writeMu.Unlock()
		_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
		return conn.WriteMessage(websocket.PongMessage, []byte(appData))
	})

	// Writer goroutine: pushes whitelisted commands from DeviceHub down to Clova in real time
	go func() {
		pingTicker := time.NewTicker(30 * time.Second)
		defer pingTicker.Stop()
		cmdCh := dev.CommandChannel()
		for {
			select {
			case <-done:
				return
			case payload := <-cmdCh:
				writeMu.Lock()
				_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
				err := conn.WriteMessage(websocket.TextMessage, payload)
				writeMu.Unlock()
				if err != nil {
					_ = conn.Close()
					return
				}
			case <-pingTicker.C:
				writeMu.Lock()
				_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
				err := conn.WriteMessage(websocket.PingMessage, []byte("ping"))
				writeMu.Unlock()
				if err != nil {
					_ = conn.Close()
					return
				}
			}
		}
	}()

	// Reader loop: processes telemetry, logs, and command acks strictly under verified ownerID
	for {
		_, raw, err := conn.ReadMessage()
		if err != nil {
			return
		}
		_ = conn.SetReadDeadline(time.Now().Add(90 * time.Second))
		h.deviceHub.UpdatePing(normMAC)

		var env struct {
			Type      string              `json:"type"`
			Source    string              `json:"source"`
			RequestID string              `json:"request_id"`
			Level     string              `json:"level"`
			Message   string              `json:"message"`
			Action    string              `json:"action"`
			Status    string              `json:"status"`
			Detail    string              `json:"detail"`
			Telemetry *hub.ClovaTelemetry `json:"telemetry"`
		}
		if err := json.Unmarshal(raw, &env); err != nil {
			continue
		}

		switch strings.ToLower(strings.TrimSpace(env.Type)) {
		case "telemetry":
			var tel hub.ClovaTelemetry
			if env.Telemetry != nil {
				tel = *env.Telemetry
			} else {
				_ = json.Unmarshal(raw, &tel)
			}
			if tel.LANIP != "" {
				if ip := net.ParseIP(strings.TrimSpace(tel.LANIP)); ip == nil || ip.To4() == nil {
					tel.LANIP = ""
				}
			}
			tel.Transport = "mqtt-wss"
			prev, hadPrev := h.deviceHub.FindOwnedClova(ownerID, normMAC)
			updated := h.deviceHub.UpdateClovaTelemetry(ownerID, normMAC, cleanMAC, tel)
			if h.userEventHub != nil {
				h.userEventHub.Broadcast(ownerID, "clova_update", map[string]any{
					"mac":    updated.MAC,
					"online": true,
					"device": updated,
				})
			}
			// Emit concise [SYNC] event in two-way control log when visible state actually changes
			if hadPrev {
				var changes []string
				if updated.Volume != prev.Volume {
					changes = append(changes, fmt.Sprintf("volume=%d%%", updated.Volume))
				}
				if updated.LEDState != "" && updated.LEDState != prev.LEDState {
					changes = append(changes, fmt.Sprintf("led=%s", updated.LEDState))
				}
				if updated.State != "" && updated.State != prev.State {
					changes = append(changes, fmt.Sprintf("state=%s", updated.State))
				}
				if updated.Muted != prev.Muted {
					if updated.Muted {
						changes = append(changes, "muted=true")
					} else {
						changes = append(changes, "muted=false")
					}
				}
				if updated.BluetoothActive != prev.BluetoothActive {
					if updated.BluetoothActive {
						changes = append(changes, "bluetooth=on")
					} else {
						changes = append(changes, "bluetooth=off")
					}
				}
				if len(changes) > 0 {
					syncEntry := h.deviceHub.AppendClovaLogWithSource(
						normMAC,
						"control",
						"sync",
						"← SYNC "+strings.Join(changes, ", "),
						env.RequestID,
					)
					if h.userEventHub != nil {
						h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
							"mac":    normMAC,
							"source": "control",
							"entry":  syncEntry,
						})
					}
				}
			}

		case "log":
			lvl := strings.TrimSpace(env.Level)
			if lvl == "" {
				lvl = "info"
			}
			msg := strings.TrimSpace(env.Message)
			if len(msg) > 512 {
				msg = msg[:512]
			}
			src := "device"
			if strings.EqualFold(strings.TrimSpace(env.Source), "control") {
				src = "control"
			}
			entry := h.deviceHub.AppendClovaLogWithSource(normMAC, src, lvl, msg, env.RequestID)
			if h.userEventHub != nil {
				h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
					"mac":    normMAC,
					"source": src,
					"entry":  entry,
				})
			}

		case "ack":
			h.deviceHub.ResolveClovaAck(env.RequestID, normMAC, hub.ClovaAck{
				RequestID: env.RequestID,
				Action:    env.Action,
				Status:    env.Status,
				Detail:    env.Detail,
				MAC:       normMAC,
			})
			lvl := "ack"
			if strings.EqualFold(env.Status, "error") || strings.EqualFold(env.Status, "fail") {
				lvl = "error"
			}
			entry := h.deviceHub.AppendClovaLogWithSource(
				normMAC,
				"control",
				lvl,
				fmt.Sprintf("← ACK %s: %s %s", env.Action, env.Status, env.Detail),
				env.RequestID,
			)
			if h.userEventHub != nil {
				h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
					"mac":    normMAC,
					"source": "control",
					"entry":  entry,
				})
				h.userEventHub.Broadcast(ownerID, "clova_ack", map[string]any{
					"mac":        normMAC,
					"request_id": env.RequestID,
					"action":     env.Action,
					"status":     env.Status,
					"detail":     env.Detail,
				})
			}
		}
	}
}
