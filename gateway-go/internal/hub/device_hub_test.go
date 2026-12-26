package hub

import "testing"

func TestUnregisterIfSamePreventsStaleDisconnectClobber(t *testing.T) {
	h := NewDeviceHub()
	oldDev := &ConnectedDevice{MAC: "C0:84:7D:00:C8:20", OwnerID: 9, Chip: "clova"}
	newDev := &ConnectedDevice{MAC: "C0:84:7D:00:C8:20", OwnerID: 9, Chip: "clova"}

	h.Register(oldDev)
	h.Register(newDev)

	if removed := h.UnregisterIfSame(oldDev.MAC, oldDev); removed {
		t.Fatal("stale socket must not unregister newer reconnected socket")
	}
	if _, ok := h.EnqueueCommandForOwner(9, newDev.MAC, "clova", []byte(`{"action":"set_volume"}`)); !ok {
		t.Fatal("newer reconnected socket must remain addressable after stale disconnect")
	}
	if removed := h.UnregisterIfSame(newDev.MAC, newDev); !removed {
		t.Fatal("current socket must unregister cleanly")
	}
	if _, ok := h.EnqueueCommandForOwner(9, newDev.MAC, "clova", []byte(`{"action":"set_volume"}`)); ok {
		t.Fatal("device should be gone after current socket unregisters")
	}
}
