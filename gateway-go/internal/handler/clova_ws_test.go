package handler

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

type fakeClovaAlarmSyncer struct {
	alarms []store.ClovaAlarmSlot
}

func (f *fakeClovaAlarmSyncer) GetOwnerAlarms(_ context.Context, _ int64, _ string) ([]store.ClovaAlarmSlot, error) {
	return f.alarms, nil
}

type fakeClovaTokenVerifier struct {
	tokens map[string]struct {
		ownerID int64
		mac     string
	}
}

func (f *fakeClovaTokenVerifier) VerifyToken(_ context.Context, plainToken string) (int64, string, error) {
	rec, ok := f.tokens[plainToken]
	if !ok {
		return 0, "", fmt.Errorf("invalid or revoked token")
	}
	return rec.ownerID, rec.mac, nil
}

func TestHandleClovaMQTTWS_AuthAndRealtimeRoundTrip(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "secret-key"}
	dh := hub.NewDeviceHub()
	ueh := hub.NewUserEventHub()
	h := NewClovaHandler(cfg, dh)
	h.AttachRealtime(ueh, nil)
	h.AttachTokenVerifier(&fakeClovaTokenVerifier{
		tokens: map[string]struct {
			ownerID int64
			mac     string
		}{
			"clv_live_valid_token_1234567890": {ownerID: 42, mac: "C0:84:7D:00:C8:20"},
		},
	})

	mux := http.NewServeMux()
	mux.HandleFunc("/mqtt", h.HandleClovaMQTTWS)
	mux.HandleFunc("/api/internal/clova/command", h.HandleClovaCommand)
	srv := httptest.NewServer(mux)
	defer srv.Close()

	// 1. Missing/invalid token must return 401
	resp, err := http.Get(srv.URL + "/mqtt?token=clv_live_bad_token_1234567890")
	if err != nil {
		t.Fatalf("http get: %v", err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 for invalid token, got %d", resp.StatusCode)
	}

	// 2. MAC mismatch on bound token must return 403
	req, _ := http.NewRequest(http.MethodGet, srv.URL+"/mqtt?token=clv_live_valid_token_1234567890", nil)
	req.Header.Set("X-Clova-MAC", "AA:BB:CC:DD:EE:FF")
	resp2, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("http do: %v", err)
	}
	resp2.Body.Close()
	if resp2.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for MAC mismatch, got %d", resp2.StatusCode)
	}

	// 3. Valid token + matching MAC upgrades and exchanges telemetry + command + ack
	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http") + "/mqtt?token=clv_live_valid_token_1234567890"
	hdr := http.Header{}
	hdr.Set("X-Clova-MAC", "C0:84:7D:00:C8:20")
	conn, _, err := websocket.DefaultDialer.Dial(wsURL, hdr)
	if err != nil {
		t.Fatalf("ws dial: %v", err)
	}
	defer conn.Close()

	// Push telemetry from Clova
	_ = conn.WriteJSON(map[string]any{
		"type":       "telemetry",
		"request_id": "req-tel-1",
		"telemetry": map[string]any{
			"lan_ip":      "192.168.1.50",
			"ssid":        "HomeWiFi",
			"ram_used_mb": 48,
			"ram_total_mb": 128,
			"volume":      70,
		},
	})

	// Wait briefly for telemetry to register
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		devs := dh.ListByOwner(42, "clova")
		if len(devs) == 1 && devs[0].SSID == "HomeWiFi" {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	devs := dh.ListByOwner(42, "clova")
	if len(devs) != 1 || devs[0].SSID != "HomeWiFi" || devs[0].RAMUsedMB != 48 {
		t.Fatalf("expected telemetry registered under owner 42, got %+v", devs)
	}
	if devs[0].AudioMode != "clova" {
		t.Fatalf("expected default AudioMode 'clova' when telemetry omits audio_mode, got %q", devs[0].AudioMode)
	}

	// Dispatch set_volume command asynchronously so Clova can send real bidirectional ACK back
	cmdBody, _ := json.Marshal(map[string]any{
		"owner_id": 42,
		"mac":      "C0:84:7D:00:C8:20",
		"action":   "set_volume",
		"volume":   80,
	})
	type cmdResult struct {
		code int
		err  error
	}
	resCh := make(chan cmdResult, 1)
	go func() {
		cmdReq, _ := http.NewRequest(http.MethodPost, srv.URL+"/api/internal/clova/command", bytes.NewReader(cmdBody))
		cmdReq.Header.Set("X-Internal-Key", "secret-key")
		cmdReq.Header.Set("X-Request-ID", "req-e2e-vol")
		cmdResp, err := http.DefaultClient.Do(cmdReq)
		if err != nil {
			resCh <- cmdResult{err: err}
			return
		}
		defer cmdResp.Body.Close()
		resCh <- cmdResult{code: cmdResp.StatusCode}
	}()

	// Clova receives the command over WSS
	_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	var gotCmd map[string]any
	if err := conn.ReadJSON(&gotCmd); err != nil {
		t.Fatalf("ws read cmd: %v", err)
	}
	if gotCmd["action"] != "set_volume" || gotCmd["request_id"] != "req-e2e-vol" {
		t.Fatalf("unexpected command frame: %+v", gotCmd)
	}

	// Clova sends ack back
	_ = conn.WriteJSON(map[string]any{
		"type":       "ack",
		"request_id": "req-e2e-vol",
		"action":     "set_volume",
		"status":     "ok",
		"detail":     "volume=80%",
	})

	res := <-resCh
	if res.err != nil {
		t.Fatalf("command http: %v", res.err)
	}
	if res.code != http.StatusOK {
		t.Fatalf("expected 200 verified on command dispatch, got %d", res.code)
	}
	time.Sleep(50 * time.Millisecond)
	logs, _, ok := dh.GetClovaLogsForOwner(42, "C0:84:7D:00:C8:20")
	if !ok || len(logs) == 0 {
		t.Fatalf("expected ack logged in DeviceHub, got ok=%v logs=%+v", ok, logs)
	}
}

