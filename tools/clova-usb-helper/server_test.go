package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
)

type mockClovaTransport struct {
	mu          sync.Mutex
	probeState  string
	identifyHex string
	flashed     bool
	gotParts    map[string]int
}

func (m *mockClovaTransport) Probe() USBStatusSnapshot {
	m.mu.Lock()
	defer m.mu.Unlock()
	return USBStatusSnapshot{State: m.probeState, Service: "WinUSB"}
}

func (m *mockClovaTransport) OpenAndIdentify() (string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.identifyHex, nil
}

func (m *mockClovaTransport) FlashFullFactory(manifest *ClovaManifest, parts map[string][]byte, logFn func(string), progFn func(FlashProgressEvent)) error {
	m.mu.Lock()
	m.gotParts = make(map[string]int, len(parts))
	for k, v := range parts {
		m.gotParts[k] = len(v)
	}
	m.mu.Unlock()
	if progFn != nil {
		progFn(FlashProgressEvent{Phase: "usb_upload", SentBytes: manifest.TotalBytes, TotalBytes: manifest.TotalBytes, StageLabel: "done"})
		progFn(FlashProgressEvent{Phase: "boot_jump", SentBytes: manifest.TotalBytes, TotalBytes: manifest.TotalBytes, StageLabel: "jump"})
	}
	m.mu.Lock()
	m.flashed = true
	m.mu.Unlock()
	return nil
}

func (m *mockClovaTransport) Close() {}

func sha256Hex(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

func makeSampleBundle() (ClovaManifest, map[string][]byte) {
	dtb := append([]byte{0xD0, 0x0D, 0xFE, 0xED}, bytes.Repeat([]byte{0x11}, 60)...)
	kernel := bytes.Repeat([]byte{0x22}, 128)
	initrd := append([]byte{0x1F, 0x8B}, bytes.Repeat([]byte{0x33}, 62)...)
	rootfs := bytes.Repeat([]byte{0x44}, 256)

	partsBytes := map[string][]byte{
		"dtb":    dtb,
		"kernel": kernel,
		"initrd": initrd,
		"rootfs": rootfs,
	}
	m := ClovaManifest{
		Version: "v1.2.3-webusb",
		RAMLayout: ClovaRAMLayout{
			TrampolineAddr: 0x01040400,
			KernelAddr:     0x01200000,
			DTBAddr:        0x03800000,
			InitrdAddr:     0x03900000,
			PayloadAddr:    0x04C00000,
		},
		Parts: map[string]ClovaPartRecord{
			"dtb":    {Filename: "dtb.bin", Addr: 0x03800000, SizeBytes: int64(len(dtb)), SHA256: sha256Hex(dtb)},
			"kernel": {Filename: "kernel.bin", Addr: 0x01200000, SizeBytes: int64(len(kernel)), SHA256: sha256Hex(kernel)},
			"initrd": {Filename: "initrd.bin", Addr: 0x03900000, SizeBytes: int64(len(initrd)), SHA256: sha256Hex(initrd)},
			"rootfs": {Filename: "rootfs.bin", Addr: 0x04C00000, SizeBytes: int64(len(rootfs)), SHA256: sha256Hex(rootfs)},
		},
		TotalBytes: int64(len(dtb) + len(kernel) + len(initrd) + len(rootfs)),
	}
	return m, partsBytes
}

func TestSecurityGatesRejectOtherOriginsHostsAndNonClovaPresets(t *testing.T) {
	mock := &mockClovaTransport{probeState: "waiting"}
	srv := NewHelperServer(mock, nil)
	srv.pollInterval = 10 * time.Millisecond

	// 1. DNS rebinding host rejected
	req := httptest.NewRequest(http.MethodGet, "/health", nil)
	req.Host = "evil.example:17890"
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for bad Host, got %d", rec.Code)
	}

	// 2. Disallowed Origin rejected on preflight & health
	req = httptest.NewRequest(http.MethodOptions, "/v1/clova/session/start", nil)
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://evil.example")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for bad Origin preflight, got %d", rec.Code)
	}

	// 3. Allowed Origin preflight returns Private Network Access header
	req = httptest.NewRequest(http.MethodOptions, "/v1/clova/session/start", nil)
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusNoContent {
		t.Fatalf("expected 204 for allowed preflight, got %d", rec.Code)
	}
	if rec.Header().Get("Access-Control-Allow-Private-Network") != "true" {
		t.Fatalf("missing Access-Control-Allow-Private-Network: true")
	}

	// 4. Reject non-Clova preset header (ESP32 / custom)
	m, _ := makeSampleBundle()
	body, _ := json.Marshal(map[string]any{"preset_id": "esp32s3_cam", "manifest": m})
	req = httptest.NewRequest(http.MethodPost, "/v1/clova/session/start", bytes.NewReader(body))
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	req.Header.Set("X-Clova-Preset", "esp32s3_cam")
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for ESP32 preset header, got %d", rec.Code)
	}

	// 5. Reject mismatched preset_id inside JSON body even with Clova header
	req = httptest.NewRequest(http.MethodPost, "/v1/clova/session/start", bytes.NewReader(body))
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	req.Header.Set("X-Clova-Preset", AllowedPresetID)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for non-Clova preset_id in body, got %d", rec.Code)
	}
}

