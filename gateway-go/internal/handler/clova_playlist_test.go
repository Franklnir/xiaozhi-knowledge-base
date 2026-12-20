package handler

import (
	"encoding/json"
	"testing"

	"gateway-go/internal/hub"
)

func TestClovaDirectPlaylistRepeatClampAndAutoAdvance(t *testing.T) {
	dh := hub.NewDeviceHub()
	dev := &hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	}
	dh.Register(dev)

	h := NewClovaHandler(nil, dh)
	tracks := []ClovaPlaylistTrack{
		{TrackID: 1, VideoID: "vidAAA", Title: "Lagu Satu"},
		{TrackID: 2, VideoID: "vidBBB", Title: "Lagu Dua"},
	}

	// Request repeat=99 -> must clamp strictly to 10
	snap, _, sent := h.StartClovaDirectPlaylist(42, dev.MAC, tracks, 1, 0, false, 99, "req-pl-1")
	if !sent {
		t.Fatalf("expected direct playlist dispatch to succeed")
	}
	if snap.RepeatCount != 10 {
		t.Fatalf("expected RepeatCount clamped to 10, got %d", snap.RepeatCount)
	}
	// Verify dispatched payload uses mode="clova" (Direct)
	raw := <-dev.CommandChannel()
	var cmd map[string]any
	if err := json.Unmarshal(raw, &cmd); err != nil {
		t.Fatalf("invalid json payload: %v", err)
	}
	if cmd["mode"] != "clova" || cmd["video_id"] != "vidAAA" {
		t.Fatalf("expected mode=clova video_id=vidAAA, got %+v", cmd)
	}

	// Update repeat to 2 and test auto-repeat then auto-advance to vidBBB then stop
	snap, ok := h.UpdateClovaDirectPlaylistMode(42, dev.MAC, nil, intPtr(2))
	if !ok || snap.RepeatCount != 2 {
		t.Fatalf("expected updated RepeatCount=2, got ok=%v snap=%+v", ok, snap)
	}

	// 1st finish -> should replay vidAAA (repeat 2/2)
	h.OnClovaTrackFinished(42, dev.MAC, "vidAAA", "req-fin-1")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidAAA" || cmd["mode"] != "clova" {
		t.Fatalf("expected replay vidAAA, got %+v", cmd)
	}

	// 2nd finish -> should advance to vidBBB (repeat 1/2)
	h.OnClovaTrackFinished(42, dev.MAC, "vidAAA", "req-fin-2")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidBBB" || cmd["mode"] != "clova" {
		t.Fatalf("expected advance to vidBBB, got %+v", cmd)
	}

	// Manual stop -> must deactivate session so further finishes do nothing
	stopped := h.StopClovaPlaylist(42, dev.MAC)
	if stopped.Active {
		t.Fatalf("expected session inactive after stop")
	}
}

func intPtr(v int) *int { return &v }
