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
	// Verify dispatched payload uses mode="clova" (Direct) and has_next=true
	raw := <-dev.CommandChannel()
	var cmd map[string]any
	if err := json.Unmarshal(raw, &cmd); err != nil {
		t.Fatalf("invalid json payload: %v", err)
	}
	if cmd["mode"] != "clova" || cmd["video_id"] != "vidAAA" || cmd["has_next"] != true {
		t.Fatalf("expected mode=clova video_id=vidAAA has_next=true, got %+v", cmd)
	}

	// Update repeat to 2 and test auto-repeat then auto-advance to vidBBB then stop
	snap, ok := h.UpdateClovaDirectPlaylistMode(42, dev.MAC, nil, intPtr(2))
	if !ok || snap.RepeatCount != 2 {
		t.Fatalf("expected updated RepeatCount=2, got ok=%v snap=%+v", ok, snap)
	}

	// 1st finish -> should replay vidAAA (repeat 2/2, has_next=true because vidBBB remains)
	h.OnClovaTrackFinished(42, dev.MAC, "vidAAA", "req-fin-1")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidAAA" || cmd["mode"] != "clova" || cmd["has_next"] != true {
		t.Fatalf("expected replay vidAAA has_next=true, got %+v", cmd)
	}

	// 2nd finish -> should advance to vidBBB (repeat 1/2, has_next=true because repeat 2/2 remains)
	h.OnClovaTrackFinished(42, dev.MAC, "vidAAA", "req-fin-2")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidBBB" || cmd["mode"] != "clova" || cmd["has_next"] != true {
		t.Fatalf("expected advance to vidBBB has_next=true, got %+v", cmd)
	}

	// 3rd finish -> vidBBB repeat 2/2 (FINAL play -> has_next=false!)
	h.OnClovaTrackFinished(42, dev.MAC, "vidBBB", "req-fin-3")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidBBB" || cmd["has_next"] != false {
		t.Fatalf("expected final replay vidBBB has_next=false, got %+v", cmd)
	}

	// 4th finish -> playlist ends cleanly (sess.Active == false)
	h.OnClovaTrackFinished(42, dev.MAC, "vidBBB", "req-fin-4")
	select {
	case extra := <-dev.CommandChannel():
		t.Fatalf("expected no command after playlist finished, got %s", string(extra))
	default:
	}

	// Single direct YouTube track repeat 3x (without saved playlist track_id)
	single := []ClovaPlaylistTrack{{TrackID: 0, VideoID: "vidSOLO", Title: "Solo Song"}}
	snapS, _, sentS := h.StartClovaDirectPlaylist(42, dev.MAC, single, 0, 0, false, 3, "req-solo")
	if !sentS || snapS.RepeatCount != 3 {
		t.Fatalf("expected single repeat=3 session, got sent=%v snap=%+v", sentS, snapS)
	}
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidSOLO" || cmd["has_next"] != true {
		t.Fatalf("expected solo 1/3 has_next=true, got %+v", cmd)
	}
	h.OnClovaTrackFinished(42, dev.MAC, "vidSOLO", "req-solo-2")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidSOLO" || cmd["has_next"] != true {
		t.Fatalf("expected solo 2/3 has_next=true, got %+v", cmd)
	}
	h.OnClovaTrackFinished(42, dev.MAC, "vidSOLO", "req-solo-3")
	raw = <-dev.CommandChannel()
	_ = json.Unmarshal(raw, &cmd)
	if cmd["video_id"] != "vidSOLO" || cmd["has_next"] != false {
		t.Fatalf("expected solo 3/3 has_next=false, got %+v", cmd)
	}

	// Manual stop -> must deactivate session so further finishes do nothing
	stopped := h.StopClovaPlaylist(42, dev.MAC)
	if stopped.Active {
		t.Fatalf("expected session inactive after stop")
	}
}

func intPtr(v int) *int { return &v }
