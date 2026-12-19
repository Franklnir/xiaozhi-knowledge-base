package hub

import (
	"sync"
	"time"
)

// ConnectedDevice represents an active ESP32 or Clova ON+ board WebSocket connection.
type ConnectedDevice struct {
	MAC          string    `json:"mac"`
	CleanMAC     string    `json:"clean_mac"`
	IP           string    `json:"ip"`
	Chip         string    `json:"chip"`
	OwnerID      int64     `json:"owner_id"`
	ConnectedAt  time.Time `json:"connected_at"`
	LastPing     time.Time `json:"last_ping"`
	LANIP        string    `json:"lan_ip,omitempty"`
	SSID         string    `json:"ssid,omitempty"`
	DashboardURL string    `json:"dashboard_url,omitempty"`
	Hostname     string    `json:"hostname,omitempty"`
	FWVersion    string    `json:"fw_version,omitempty"`
	StatusAt     time.Time `json:"status_at,omitempty"`
	cmdCh        chan []byte
}

// CommandChannel returns the device's buffered outbound command channel.
func (d *ConnectedDevice) CommandChannel() <-chan []byte {
	return d.cmdCh
}

// DeviceHub maintains in-memory tracking of all connected ESP32/Clova boards.
type DeviceHub struct {
	mu      sync.RWMutex
	devices map[string]*ConnectedDevice
}

// NewDeviceHub creates a new DeviceHub.
func NewDeviceHub() *DeviceHub {
	return &DeviceHub{
		devices: make(map[string]*ConnectedDevice),
	}
}

// Register adds or updates a connected device.
func (h *DeviceHub) Register(dev *ConnectedDevice) {
	if dev == nil || dev.MAC == "" {
		return
	}
	if dev.cmdCh == nil {
		dev.cmdCh = make(chan []byte, 8)
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	h.devices[dev.MAC] = dev
}

// Unregister removes a device by MAC address.
func (h *DeviceHub) Unregister(mac string) {
	if mac == "" {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	delete(h.devices, mac)
}

// UpdatePing records heartbeat/activity from a device.
func (h *DeviceHub) UpdatePing(mac string) {
	if mac == "" {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if dev, ok := h.devices[mac]; ok {
		dev.LastPing = time.Now()
	}
}

// UpdateClovaStatus updates validated runtime LAN telemetry for a connected Clova device.
func (h *DeviceHub) UpdateClovaStatus(mac, lanIP, ssid, dashboardURL, hostname, fwVersion string) {
	if mac == "" {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if dev, ok := h.devices[mac]; ok {
		dev.LANIP = lanIP
		dev.SSID = ssid
		dev.DashboardURL = dashboardURL
		dev.Hostname = hostname
		dev.FWVersion = fwVersion
		dev.StatusAt = time.Now()
		dev.LastPing = dev.StatusAt
	}
}

// ListByOwner returns shallow copies of connected devices owned by ownerID.
// Optional chipFilter restricts results to devices whose chip equals chipFilter.
func (h *DeviceHub) ListByOwner(ownerID int64, chipFilter string) []ConnectedDevice {
	if ownerID <= 0 {
		return nil
	}
	h.mu.RLock()
	defer h.mu.RUnlock()
	var out []ConnectedDevice
	for _, dev := range h.devices {
		if dev.OwnerID != ownerID {
			continue
		}
		if chipFilter != "" && dev.Chip != chipFilter {
			continue
		}
		cp := *dev
		cp.cmdCh = nil
		out = append(out, cp)
	}
	return out
}

// ListUnclaimed returns shallow copies of connected devices with OwnerID == 0.
func (h *DeviceHub) ListUnclaimed(chipFilter string) []ConnectedDevice {
	h.mu.RLock()
	defer h.mu.RUnlock()
	var out []ConnectedDevice
	for _, dev := range h.devices {
		if dev.OwnerID != 0 {
			continue
		}
		if chipFilter != "" && dev.Chip != chipFilter {
			continue
		}
		cp := *dev
		cp.cmdCh = nil
		out = append(out, cp)
	}
	return out
}

// ClaimUnclaimedForOwner binds an unclaimed connected device to ownerID.
// Status values: "claimed", "already_yours", "already_owned", "none", "ambiguous", "invalid_owner".
func (h *DeviceHub) ClaimUnclaimedForOwner(ownerID int64, targetMAC, chipFilter string) (ConnectedDevice, string, int) {
	if ownerID <= 0 {
		return ConnectedDevice{}, "invalid_owner", 0
	}
	h.mu.Lock()
	defer h.mu.Unlock()

	if targetMAC != "" {
		dev, ok := h.devices[targetMAC]
		if !ok || (chipFilter != "" && dev.Chip != chipFilter) {
			return ConnectedDevice{}, "none", 0
		}
		if dev.OwnerID == ownerID {
			cp := *dev
			cp.cmdCh = nil
			return cp, "already_yours", 1
		}
		if dev.OwnerID != 0 {
			return ConnectedDevice{}, "already_owned", 0
		}
		dev.OwnerID = ownerID
		cp := *dev
		cp.cmdCh = nil
		return cp, "claimed", 1
	}

	var unclaimed []*ConnectedDevice
	for _, dev := range h.devices {
		if chipFilter != "" && dev.Chip != chipFilter {
			continue
		}
		if dev.OwnerID == 0 {
			unclaimed = append(unclaimed, dev)
		}
	}
	if len(unclaimed) == 0 {
		return ConnectedDevice{}, "none", 0
	}
	if len(unclaimed) > 1 {
		return ConnectedDevice{}, "ambiguous", len(unclaimed)
	}
	unclaimed[0].OwnerID = ownerID
	cp := *unclaimed[0]
	cp.cmdCh = nil
	return cp, "claimed", 1
}

// EnqueueCommandForOwner safely queues a command payload for a connected device owned by ownerID.
// Returns (targetMAC, true) if queued, or ("", false) if no matching device is connected.
func (h *DeviceHub) EnqueueCommandForOwner(ownerID int64, targetMAC, chipFilter string, payload []byte) (string, bool) {
	if ownerID <= 0 || len(payload) == 0 {
		return "", false
	}
	h.mu.RLock()
	defer h.mu.RUnlock()
	for _, dev := range h.devices {
		if dev.OwnerID != ownerID {
			continue
		}
		if chipFilter != "" && dev.Chip != chipFilter {
			continue
		}
		if targetMAC != "" && dev.MAC != targetMAC {
			continue
		}
		if dev.cmdCh == nil {
			continue
		}
		select {
		case dev.cmdCh <- payload:
			return dev.MAC, true
		default:
			return dev.MAC, false
		}
	}
	return "", false
}

// Get looks up a connected device by MAC.
func (h *DeviceHub) Get(mac string) (*ConnectedDevice, bool) {
	h.mu.RLock()
	defer h.mu.RUnlock()
	dev, ok := h.devices[mac]
	return dev, ok
}

// Count returns the number of currently connected devices.
func (h *DeviceHub) Count() int {
	h.mu.RLock()
	defer h.mu.RUnlock()
	return len(h.devices)
}

// List returns a slice of all currently connected devices.
func (h *DeviceHub) List() []*ConnectedDevice {
	h.mu.RLock()
	defer h.mu.RUnlock()
	list := make([]*ConnectedDevice, 0, len(h.devices))
	for _, dev := range h.devices {
		list = append(list, dev)
	}
	return list
}
