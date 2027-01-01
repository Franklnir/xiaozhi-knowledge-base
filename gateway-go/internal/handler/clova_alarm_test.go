package handler

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
)

func TestClovaAlarmPlayPlaylistDirectModeGuardAndDispatch(t *testing.T) {
	cfg := &config.Config{
		InternalAPIKey: "test-secret-key",
		ServerBaseURL:  "https://xiaozhiscig.biz.id",
	}
	dh := hub.NewDeviceHub()
	dev := &hub.ConnectedDevice{
		MAC:       "C0:84:7D:00:C8:20",
		Chip:      "clova",
		OwnerID:   42,
		AudioMode: "server",
	}
	dh.Register(dev)
	h := NewClovaHandler(cfg, dh)

	// 1. AudioMode == "server" -> MUST reject playlist alarm with 409 requires_direct_mode=true
	recSrv := httptest.NewRecorder()
	reqSrv := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/command",
		bytes.NewBufferString(`{"owner_id":42,"mac":"C0:84:7D:00:C8:20","action":"alarm_play","sound_source":"playlist","preset":"morning_chime","video_id":"LlN8MPS7KQs","title":"Snowfall","duration_sec":30}`),
	)
	reqSrv.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recSrv, reqSrv)
	if recSrv.Code != http.StatusConflict || !strings.Contains(recSrv.Body.String(), `"requires_direct_mode":true`) {
		t.Fatalf("expected 409 requires_direct_mode when AudioMode=server, got %d %s", recSrv.Code, recSrv.Body.String())
	}

	// 2. Switch to AudioMode == "clova" -> TikTok tt_ ID still rejected (400)
	dev.AudioMode = "clova"
	recTT := httptest.NewRecorder()
	reqTT := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/command",
		bytes.NewBufferString(`{"owner_id":42,"mac":"C0:84:7D:00:C8:20","action":"alarm_play","sound_source":"playlist","video_id":"tt_123456","title":"TikTok Song"}`),
	)
	reqTT.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recTT, reqTT)
	if recTT.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for TikTok track in playlist alarm, got %d %s", recTT.Code, recTT.Body.String())
	}

	// 3. Valid Direct YouTube playlist alarm -> 200 and dispatches strict mode:"clova" + is_alarm:true
	recOK := httptest.NewRecorder()
	reqOK := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/command",
		bytes.NewBufferString(`{"owner_id":42,"mac":"C0:84:7D:00:C8:20","action":"alarm_play","sound_source":"playlist","preset":"morning_chime","video_id":"LlN8MPS7KQs","title":"Snowfall","duration_sec":45}`),
	)
	reqOK.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recOK, reqOK)
	if recOK.Code != http.StatusOK {
		t.Fatalf("expected 200 for Direct playlist alarm, got %d %s", recOK.Code, recOK.Body.String())
	}

	select {
	case msg := <-dev.CommandChannel():
		var payload map[string]any
		if err := json.Unmarshal(msg, &payload); err != nil {
			t.Fatalf("invalid json dispatched: %v", err)
		}
		if payload["mode"] != "clova" || payload["is_alarm"] != true || payload["sound_source"] != "playlist" {
			t.Fatalf("unexpected alarm playlist payload: %+v", payload)
		}
		if payload["video_id"] != "LlN8MPS7KQs" || payload["alarm_fallback_preset"] != "morning_chime" {
			t.Fatalf("unexpected video/fallback fields: %+v", payload)
		}
	default:
		t.Fatal("expected playlist alarm command queued on device channel")
	}
}

func TestClovaAlarmSyncIncludesPlaylistFields(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dev := &hub.ConnectedDevice{
		MAC:       "C0:84:7D:00:C8:20",
		Chip:      "clova",
		OwnerID:   42,
		AudioMode: "clova",
	}
	dh.Register(dev)
	h := NewClovaHandler(cfg, dh)

	body := `{
		"owner_id": 42,
		"mac": "C0:84:7D:00:C8:20",
		"alarms": [{
			"slot_no": 1,
			"enabled": true,
			"label": "Pagi",
			"days": ["mon"],
			"time_hhmm": "07:00",
			"preset_id": "morning_chime",
			"sound_source": "playlist",
			"playlist_video_id": "LlN8MPS7KQs",
			"playlist_title": "Snowfall",
			"duration_sec": 60,
			"tz_offset_sec": 25200
		}]
	}`
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/api/internal/clova/alarms/sync", bytes.NewBufferString(body))
	req.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaAlarmSync(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("expected 200 on alarm sync, got %d %s", rec.Code, rec.Body.String())
	}
	select {
	case msg := <-dev.CommandChannel():
		s := string(msg)
		if !strings.Contains(s, `"sound_source":"playlist"`) || !strings.Contains(s, `"playlist_video_id":"LlN8MPS7KQs"`) {
			t.Fatalf("expected playlist alarm fields in sync frame, got: %s", s)
		}
	default:
		t.Fatal("expected alarm_sync frame queued")
	}
}