func TestClovaManifestValidationRejectsOutOfRangeDDRAndBadMagic(t *testing.T) {
	m, parts := makeSampleBundle()
	bad := m
	bad.RAMLayout.KernelAddr = 0x00100000
	if err := ValidateClovaManifest(&bad); err == nil {
		t.Fatal("expected error for kernel_addr outside Clova DDR range")
	}
	badDTB := append([]byte{0x00, 0x00, 0x00, 0x00}, parts["dtb"][4:]...)
	rec := m.Parts["dtb"]
	rec.SHA256 = sha256Hex(badDTB)
	if err := ValidatePartBytes("dtb", rec, badDTB); err == nil {
		t.Fatal("expected error for non-FDT DTB magic bytes")
	}
}

func TestClovaSessionEndToEndFlashAndRAMWipe(t *testing.T) {
	mock := &mockClovaTransport{probeState: "present", identifyHex: "00 07 00 10 00 00 00 00"}
	srv := NewHelperServer(mock, nil)
	srv.pollInterval = 10 * time.Millisecond
	m, parts := makeSampleBundle()

	// Start session
	startBody, _ := json.Marshal(map[string]any{"preset_id": AllowedPresetID, "manifest": m})
	req := httptest.NewRequest(http.MethodPost, "/v1/clova/session/start", bytes.NewReader(startBody))
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	req.Header.Set("X-Clova-Preset", AllowedPresetID)
	rec := httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("session start failed: %d %s", rec.Code, rec.Body.String())
	}
	var startResp struct {
		SessionID string `json:"session_id"`
	}
	if err := json.Unmarshal(rec.Body.Bytes(), &startResp); err != nil || startResp.SessionID == "" {
		t.Fatalf("invalid session_id response: %s", rec.Body.String())
	}

	// Upload tampered part rejected
	badKernel := bytes.Repeat([]byte{0x99}, len(parts["kernel"]))
	req = httptest.NewRequest(http.MethodPost, "/v1/clova/session/"+startResp.SessionID+"/part/kernel", bytes.NewReader(badKernel))
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	req.Header.Set("X-Clova-Preset", AllowedPresetID)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for tampered SHA-256 kernel, got %d", rec.Code)
	}

	// Upload valid 4 parts
	for _, spec := range RequiredPartsOrder {
		req = httptest.NewRequest(http.MethodPost, "/v1/clova/session/"+startResp.SessionID+"/part/"+spec.Key, bytes.NewReader(parts[spec.Key]))
		req.Host = "127.0.0.1:17890"
		req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
		req.Header.Set("X-Clova-Preset", AllowedPresetID)
		rec = httptest.NewRecorder()
		srv.ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("upload %s failed: %d %s", spec.Key, rec.Code, rec.Body.String())
		}
	}

	// Arm immediate auto-flash
	req = httptest.NewRequest(http.MethodPost, "/v1/clova/session/"+startResp.SessionID+"/arm", nil)
	req.Host = "127.0.0.1:17890"
	req.Header.Set("Origin", "https://xiaozhiscig.biz.id")
	req.Header.Set("X-Clova-Preset", AllowedPresetID)
	rec = httptest.NewRecorder()
	srv.ServeHTTP(rec, req)
	if rec.Code != http.StatusAccepted {
		t.Fatalf("arm failed: %d %s", rec.Code, rec.Body.String())
	}

	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		mock.mu.Lock()
		done := mock.flashed
		mock.mu.Unlock()
		if done {
			break
		}
		time.Sleep(15 * time.Millisecond)
	}
	mock.mu.Lock()
	flashed := mock.flashed
	mock.mu.Unlock()
	if !flashed {
		t.Fatal("expected auto-flash loop to lock and flash Clova ON+")
	}

	// Wait briefly for post-flash RAM wipe
	time.Sleep(30 * time.Millisecond)
	srv.mu.Lock()
	partsLeft := len(srv.session.Parts)
	state := srv.session.State
	srv.mu.Unlock()
	if state != "done" || partsLeft != 0 {
		t.Fatalf("expected state=done and 0 RAM parts left, got state=%s parts=%d", state, partsLeft)
	}
}
