package handler

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
)

func TestClovaHandlerAuthAndTenantIsolation(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	dh.UpdateClovaStatus("C0:84:7D:00:C8:20", "192.168.1.9", "GEORGIA", "http://192.168.1.9/", "clova.local", "1.2.3")
	h := NewClovaHandler(cfg, dh)

	// 1. Missing key -> 401
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=42", nil)
	h.HandleClovaStatus(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 without key, got %d", rec.Code)
	}

	// 2. Wrong owner -> empty list (strict tenant isolation)
	rec2 := httptest.NewRecorder()
	req2 := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=99", nil)
	req2.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaStatus(rec2, req2)
	if rec2.Code != http.StatusOK || !strings.Contains(rec2.Body.String(), `"count":0`) {
		t.Fatalf("expected count:0 for other owner, got %d %s", rec2.Code, rec2.Body.String())
	}

	// 3. Correct owner -> sees Clova IP & dashboard URL
	rec3 := httptest.NewRecorder()
	req3 := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=42", nil)
	req3.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaStatus(rec3, req3)
	if rec3.Code != http.StatusOK || !strings.Contains(rec3.Body.String(), "192.168.1.9") {
		t.Fatalf("expected Clova status for owner 42, got %d %s", rec3.Code, rec3.Body.String())
	}

	// 4. Unconfirmed reset -> 400
	rec4 := httptest.NewRecorder()
	req4 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"reset_wifi","confirmed":false}`))
	req4.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec4, req4)
	if rec4.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for unconfirmed reset, got %d", rec4.Code)
	}

	// 5. Cross-owner reset -> 404
	rec5 := httptest.NewRecorder()
	req5 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":99,"action":"reset_wifi","confirmed":true}`))
	req5.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec5, req5)
	if rec5.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for cross-owner reset, got %d", rec5.Code)
	}

	// 6. Valid confirmed reset -> 200 & queued on device channel
	rec6 := httptest.NewRecorder()
	req6 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"reset_wifi","confirmed":true}`))
	req6.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec6, req6)
	if rec6.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid reset, got %d %s", rec6.Code, rec6.Body.String())
	}
	dev, _ := dh.Get("C0:84:7D:00:C8:20")
	select {
	case msg := <-dev.CommandChannel():
		if !strings.Contains(string(msg), `"action":"reset_wifi"`) {
			t.Fatalf("unexpected command payload: %s", msg)
		}
	default:
		t.Fatal("expected reset_wifi command queued on device channel")
	}
}

func TestClovaClaimUnclaimedSafety(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	h := NewClovaHandler(cfg, dh)

	// 1. Register two unclaimed Clova devices -> ambiguous (409)
	dh.Register(&hub.ConnectedDevice{MAC: "C0:84:7D:00:C8:20", Chip: "clova", OwnerID: 0})
	dh.Register(&hub.ConnectedDevice{MAC: "C0:84:7D:00:C8:21", Chip: "clova", OwnerID: 0})

	recAmb := httptest.NewRecorder()
	reqAmb := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":true}`))
	reqAmb.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recAmb, reqAmb)
	if recAmb.Code != http.StatusConflict || !strings.Contains(recAmb.Body.String(), "ambiguous") {
		t.Fatalf("expected 409 ambiguous with 2 unclaimed devices, got %d %s", recAmb.Code, recAmb.Body.String())
	}

	// Remove second device -> only 1 unclaimed left
	dh.Unregister("C0:84:7D:00:C8:21")

	// 2. Unconfirmed claim -> 400
	recNoConf := httptest.NewRecorder()
	reqNoConf := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":false}`))
	reqNoConf.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recNoConf, reqNoConf)
	if recNoConf.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for unconfirmed claim, got %d", recNoConf.Code)
	}

	// 3. Valid claim by owner 42 -> 200
	recOK := httptest.NewRecorder()
	reqOK := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":true}`))
	reqOK.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recOK, reqOK)
	if recOK.Code != http.StatusOK || !strings.Contains(recOK.Body.String(), "C0:84:7D:00:C8:20") {
		t.Fatalf("expected 200 claimed for owner 42, got %d %s", recOK.Code, recOK.Body.String())
	}

	// 4. Other owner cannot steal already-owned device -> 409
	recSteal := httptest.NewRecorder()
	reqSteal := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":99,"mac":"C0:84:7D:00:C8:20","confirmed":true}`))
	reqSteal.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recSteal, reqSteal)
	if recSteal.Code != http.StatusConflict || !strings.Contains(recSteal.Body.String(), "already_owned") {
		t.Fatalf("expected 409 already_owned for owner 99, got %d %s", recSteal.Code, recSteal.Body.String())
	}
}

