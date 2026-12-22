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
		AudioMode:   "clova",
		Transport:   "mqtt-wss",
		TokenHash:   store.HashClovaToken(token),
	}
	dev.SetCloseFunc(func() {
		_ = conn.Close()
	})
	h.deviceHub.Register(dev)
	log.Printf("[%s] [CLOVA-WSS] Connected owner=%d mac=%s remote=%s", reqID, ownerID, normMAC, r.RemoteAddr)

	// Immediately push current alarm schedule + server_unix_ms clock reference on WSS connect (zero polling).
	if h.alarmStore != nil && ownerID > 0 {
		go func(oid int64, targetMAC string) {
			sCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			alarms, err := h.alarmStore.GetOwnerAlarms(sCtx, oid, targetMAC)
			if err != nil {
				log.Printf("[%s] [CLOVA-ALARM] Failed initial alarm load owner=%d: %v", reqID, oid, err)
				return
			}
			syncBytes := buildClovaAlarmSyncPayload(alarms, reqID)
			_, _ = h.deviceHub.EnqueueCommandForOwner(oid, targetMAC, "clova", syncBytes)
		}(ownerID, normMAC)
	}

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

	// Writer goroutine: pushes whitelisted commands & YouTube audio_queue commands down to Clova in real time
	go func() {
		pingTicker := time.NewTicker(30 * time.Second)
		audioTicker := time.NewTicker(1 * time.Second)
		defer pingTicker.Stop()
		defer audioTicker.Stop()

		baseURL := ""
		if h.cfg != nil {
			baseURL = strings.TrimRight(strings.TrimSpace(h.cfg.ServerBaseURL), "/")
		}
		if baseURL == "" {
			baseURL = "https://xiaozhiscig.biz.id"
		}

		var lastDispatchedCmdID int64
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
			case <-audioTicker.C:
				if h.audioStore == nil || ownerID <= 0 {
					continue
				}
				commands, err := h.audioStore.GetPendingCommands(r.Context(), ownerID)
				if err != nil || len(commands) == 0 {
					continue
				}
				cmd := commands[0]
				if cmd.ID > 0 && cmd.ID == lastDispatchedCmdID {
					continue
				}
				if ackErr := h.audioStore.AckCommand(r.Context(), ownerID, cmd.ID); ackErr != nil {
					log.Printf("[%s] [CLOVA-AUDIO] AckCommand failed for id=%d owner=%d: %v", reqID, cmd.ID, ownerID, ackErr)
				}
				lastDispatchedCmdID = cmd.ID
				audioMode := "clova"
				if curDev, ok := h.deviceHub.FindOwnedClova(ownerID, normMAC); ok && curDev.AudioMode == "server" {
					audioMode = "server"
				}
				streamURL := fmt.Sprintf("%s/api/audio/stream/%s?mac=%s&chip=clova&owner_id=%d&fmt=mp3", baseURL, cmd.VideoID, normMAC, ownerID)

				audioPayload, _ := json.Marshal(map[string]any{
					"type":       "audio_command",
					"action":     "play",
					"mode":       audioMode,
					"command_id": cmd.ID,
					"video_id":   cmd.VideoID,
					"title":      cmd.Title,
					"stream_url": streamURL,
					"duration":   cmd.Duration,
				})
				writeMu.Lock()
				_ = conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
				wErr := conn.WriteMessage(websocket.TextMessage, audioPayload)
				writeMu.Unlock()
				if wErr != nil {
					_ = conn.Close()
					return
				}
				modeLabel := "via Server"
				if audioMode == "clova" {
					modeLabel = "via Clova"
				}
				log.Printf("[%s] [CLOVA-AUDIO] Dispatched YouTube track (%s) to %s (owner=%d): %s (%s)", reqID, modeLabel, normMAC, ownerID, cmd.Title, cmd.VideoID)
				entry := h.deviceHub.AppendClovaLogWithSource(normMAC, "control", "cmd", fmt.Sprintf("→ Putar YouTube (%s): %s", modeLabel, cmd.Title), reqID)
				if h.userEventHub != nil {
					h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
						"mac":    normMAC,
						"source": "control",
						"entry":  entry,
					})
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
			VideoID   string              `json:"video_id"`
			Title     string              `json:"title"`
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
					// Suppress repetitive red/off LED blink spam during active listening while keeping UI live
					isListeningBlink := updated.State == "listening" && prev.State == "listening" &&
						(updated.LEDState == "red" || updated.LEDState == "off") &&
						(prev.LEDState == "red" || prev.LEDState == "off")
					if !isListeningBlink {
						changes = append(changes, fmt.Sprintf("led=%s", updated.LEDState))
					}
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
				if updated.AudioMode != "" && updated.AudioMode != prev.AudioMode {
					changes = append(changes, fmt.Sprintf("audio_mode=%s", updated.AudioMode))
				}
				if updated.ActiveApp != "" && updated.ActiveApp != prev.ActiveApp {
					changes = append(changes, fmt.Sprintf("active_app=%s", updated.ActiveApp))
				}
				if updated.RecState != "" && updated.RecState != prev.RecState {
					changes = append(changes, fmt.Sprintf("rec_state=%s", updated.RecState))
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

		case "audio_status":
			st := strings.ToLower(strings.TrimSpace(env.Status))
			if h.audioStore != nil && env.VideoID != "" && st != "" {
				_ = h.audioStore.UpdatePlaybackStatus(r.Context(), ownerID, env.VideoID, st)
			}
			lvl := "sync"
			if st == "error" {
				lvl = "error"
			} else if st == "playing" || st == "finished" {
				lvl = "ack"
			}
			msg := fmt.Sprintf("← AUDIO %s: %s", st, strings.TrimSpace(env.Detail))
			if env.Title != "" && !strings.Contains(msg, env.Title) {
				msg = fmt.Sprintf("← AUDIO %s: %s (%s)", st, env.Title, strings.TrimSpace(env.Detail))
			}
			entry := h.deviceHub.AppendClovaLogWithSource(normMAC, "control", lvl, msg, env.RequestID)
			if h.userEventHub != nil {
				h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
					"mac":    normMAC,
					"source": "control",
					"entry":  entry,
				})
			}
			if st == "finished" {
				h.OnClovaTrackFinished(ownerID, normMAC, env.VideoID, env.RequestID)
			} else if st == "stopped" {
				h.StopClovaPlaylist(ownerID, normMAC)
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
