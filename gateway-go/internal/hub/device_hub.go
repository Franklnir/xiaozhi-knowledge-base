package hub

import (
	"sync"
	"time"
)

const maxClovaLogsPerDevice = 100

// ClovaLogEntry represents a single bounded log line from a Clova ON+ speaker or control channel.
type ClovaLogEntry struct {
	Timestamp string `json:"timestamp"`
	Source    string `json:"source,omitempty"` // "device" (one-way Clova->Web) or "control" (two-way CMD/ACK/SYNC)
	Level     string `json:"level"`
	Message   string `json:"message"`
	RequestID string `json:"request_id,omitempty"`
}

// ClovaAck represents a bidirectional verification response from a Clova ON+ speaker.
type ClovaAck struct {
	RequestID string `json:"request_id"`
	Action    string `json:"action"`
	Status    string `json:"status"` // "ok", "error", "downloading"
	Detail    string `json:"detail"`
	MAC       string `json:"mac,omitempty"`
}

// ClovaTelemetry carries runtime health/audio metrics matching the local :8080 dashboard.
type ClovaTelemetry struct {
	LANIP          string `json:"lan_ip,omitempty"`
	SSID           string `json:"ssid,omitempty"`
	DashboardURL   string `json:"dashboard_url,omitempty"`
	Hostname       string `json:"hostname,omitempty"`
	FWVersion      string `json:"fw_version,omitempty"`
	RAMUsedMB      int    `json:"ram_used_mb,omitempty"`
	RAMTotalMB     int    `json:"ram_total_mb,omitempty"`
	StorageUsedMB  int    `json:"storage_used_mb,omitempty"`
	StorageTotalMB int    `json:"storage_total_mb,omitempty"`
	RSSI            int    `json:"rssi,omitempty"`
	UptimeSec       int64  `json:"uptime_sec,omitempty"`
	Volume          *int   `json:"volume,omitempty"`
	EQ              []int  `json:"eq,omitempty"`
	LEDState        string `json:"led_state,omitempty"`
	State           string `json:"state,omitempty"`
	Muted           *bool  `json:"muted,omitempty"`
	BluetoothActive *bool  `json:"bluetooth_active,omitempty"`
	MusicState      string `json:"music_state,omitempty"`
	MusicTitle      string `json:"music_title,omitempty"`
	AudioMode       string `json:"audio_mode,omitempty"`
	Transport       string `json:"transport,omitempty"`
	ActiveApp       string `json:"active_app,omitempty"`
	RecState        string `json:"rec_state,omitempty"`
	RecUsedBytes    *int64 `json:"rec_used_bytes,omitempty"`
	RecQuotaBytes   *int64 `json:"rec_quota_bytes,omitempty"`
	RecWarning      string `json:"rec_warning,omitempty"`
}

// ConnectedDevice represents an active ESP32 or Clova ON+ board connection.
type ConnectedDevice struct {
	MAC            string    `json:"mac"`
	CleanMAC       string    `json:"clean_mac"`
	IP             string    `json:"ip"`
	Chip           string    `json:"chip"`
	OwnerID        int64     `json:"owner_id"`
	ConnectedAt    time.Time `json:"connected_at"`
	LastPing       time.Time `json:"last_ping"`
	LANIP          string    `json:"lan_ip,omitempty"`
	SSID           string    `json:"ssid,omitempty"`
	DashboardURL   string    `json:"dashboard_url,omitempty"`
	Hostname       string    `json:"hostname,omitempty"`
	FWVersion      string    `json:"fw_version,omitempty"`
	RAMUsedMB      int       `json:"ram_used_mb,omitempty"`
	RAMTotalMB     int       `json:"ram_total_mb,omitempty"`
	StorageUsedMB  int       `json:"storage_used_mb,omitempty"`
	StorageTotalMB int       `json:"storage_total_mb,omitempty"`
	RSSI           int       `json:"rssi,omitempty"`
	UptimeSec      int64     `json:"uptime_sec,omitempty"`
	Volume          int       `json:"volume"`
	EQ              []int     `json:"eq,omitempty"`
	LEDState        string    `json:"led_state,omitempty"`
	State           string    `json:"state,omitempty"`
	Muted           bool      `json:"muted"`
	BluetoothActive bool      `json:"bluetooth_active"`
	MusicState      string    `json:"music_state,omitempty"`
	MusicTitle      string    `json:"music_title,omitempty"`
	AudioMode       string    `json:"audio_mode,omitempty"`
	Transport       string    `json:"transport,omitempty"`
	ActiveApp       string    `json:"active_app,omitempty"`
	RecState        string    `json:"rec_state,omitempty"`
	RecUsedBytes    int64     `json:"rec_used_bytes,omitempty"`
	RecQuotaBytes   int64     `json:"rec_quota_bytes,omitempty"`
	RecWarning      string    `json:"rec_warning,omitempty"`
	StatusAt        time.Time `json:"status_at,omitempty"`
	LastAckAt       time.Time `json:"last_ack_at,omitempty"`
	TokenHash       string    `json:"-"`
	cmdCh           chan []byte
	closeFn         func()
}