func TestClovaWhitelistRequestIDAndLogsIsolation(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	h := NewClovaHandler(cfg, dh)

	// 1. Valid set_volume with X-Request-ID + bidirectional ACK verification
	recVol := httptest.NewRecorder()
	reqVol := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"set_volume","volume":75}`))
	reqVol.Header.Set("X-Internal-Key", "test-secret-key")
	reqVol.Header.Set("X-Request-ID", "req-clova-test-01")
	go func() {
		time.Sleep(25 * time.Millisecond)
		dh.ResolveClovaAck("req-clova-test-01", "C0:84:7D:00:C8:20", hub.ClovaAck{
			RequestID: "req-clova-test-01",
			Action:    "set_volume",
			Status:    "ok",
			Detail:    "volume=75%",
		})
	}()
	h.HandleClovaCommand(recVol, reqVol)
	if recVol.Code != http.StatusOK || !strings.Contains(recVol.Body.String(), `"request_id":"req-clova-test-01"`) || !strings.Contains(recVol.Body.String(), `"verified":true`) {
		t.Fatalf("expected 200 verified with request_id, got %d %s", recVol.Code, recVol.Body.String())
	}

	// 2. Out-of-range volume -> 400
	recBadVol := httptest.NewRecorder()
	reqBadVol := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"set_volume","volume":150}`))
	reqBadVol.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recBadVol, reqBadVol)
	if recBadVol.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for volume 150, got %d", recBadVol.Code)
	}

	// 3. Valid 5-band EQ (fire-and-forget when wait_ack=false)
	recEQ := httptest.NewRecorder()
	reqEQ := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"set_eq","eq":[2,1,0,-1,3],"wait_ack":false}`))
	reqEQ.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recEQ, reqEQ)
	if recEQ.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid eq, got %d %s", recEQ.Code, recEQ.Body.String())
	}

	// 4. Reject non-HTTPS OTA URL
	recBadOTA := httptest.NewRecorder()
	reqBadOTA := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"ota","confirmed":true,"component":"clova-xiaozhi-rs","url":"http://evil.local/bin","sha256":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}`))
	reqBadOTA.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recBadOTA, reqBadOTA)
	if recBadOTA.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for non-HTTPS OTA, got %d", recBadOTA.Code)
	}

	// 5. Reject unsupported action
	recBadAct := httptest.NewRecorder()
	reqBadAct := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"exec_shell"}`))
	reqBadAct.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recBadAct, reqBadAct)
	if recBadAct.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for exec_shell, got %d", recBadAct.Code)
	}

	// 6. Logs isolation: owner 42 sees logs, owner 99 gets 404
	recLogsOK := httptest.NewRecorder()
	reqLogsOK := httptest.NewRequest(http.MethodGet, "/api/internal/clova/logs?owner_id=42", nil)
	reqLogsOK.Header.Set("X-Internal-Key", "test-secret-key")
	reqLogsOK.Header.Set("X-Request-ID", "req-logs-42")
	h.HandleClovaLogs(recLogsOK, reqLogsOK)
	if recLogsOK.Code != http.StatusOK || !strings.Contains(recLogsOK.Body.String(), "req-clova-test-01") {
		t.Fatalf("expected logs containing req-clova-test-01, got %d %s", recLogsOK.Code, recLogsOK.Body.String())
	}

	recLogsDenied := httptest.NewRecorder()
	reqLogsDenied := httptest.NewRequest(http.MethodGet, "/api/internal/clova/logs?owner_id=99", nil)
	reqLogsDenied.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaLogs(recLogsDenied, reqLogsDenied)
	if recLogsDenied.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for owner 99 logs, got %d", recLogsDenied.Code)
	}
}

func TestClovaAlarmPlayCommand(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	h := NewClovaHandler(cfg, dh)

	// 1. Invalid alarm preset -> 400
	recBad := httptest.NewRecorder()
	reqBad := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"alarm_play","preset":"unknown_ringtone","wait_ack":false}`))
	reqBad.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recBad, reqBad)
	if recBad.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid alarm preset, got %d %s", recBad.Code, recBad.Body.String())
	}

	// 2. Valid alarm preset -> 200 & dispatches server MP3 audio_command
	recOK := httptest.NewRecorder()
	reqOK := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"alarm_play","preset":"classic_bell","wait_ack":false}`))
	reqOK.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recOK, reqOK)
	if recOK.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid alarm preset, got %d %s", recOK.Code, recOK.Body.String())
	}
	dev, _ := dh.Get("C0:84:7D:00:C8:20")
	select {
	case msg := <-dev.CommandChannel():
		payload := string(msg)
		for _, want := range []string{
			`"type":"audio_command"`,
			`"action":"play"`,
			`"mode":"server"`,
			`"video_id":"alarm_classic_bell"`,
			`/api/clova/alarm/classic_bell.mp3?fmt=mp3`,
		} {
			if !strings.Contains(payload, want) {
				t.Fatalf("expected alarm payload to contain %s, got %s", want, payload)
			}
		}
	default:
		t.Fatal("expected alarm audio_command queued on device channel")
	}
}

func TestClovaAlarmSyncHandler(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	h := NewClovaHandler(cfg, dh)

	rec := httptest.NewRecorder()
	req := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/alarms/sync",
		bytes.NewBufferString(`{"owner_id":42,"alarms":[{"slot_no":1,"enabled":true,"label":"Pagi","days":["mon"],"time_hhmm":"07:05","preset_id":"morning_chime","duration_sec":180,"tz_offset_sec":25200}]}`),
	)
	req.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaAlarmSync(rec, req)
	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"synced_devices":1`) {
		t.Fatalf("expected 200 synced_devices:1, got %d %s", rec.Code, rec.Body.String())
	}
	dev, _ := dh.Get("C0:84:7D:00:C8:20")
	select {
	case msg := <-dev.CommandChannel():
		payload := string(msg)
		for _, want := range []string{`"type":"alarm_sync"`, `"server_unix_ms":`, `"tz_offset_sec":25200`, `"time_hhmm":"07:05"`} {
			if !strings.Contains(payload, want) {
				t.Fatalf("expected %s in alarm_sync payload, got %s", want, payload)
			}
		}
	default:
		t.Fatal("expected alarm_sync frame queued on device channel")
	}
}