func TestHandleClovaMQTTWS_AutoAlarmSyncOnConnect(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "secret-key"}
	dh := hub.NewDeviceHub()
	h := NewClovaHandler(cfg, dh)
	h.AttachTokenVerifier(&fakeClovaTokenVerifier{
		tokens: map[string]struct {
			ownerID int64
			mac     string
		}{
			"clv_live_valid_token_1234567890": {ownerID: 42, mac: "C0:84:7D:00:C8:20"},
		},
	})
	h.AttachAlarmStore(&fakeClovaAlarmSyncer{
		alarms: []store.ClovaAlarmSlot{
			{SlotNo: 1, Enabled: true, Label: "Bangun", Days: []string{"mon"}, TimeHHMM: "07:00", PresetID: "classic_bell", DurationSec: 60, TzOffsetSec: 25200},
		},
	})

	mux := http.NewServeMux()
	mux.HandleFunc("/mqtt", h.HandleClovaMQTTWS)
	srv := httptest.NewServer(mux)
	defer srv.Close()

	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http") + "/mqtt?token=clv_live_valid_token_1234567890"
	hdr := http.Header{}
	hdr.Set("X-Clova-MAC", "C0:84:7D:00:C8:20")
	conn, _, err := websocket.DefaultDialer.Dial(wsURL, hdr)
	if err != nil {
		t.Fatalf("ws dial: %v", err)
	}
	defer conn.Close()

	_ = conn.SetReadDeadline(time.Now().Add(2 * time.Second))
	var frame map[string]any
	if err := conn.ReadJSON(&frame); err != nil {
		t.Fatalf("ws read initial alarm_sync: %v", err)
	}
	if frame["type"] != "alarm_sync" {
		t.Fatalf("expected initial alarm_sync frame, got %+v", frame)
	}
}