// SetCloseFunc registers a callback to forcibly terminate an active device connection.
func (d *ConnectedDevice) SetCloseFunc(fn func()) {
	d.closeFn = fn
}

// CommandChannel returns the device's buffered outbound command channel.
func (d *ConnectedDevice) CommandChannel() <-chan []byte {
	return d.cmdCh
}

// DeviceHub maintains in-memory tracking of all connected ESP32/Clova boards.
type DeviceHub struct {
	mu               sync.RWMutex
	devices          map[string]*ConnectedDevice
	clovaLogs        map[string][]ClovaLogEntry
	clovaDeviceLogs  map[string][]ClovaLogEntry
	clovaControlLogs map[string][]ClovaLogEntry
	pendingAcks      map[string]chan ClovaAck
}

// NewDeviceHub creates a new DeviceHub.
func NewDeviceHub() *DeviceHub {
	return &DeviceHub{
		devices:          make(map[string]*ConnectedDevice),
		clovaLogs:        make(map[string][]ClovaLogEntry),
		clovaDeviceLogs:  make(map[string][]ClovaLogEntry),
		clovaControlLogs: make(map[string][]ClovaLogEntry),
		pendingAcks:      make(map[string]chan ClovaAck),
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
	if dev.Transport == "" {
		dev.Transport = "ws"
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

// UpdateClovaTelemetry updates (or upserts via MQTT) rich :8080-style telemetry for a Clova device.
func (h *DeviceHub) UpdateClovaTelemetry(ownerID int64, mac, cleanMAC string, t ClovaTelemetry) ConnectedDevice {
	if mac == "" {
		return ConnectedDevice{}
	}
	now := time.Now()
	h.mu.Lock()
	defer h.mu.Unlock()

	dev, ok := h.devices[mac]
	if !ok {
		dev = &ConnectedDevice{
			MAC:         mac,
			CleanMAC:    cleanMAC,
			Chip:        "clova",
			OwnerID:     ownerID,
			ConnectedAt: now,
			Transport:   "mqtt",
		}
		h.devices[mac] = dev
	} else if dev.OwnerID == 0 && ownerID > 0 {
		dev.OwnerID = ownerID
	}

	if t.LANIP != "" {
		dev.LANIP = t.LANIP
		dev.DashboardURL = "http://" + t.LANIP + "/"
	}
	if t.DashboardURL != "" {
		dev.DashboardURL = t.DashboardURL
	}
	if t.SSID != "" {
		dev.SSID = t.SSID
	}
	if t.Hostname != "" {
		dev.Hostname = t.Hostname
	}
	if t.FWVersion != "" {
		dev.FWVersion = t.FWVersion
	}
	if t.RAMTotalMB > 0 {
		dev.RAMUsedMB = t.RAMUsedMB
		dev.RAMTotalMB = t.RAMTotalMB
	}
	if t.StorageTotalMB > 0 {
		dev.StorageUsedMB = t.StorageUsedMB
		dev.StorageTotalMB = t.StorageTotalMB
	}
	if t.RSSI != 0 {
		dev.RSSI = t.RSSI
	}
	if t.UptimeSec > 0 {
		dev.UptimeSec = t.UptimeSec
	}
	if t.Volume != nil && *t.Volume >= 0 && *t.Volume <= 100 {
		dev.Volume = *t.Volume
	}
	if len(t.EQ) == 5 {
		eqCopy := make([]int, 5)
		copy(eqCopy, t.EQ)
		dev.EQ = eqCopy
	}
	if t.LEDState != "" {
		dev.LEDState = t.LEDState
	}
	if t.State != "" {
		dev.State = t.State
	}
	if t.Muted != nil {
		dev.Muted = *t.Muted
	}
	if t.BluetoothActive != nil {
		dev.BluetoothActive = *t.BluetoothActive
	}
	if t.MusicState != "" {
		dev.MusicState = t.MusicState
		dev.MusicTitle = t.MusicTitle
	}
	if t.AudioMode == "clova" || t.AudioMode == "server" {
		dev.AudioMode = t.AudioMode
	}
	if t.Transport != "" {
		dev.Transport = t.Transport
	}
	if t.ActiveApp == "xiaozhi" || t.ActiveApp == "recorder" || t.ActiveApp == "bluetooth" {
		dev.ActiveApp = t.ActiveApp
	}
	if t.RecState != "" {
		dev.RecState = t.RecState
	}
	if t.RecUsedBytes != nil {
		dev.RecUsedBytes = *t.RecUsedBytes
	}
	if t.RecQuotaBytes != nil && *t.RecQuotaBytes > 0 {
		dev.RecQuotaBytes = *t.RecQuotaBytes
	}
	if t.RecWarning != "" || t.RecUsedBytes != nil {
		dev.RecWarning = t.RecWarning
	}
	dev.StatusAt = now
	dev.LastPing = now

	cp := *dev
	cp.cmdCh = nil
	cp.closeFn = nil
	return cp
}

// DisconnectClova immediately closes active Clova connections for ownerID matching mac or tokenHash.
func (h *DeviceHub) DisconnectClova(ownerID int64, mac string, tokenHash string) int {
	if ownerID <= 0 {
		return 0
	}
	var closers []func()
	h.mu.RLock()
	for _, dev := range h.devices {
		if dev.Chip != "clova" || dev.OwnerID != ownerID {
			continue
		}
		match := false
		if tokenHash != "" && dev.TokenHash == tokenHash {
			match = true
		} else if mac != "" && dev.MAC == mac {
			match = true
		} else if tokenHash == "" && mac == "" {
			match = true
		}
		if match && dev.closeFn != nil {
			closers = append(closers, dev.closeFn)
		}
	}
	h.mu.RUnlock()
	for _, fn := range closers {
		fn()
	}
	return len(closers)
}

// RegisterClovaAck creates a waiter channel for a bidirectional command ACK keyed by request_id.
func (h *DeviceHub) RegisterClovaAck(reqID string) <-chan ClovaAck {
	ch := make(chan ClovaAck, 1)
	if reqID == "" {
		return ch
	}
	h.mu.Lock()
	if h.pendingAcks == nil {
		h.pendingAcks = make(map[string]chan ClovaAck)
	}
	h.pendingAcks[reqID] = ch
	h.mu.Unlock()
	return ch
}

// CancelClovaAck removes a pending ACK waiter.
func (h *DeviceHub) CancelClovaAck(reqID string) {
	if reqID == "" {
		return
	}
	h.mu.Lock()
	delete(h.pendingAcks, reqID)
	h.mu.Unlock()
}

// ResolveClovaAck delivers a device ACK to any waiting HTTP command caller and records LastAckAt.
func (h *DeviceHub) ResolveClovaAck(reqID, mac string, ack ClovaAck) bool {
	h.mu.Lock()
	if dev, ok := h.devices[mac]; ok {
		dev.LastAckAt = time.Now()
	}
	ch, ok := h.pendingAcks[reqID]
	if ok {
		delete(h.pendingAcks, reqID)
	}
	h.mu.Unlock()
	if ok {
		ack.RequestID = reqID
		ack.MAC = mac
		select {
		case ch <- ack:
		default:
		}
		return true
	}
	return false
}

// AppendClovaLog appends a bounded log line, routing automatically to device (one-way) or control (two-way) buffers.
func (h *DeviceHub) AppendClovaLog(mac, level, message, reqID string) ClovaLogEntry {
	src := "device"
	switch level {
	case "cmd", "ack", "sync", "timeout", "error":
		src = "control"
	}
	return h.AppendClovaLogWithSource(mac, src, level, message, reqID)
}

// AppendClovaLogWithSource appends a bounded log line to an explicit ring buffer ("device" or "control").
func (h *DeviceHub) AppendClovaLogWithSource(mac, source, level, message, reqID string) ClovaLogEntry {
	if source != "control" {
		source = "device"
	}
	entry := ClovaLogEntry{
		Timestamp: time.Now().UTC().Format(time.RFC3339),
		Source:    source,
		Level:     level,
		Message:   message,
		RequestID: reqID,
	}
	if mac == "" {
		return entry
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.clovaDeviceLogs == nil {
		h.clovaDeviceLogs = make(map[string][]ClovaLogEntry)
	}
	if h.clovaControlLogs == nil {
		h.clovaControlLogs = make(map[string][]ClovaLogEntry)
	}
	combined := append(h.clovaLogs[mac], entry)
	if len(combined) > maxClovaLogsPerDevice {
		combined = combined[len(combined)-maxClovaLogsPerDevice:]
	}
	h.clovaLogs[mac] = combined

	if source == "control" {
		ctrl := append(h.clovaControlLogs[mac], entry)
		if len(ctrl) > maxClovaLogsPerDevice {
			ctrl = ctrl[len(ctrl)-maxClovaLogsPerDevice:]
		}
		h.clovaControlLogs[mac] = ctrl
	} else {
		dev := append(h.clovaDeviceLogs[mac], entry)
		if len(dev) > maxClovaLogsPerDevice {
			dev = dev[len(dev)-maxClovaLogsPerDevice:]
		}
		h.clovaDeviceLogs[mac] = dev
	}
	return entry
}

// GetClovaLogsSplitForOwner returns separate one-way device logs and two-way control logs for ownerID.
func (h *DeviceHub) GetClovaLogsSplitForOwner(ownerID int64, targetMAC string) (deviceLogs, controlLogs []ClovaLogEntry, resolvedMAC string, ok bool) {
	if ownerID <= 0 {
		return nil, nil, "", false
	}
	h.mu.RLock()
	defer h.mu.RUnlock()

	for _, dev := range h.devices {
		if dev.OwnerID != ownerID || dev.Chip != "clova" {
			continue
		}
		if targetMAC != "" && dev.MAC != targetMAC {
			continue
		}
		resolvedMAC = dev.MAC
		break
	}
	if resolvedMAC == "" {
		return nil, nil, "", false
	}
	srcDev := h.clovaDeviceLogs[resolvedMAC]
	deviceLogs = make([]ClovaLogEntry, len(srcDev))
	copy(deviceLogs, srcDev)
	srcCtrl := h.clovaControlLogs[resolvedMAC]
	controlLogs = make([]ClovaLogEntry, len(srcCtrl))
	copy(controlLogs, srcCtrl)
	return deviceLogs, controlLogs, resolvedMAC, true
}

// GetClovaLogsForOwner returns buffered log entries only if the device belongs to ownerID.
func (h *DeviceHub) GetClovaLogsForOwner(ownerID int64, targetMAC string) ([]ClovaLogEntry, string, bool) {
	if ownerID <= 0 {
		return nil, "", false
	}
	h.mu.RLock()
	defer h.mu.RUnlock()

	var resolvedMAC string
	for _, dev := range h.devices {
		if dev.OwnerID != ownerID || dev.Chip != "clova" {
			continue
		}
		if targetMAC != "" && dev.MAC != targetMAC {
			continue
		}
		resolvedMAC = dev.MAC
		break
	}
	if resolvedMAC == "" {
		return nil, "", false
	}
	src := h.clovaLogs[resolvedMAC]
	out := make([]ClovaLogEntry, len(src))
	copy(out, src)
	return out, resolvedMAC, true
}

// FindOwnedClova verifies that targetMAC (or sole connected Clova) belongs to ownerID.
func (h *DeviceHub) FindOwnedClova(ownerID int64, targetMAC string) (ConnectedDevice, bool) {
	if ownerID <= 0 {
		return ConnectedDevice{}, false
	}
	h.mu.RLock()
	defer h.mu.RUnlock()
	for _, dev := range h.devices {
		if dev.OwnerID != ownerID || dev.Chip != "clova" {
			continue
		}
		if targetMAC != "" && dev.MAC != targetMAC {
			continue
		}
		cp := *dev
		cp.cmdCh = nil
		return cp, true
	}
	return ConnectedDevice{}, false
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