func TestClovaSetBluetoothAckTimeout(t *testing.T) {
	if got := clovaAckTimeout("set_bluetooth"); got != 22*time.Second {
		t.Fatalf("clovaAckTimeout(set_bluetooth) = %v, want 22s", got)
	}
	if got := clovaAckTimeout("SET_BLUETOOTH"); got != 22*time.Second {
		t.Fatalf("clovaAckTimeout(SET_BLUETOOTH) = %v, want 22s", got)
	}
	if got := clovaAckTimeout("set_volume"); got != 6*time.Second {
		t.Fatalf("clovaAckTimeout(set_volume) = %v, want 6s", got)
	}

	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	h := NewClovaHandler(cfg, dh)

	// Simulate Clova acknowledging set_bluetooth asynchronously
	done := make(chan struct{})
	go func() {
		defer close(done)
		dev, ok := dh.Get("C0:84:7D:00:C8:20")
		if !ok {
			return
		}
		select {
		case <-dev.CommandChannel():
			time.Sleep(40 * time.Millisecond)
			dh.ResolveClovaAck("req-bt-ack-22s", "C0:84:7D:00:C8:20", hub.ClovaAck{
				RequestID: "req-bt-ack-22s",
				Action:    "set_bluetooth",
				Status:    "ok",
				Detail:    "bluetooth=on",
			})
		case <-time.After(1 * time.Second):
		}
	}()

	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"set_bluetooth","enabled":true,"wait_ack":true}`))
	req.Header.Set("X-Internal-Key", "test-secret-key")
	req.Header.Set("X-Request-ID", "req-bt-ack-22s")
	h.HandleClovaCommand(rec, req)
	<-done

	if rec.Code != http.StatusOK || !strings.Contains(rec.Body.String(), `"ack_detail":"bluetooth=on"`) {
		t.Fatalf("expected 200 bluetooth=on ACK, got %d %s", rec.Code, rec.Body.String())
	}
}
