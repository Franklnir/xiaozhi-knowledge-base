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

func TestClovaRadioPlayBluetoothGuardPlaylistStopAndDispatch(t *testing.T) {
	cfg := &config.Config{
		InternalAPIKey: "test-secret-key",
		ServerBaseURL:  "https://xiaozhiscig.biz.id",
	}
	dh := hub.NewDeviceHub()
	dev := &hub.ConnectedDevice{
		MAC:             "C0:84:7D:00:C8:20",
		Chip:            "clova",
		OwnerID:         42,
		AudioMode:       "clova",
		BluetoothActive: true,
	}
	dh.Register(dev)
	h := NewClovaHandler(cfg, dh)

	// 1. BluetoothActive == true -> MUST reject radio_play with 409 Conflict
	recBT := httptest.NewRecorder()
	reqBT := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/command",
		bytes.NewBufferString(`{"owner_id":42,"mac":"C0:84:7D:00:C8:20","action":"radio_play","station_id":"radio_bbc_world","stream_url":"https://stream.live.vc.bbcmedia.co.uk/bbc_world_service","title":"Radio: BBC World Service"}`),
	)
	reqBT.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recBT, reqBT)
	if recBT.Code != http.StatusConflict || !strings.Contains(recBT.Body.String(), `"bluetooth_active":true`) {
		t.Fatalf("expected 409 bluetooth_active conflict, got %d %s", recBT.Code, recBT.Body.String())
	}

	// 2. Disable Bluetooth, start a YouTube playlist session, then start Direct Radio -> playlist must stop and radio dispatches
	dev.BluetoothActive = false
	h.StartClovaDirectPlaylist(42, dev.MAC, []ClovaPlaylistTrack{
		{TrackID: 1, VideoID: "LlN8MPS7KQs", Title: "Snowfall"},
	}, 1, 0, false, 1, "req-pl")
	// Drain playlist play message
	select {
	case <-dev.CommandChannel():
	default:
	}

	recOK := httptest.NewRecorder()
	reqOK := httptest.NewRequest(
		http.MethodPost,
		"/api/internal/clova/command",
		bytes.NewBufferString(`{"owner_id":42,"mac":"C0:84:7D:00:C8:20","action":"radio_play","station_id":"radio_bbc_world","stream_url":"https://stream.live.vc.bbcmedia.co.uk/bbc_world_service","title":"Radio: BBC World Service"}`),
	)
	reqOK.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(recOK, reqOK)
	if recOK.Code != http.StatusOK {
		t.Fatalf("expected 200 on radio_play, got %d %s", recOK.Code, recOK.Body.String())
	}

	if snap := h.GetClovaPlaylistState(42, dev.MAC); snap.Active {
		t.Fatalf("expected YouTube Direct playlist to be stopped when radio starts, got active=%v", snap.Active)
	}

	select {
	case msg := <-dev.CommandChannel():
		var payload map[string]any
		if err := json.Unmarshal(msg, &payload); err != nil {
			t.Fatalf("invalid json dispatched: %v", err)
		}
		if payload["mode"] != "radio_direct" || payload["is_radio"] != true || payload["video_id"] != "radio_bbc_world" {
			t.Fatalf("unexpected radio_direct payload: %+v", payload)
		}
	default:
		t.Fatal("expected radio_direct audio_command on device channel")
	}

	// 3. Telemetry MusicVideoID persists on ConnectedDevice
	updated := dh.UpdateClovaTelemetry(42, dev.MAC, dev.CleanMAC, hub.ClovaTelemetry{
		MusicState:   "paused",
		MusicTitle:   "Radio: BBC World Service",
		MusicVideoID: "radio_bbc_world",
	})
	if updated.MusicVideoID != "radio_bbc_world" || updated.MusicState != "paused" {
		t.Fatalf("expected MusicVideoID and MusicState synced, got %+v", updated)
	}
}
