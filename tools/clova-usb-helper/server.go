package main

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"
)

func buildDefaultAllowedOrigins() map[string]bool {
	m := map[string]bool{
		"https://xiaozhiscig.biz.id":     true,
		"https://www.xiaozhiscig.biz.id": true,
	}
	for _, host := range []string{"localhost", "127.0.0.1"} {
		for _, port := range []int{7860, 8000} {
			m[fmt.Sprintf("http://%s:%d", host, port)] = true
		}
	}
	return m
}

var DefaultAllowedOrigins = buildDefaultAllowedOrigins()

var DefaultAllowedHosts = map[string]bool{
	"127.0.0.1:17890": true,
	"localhost:17890": true,
}

const (
	sessionIdleTTL  = 10 * time.Minute
	maxLogLines     = 120
	usbPollInterval = 50 * time.Millisecond
)

type HelperSession struct {
	ID           string
	Origin       string
	Manifest     *ClovaManifest
	Parts        map[string][]byte
	State        string // receiving | waiting_usb | usb_locked | flashing | boot_jump | done | error | cancelled
	Phase        string
	StageLabel   string
	SentBytes    int64
	TotalBytes   int64
	IdentifyHex  string
	LastError    string
	Logs         []string
	CreatedAt    time.Time
	UpdatedAt    time.Time
	CancelCh     chan struct{}
	cancelClosed bool
	loopRunning  bool
	retryCount   int
}

type HelperServer struct {
	mu             sync.Mutex
	transport      ClovaTransport
	allowedOrigins map[string]bool
	allowedHosts   map[string]bool
	pollInterval   time.Duration
	session        *HelperSession
	onLog          func(string)
}

func NewHelperServer(transport ClovaTransport, onLog func(string)) *HelperServer {
	return &HelperServer{
		transport:      transport,
		allowedOrigins: DefaultAllowedOrigins,
		allowedHosts:   DefaultAllowedHosts,
		pollInterval:   usbPollInterval,
		onLog:          onLog,
	}
}

func (s *HelperServer) emitLog(sess *HelperSession, msg string) {
	ts := time.Now().Format("15:04:05")
	line := fmt.Sprintf("[%s] %s", ts, msg)
	if sess != nil {
		sess.Logs = append(sess.Logs, line)
		if len(sess.Logs) > maxLogLines {
			sess.Logs = sess.Logs[len(sess.Logs)-maxLogLines:]
		}
		sess.UpdatedAt = time.Now()
	}
	if s.onLog != nil {
		s.onLog(line)
	}
}

func randomHex(nBytes int) (string, error) {
	b := make([]byte, nBytes)
	if _, err := rand.Read(b); err != nil {
		return "", err
	}
	return hex.EncodeToString(b), nil
}

func wipeSessionLocked(sess *HelperSession) {
	if sess == nil {
		return
	}
	if sess.CancelCh != nil && !sess.cancelClosed {
		close(sess.CancelCh)
		sess.cancelClosed = true
	}
	for k, data := range sess.Parts {
		ZeroBytes(data)
		delete(sess.Parts, k)
	}
	sess.Parts = nil
}

func (s *HelperServer) Shutdown() {
	s.mu.Lock()
	defer s.mu.Unlock()
	wipeSessionLocked(s.session)
	s.session = nil
	if s.transport != nil {
		s.transport.Close()
	}
}

func (s *HelperServer) ReapExpired() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.session == nil {
		return
	}
	if s.session.State == "flashing" || s.session.State == "boot_jump" {
		return
	}
	if time.Since(s.session.UpdatedAt) > sessionIdleTTL {
		s.emitLog(s.session, "[RAM] Sesi kadaluwarsa — buffer firmware dihapus dari RAM.")
		wipeSessionLocked(s.session)
		s.session = nil
	}
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store, private")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func (s *HelperServer) checkHost(r *http.Request) bool {
	return s.allowedHosts[strings.ToLower(strings.TrimSpace(r.Host))]
}

func (s *HelperServer) applyCORS(w http.ResponseWriter, r *http.Request) (origin string, allowed bool) {
	origin = strings.TrimSpace(r.Header.Get("Origin"))
	if origin == "" {
		return "", false
	}
	if !s.allowedOrigins[origin] {
		return origin, false
	}
	w.Header().Set("Access-Control-Allow-Origin", origin)
	w.Header().Set("Vary", "Origin")
	w.Header().Set("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
	w.Header().Set("Access-Control-Allow-Headers", "Content-Type, X-Clova-Preset, X-Requested-With")
	w.Header().Set("Access-Control-Allow-Private-Network", "true")
	w.Header().Set("Access-Control-Max-Age", "600")
	return origin, true
}

func (s *HelperServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	// 1. Anti-DNS-rebinding: reject unexpected Host headers
	if !s.checkHost(r) {
		writeJSON(w, http.StatusForbidden, map[string]any{
			"ok":    false,
			"error": "HOST_FORBIDDEN",
		})
		return
	}

	origin, originAllowed := s.applyCORS(w, r)

	// 2. CORS + Private Network Access preflight
	if r.Method == http.MethodOptions {
		if !originAllowed {
			writeJSON(w, http.StatusForbidden, map[string]any{
				"ok":    false,
				"error": "ORIGIN_FORBIDDEN",
			})
			return
		}
		w.WriteHeader(http.StatusNoContent)
		return
	}

	// 3. Reject disallowed browser origins everywhere
	if origin != "" && !originAllowed {
		writeJSON(w, http.StatusForbidden, map[string]any{
			"ok":    false,
			"error": "ORIGIN_FORBIDDEN",
		})
		return
	}

	path := r.URL.Path

	if path == "/health" && r.Method == http.MethodGet {
		s.handleHealth(w, r)
		return
	}

	// 4. Everything under /v1/clova/ strictly requires allowed Origin + X-Clova-Preset: clova_on_plus
	if !strings.HasPrefix(path, "/v1/clova/") {
		writeJSON(w, http.StatusNotFound, map[string]any{
			"ok":    false,
			"error": "NOT_FOUND",
		})
		return
	}
	if !originAllowed {
		writeJSON(w, http.StatusForbidden, map[string]any{
			"ok":      false,
			"error":   "ORIGIN_REQUIRED",
			"message": "Akses hanya diizinkan dari halaman Web Flasher resmi Clova ON+.",
		})
		return
	}
	presetHdr := strings.TrimSpace(strings.ToLower(r.Header.Get("X-Clova-Preset")))
	if presetHdr != AllowedPresetID {
		writeJSON(w, http.StatusForbidden, map[string]any{
			"ok":      false,
			"error":   "PRESET_SCOPE_FORBIDDEN",
			"message": "Helper ini HANYA diizinkan untuk preset firmware Clova ON+ (clova_on_plus).",
		})
		return
	}

	switch {
	case path == "/v1/clova/session/start" && r.Method == http.MethodPost:
		s.handleSessionStart(w, r, origin)
	case strings.HasPrefix(path, "/v1/clova/session/"):
		s.routeSession(w, r, strings.TrimPrefix(path, "/v1/clova/session/"))
	default:
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "NOT_FOUND"})
	}
}

func (s *HelperServer) handleHealth(w http.ResponseWriter, r *http.Request) {
	probe := s.transport.Probe()

	s.mu.Lock()
	active := s.session != nil
	flashing := false
	state := ""
	ident := probe.IdentifyHex
	if s.session != nil {
		state = s.session.State
		flashing = (state == "flashing" || state == "boot_jump" || state == "usb_locked")
		if s.session.IdentifyHex != "" {
			ident = s.session.IdentifyHex
		}
	}
	s.mu.Unlock()

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":             true,
		"helper":         HelperName,
		"version":        HelperVersion,
		"preset_scope":   AllowedPresetID,
		"usb_vid_pid":    "1B8E:C003",
		"usb_state":      probe.State,
		"driver_service": probe.Service,
		"driver_hint":    probe.Hint,
		"identify_hex":   ident,
		"session_active": active,
		"flashing":       flashing,
		"session_state":  state,
	})
}

func (s *HelperServer) handleSessionStart(w http.ResponseWriter, r *http.Request, origin string) {
	type startReq struct {
		PresetID string        `json:"preset_id"`
		Manifest ClovaManifest `json:"manifest"`
	}
	var req startReq
	dec := json.NewDecoder(io.LimitReader(r.Body, 128*1024))
	if err := dec.Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{
			"ok":      false,
			"error":   "INVALID_JSON",
			"message": "Format JSON sesi tidak valid.",
		})
		return
	}
	if strings.TrimSpace(strings.ToLower(req.PresetID)) != AllowedPresetID {
		writeJSON(w, http.StatusForbidden, map[string]any{
			"ok":      false,
			"error":   "PRESET_SCOPE_FORBIDDEN",
			"message": "Hanya preset 'clova_on_plus' yang diizinkan pada helper ini.",
		})
		return
	}
	if err := ValidateClovaManifest(&req.Manifest); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{
			"ok":      false,
			"error":   "INVALID_MANIFEST",
			"message": err.Error(),
		})
		return
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	if s.session != nil && (s.session.State == "flashing" || s.session.State == "boot_jump" || s.session.State == "usb_locked") {
		writeJSON(w, http.StatusConflict, map[string]any{
			"ok":      false,
			"error":   "FLASH_IN_PROGRESS",
			"message": "Proses flash Clova ON+ sedang berjalan.",
		})
		return
	}
	if s.session != nil {
		wipeSessionLocked(s.session)
		s.session = nil
	}

	sid, err := randomHex(16)
	if err != nil {
		writeJSON(w, http.StatusInternalServerError, map[string]any{"ok": false, "error": "RAND_ERROR"})
		return
	}
	manifestCopy := req.Manifest
	now := time.Now()
	sess := &HelperSession{
		ID:         sid,
		Origin:     origin,
		Manifest:   &manifestCopy,
		Parts:      make(map[string][]byte, len(RequiredPartsOrder)),
		State:      "receiving",
		Phase:      "ram_upload",
		StageLabel: "Menerima paket firmware ke RAM helper",
		TotalBytes: manifestCopy.TotalBytes,
		CreatedAt:  now,
		UpdatedAt:  now,
		CancelCh:   make(chan struct{}),
	}
	s.session = sess
	s.emitLog(sess, fmt.Sprintf("[HELPER] Sesi baru dimulai (clova_on_plus %s, %.1f MB — hanya di RAM).", manifestCopy.Version, float64(manifestCopy.TotalBytes)/1048576.0))

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":           true,
		"session_id":   sid,
		"preset_scope": AllowedPresetID,
		"total_bytes":  manifestCopy.TotalBytes,
	})
}

func (s *HelperServer) routeSession(w http.ResponseWriter, r *http.Request, tail string) {
	parts := strings.Split(strings.Trim(tail, "/"), "/")
	if len(parts) < 2 {
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "NOT_FOUND"})
		return
	}
	sid := parts[0]
	action := parts[1]

	switch {
	case action == "part" && len(parts) == 3 && r.Method == http.MethodPost:
		s.handleUploadPart(w, r, sid, strings.ToLower(parts[2]))
	case action == "arm" && len(parts) == 2 && r.Method == http.MethodPost:
		s.handleArm(w, r, sid)
	case action == "status" && len(parts) == 2 && r.Method == http.MethodGet:
		s.handleStatus(w, r, sid)
	case action == "cancel" && len(parts) == 2 && (r.Method == http.MethodPost || r.Method == http.MethodDelete):
		s.handleCancel(w, r, sid)
	default:
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "NOT_FOUND"})
	}
}

func (s *HelperServer) handleUploadPart(w http.ResponseWriter, r *http.Request, sid string, partKey string) {
	label, maxCap, ok := partSpec(partKey)
	if !ok {
		writeJSON(w, http.StatusBadRequest, map[string]any{
			"ok":      false,
			"error":   "INVALID_PART",
			"message": "Bagian firmware tidak dikenal (hanya dtb, kernel, initrd, rootfs).",
		})
		return
	}

	s.mu.Lock()
	sess := s.session
	if sess == nil || sess.ID != sid {
		s.mu.Unlock()
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "SESSION_NOT_FOUND"})
		return
	}
	if sess.State != "receiving" {
		s.mu.Unlock()
		writeJSON(w, http.StatusConflict, map[string]any{"ok": false, "error": "SESSION_LOCKED"})
		return
	}
	rec := sess.Manifest.Parts[partKey]
	s.mu.Unlock()

	limit := int64(maxCap)
	if rec.SizeBytes < limit {
		limit = rec.SizeBytes
	}
	data, err := io.ReadAll(io.LimitReader(r.Body, limit+1))
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]any{"ok": false, "error": "READ_ERROR", "message": err.Error()})
		return
	}
	if err := ValidatePartBytes(partKey, rec, data); err != nil {
		ZeroBytes(data)
		writeJSON(w, http.StatusBadRequest, map[string]any{"ok": false, "error": "PART_VALIDATION_FAILED", "message": err.Error()})
		return
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	if s.session == nil || s.session.ID != sid || s.session.State != "receiving" {
		ZeroBytes(data)
		writeJSON(w, http.StatusConflict, map[string]any{"ok": false, "error": "SESSION_CHANGED"})
		return
	}
	if old, exists := s.session.Parts[partKey]; exists {
		ZeroBytes(old)
	}
	s.session.Parts[partKey] = data
	s.session.UpdatedAt = time.Now()
	s.emitLog(s.session, fmt.Sprintf("[RAM] %s terverifikasi SHA-256 (%.2f MB).", label, float64(len(data))/1048576.0))

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":          true,
		"part":        partKey,
		"size_bytes":  len(data),
		"parts_ready": len(s.session.Parts),
	})
}

func (s *HelperServer) handleArm(w http.ResponseWriter, r *http.Request, sid string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess := s.session
	if sess == nil || sess.ID != sid {
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "SESSION_NOT_FOUND"})
		return
	}
	for _, spec := range RequiredPartsOrder {
		if _, ok := sess.Parts[spec.Key]; !ok {
			writeJSON(w, http.StatusBadRequest, map[string]any{
				"ok":      false,
				"error":   "PARTS_INCOMPLETE",
				"message": fmt.Sprintf("Komponen '%s' belum dimuat ke RAM helper.", spec.Key),
			})
			return
		}
	}
	if sess.State == "flashing" || sess.State == "boot_jump" || sess.State == "done" {
		writeJSON(w, http.StatusOK, map[string]any{"ok": true, "state": sess.State})
		return
	}
	sess.State = "waiting_usb"
	sess.Phase = "waiting_usb"
	sess.StageLabel = "Menunggu Clova ON+ (1B8E:C003) — colok ulang USB"
	sess.LastError = ""
	if !sess.loopRunning {
		sess.loopRunning = true
		go s.runAutoFlashLoop(sess)
	}
	s.emitLog(sess, "[ARMED] Siaga WinUSB < 100 ms aktif! Silakan cabut-colok kabel USB/daya Clova ON+ sekarang.")

	writeJSON(w, http.StatusAccepted, map[string]any{
		"ok":    true,
		"state": sess.State,
	})
}

func (s *HelperServer) runAutoFlashLoop(sess *HelperSession) {
	defer func() {
		s.mu.Lock()
		sess.loopRunning = false
		s.mu.Unlock()
	}()

	lastDriverWarn := time.Time{}

	for {
		select {
		case <-sess.CancelCh:
			return
		default:
		}

		s.mu.Lock()
		if s.session != sess || sess.State == "cancelled" || sess.State == "done" {
			s.mu.Unlock()
			return
		}
		if time.Since(sess.UpdatedAt) > sessionIdleTTL {
			s.emitLog(sess, "[RAM] Timeout siaga 10 menit — buffer firmware dihapus dari RAM.")
			sess.State = "cancelled"
			wipeSessionLocked(sess)
			s.mu.Unlock()
			return
		}
		s.mu.Unlock()

		probe := s.transport.Probe()
		if probe.State == "driver_needed" || probe.State == "unsupported_os" {
			s.mu.Lock()
			if s.session == sess {
				sess.LastError = probe.Hint
				if time.Since(lastDriverWarn) > 4*time.Second {
					lastDriverWarn = time.Now()
					s.emitLog(sess, "[DRIVER] "+probe.Hint)
				}
			}
			s.mu.Unlock()
			time.Sleep(300 * time.Millisecond)
			continue
		}
		if probe.State != "present" {
			time.Sleep(s.pollInterval)
			continue
		}

		// Device present with WinUSB! Grab & Identify immediately before 2-3s U-Boot window closes!
		identHex, err := s.transport.OpenAndIdentify()
		if err != nil {
			s.mu.Lock()
			if s.session == sess {
				sess.LastError = err.Error()
				if time.Since(lastDriverWarn) > 2*time.Second {
					lastDriverWarn = time.Now()
					s.emitLog(sess, "[USB] Percobaan kunci 1B8E:C003 belum siap: "+err.Error())
				}
			}
			s.mu.Unlock()
			time.Sleep(120 * time.Millisecond)
			continue
		}

		s.mu.Lock()
		if s.session != sess || sess.State == "cancelled" {
			s.mu.Unlock()
			s.transport.Close()
			return
		}
		sess.State = "flashing"
		sess.Phase = "usb_upload"
		sess.IdentifyHex = identHex
		sess.LastError = ""
		sess.SentBytes = 0
		sess.StageLabel = "Clova ON+ terkunci — memulai transfer"
		manifest := sess.Manifest
		partsCopy := make(map[string][]byte, len(sess.Parts))
		for k, v := range sess.Parts {
			partsCopy[k] = v
		}
		s.emitLog(sess, "[USB] U-Boot AXG terkunci (1B8E:C003) • ID: "+identHex+" — langsung memulai flash!")
		s.mu.Unlock()

		flashErr := s.transport.FlashFullFactory(
			manifest,
			partsCopy,
			func(msg string) {
				s.mu.Lock()
				if s.session == sess {
					s.emitLog(sess, msg)
				}
				s.mu.Unlock()
			},
			func(ev FlashProgressEvent) {
				s.mu.Lock()
				if s.session == sess {
					if ev.Phase == "boot_jump" {
						sess.State = "boot_jump"
					}
					sess.Phase = ev.Phase
					sess.SentBytes = ev.SentBytes
					sess.TotalBytes = ev.TotalBytes
					sess.StageLabel = ev.StageLabel
					sess.UpdatedAt = time.Now()
				}
				s.mu.Unlock()
			},
		)

		s.transport.Close()

		s.mu.Lock()
		if s.session != sess {
			s.mu.Unlock()
			return
		}
		if flashErr == nil {
			sess.State = "done"
			sess.Phase = "nand_flash"
			sess.SentBytes = sess.TotalBytes
			sess.StageLabel = "Transfer selesai — Clova sedang menulis NAND & reboot"
			sess.LastError = ""
			s.emitLog(sess, "[OK] Transfer selesai & Auto-Flasher berjalan di Clova! Buffer RAM helper langsung dihapus.")
			// Immediately zero & free all firmware bytes from RAM
			for k, data := range sess.Parts {
				ZeroBytes(data)
				delete(sess.Parts, k)
			}
			sess.Parts = nil
			s.mu.Unlock()
			return
		}

		sess.retryCount++
		sess.State = "waiting_usb"
		sess.Phase = "waiting_usb"
		sess.SentBytes = 0
		sess.LastError = flashErr.Error()
		sess.StageLabel = "Transfer terputus — cabut-colok Clova untuk ulang otomatis"
		s.emitLog(sess, fmt.Sprintf("[ERR] Flash terputus (#%d): %s — siaga ulang otomatis aktif.", sess.retryCount, flashErr.Error()))
		s.mu.Unlock()

		// Brief pause so Windows PnP clears the broken handle before re-polling
		select {
		case <-sess.CancelCh:
			return
		case <-time.After(600 * time.Millisecond):
		}
	}
}

func (s *HelperServer) handleStatus(w http.ResponseWriter, r *http.Request, sid string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess := s.session
	if sess == nil || sess.ID != sid {
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "SESSION_NOT_FOUND"})
		return
	}
	pct := 0
	if sess.TotalBytes > 0 {
		pct = int((sess.SentBytes * 100) / sess.TotalBytes)
		if pct > 100 {
			pct = 100
		}
	}
	logsCopy := make([]string, len(sess.Logs))
	copy(logsCopy, sess.Logs)

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":           true,
		"session_id":   sess.ID,
		"preset_scope": AllowedPresetID,
		"state":        sess.State,
		"phase":        sess.Phase,
		"stage_label":  sess.StageLabel,
		"sent_bytes":   sess.SentBytes,
		"total_bytes":  sess.TotalBytes,
		"progress_pct": pct,
		"identify_hex": sess.IdentifyHex,
		"last_error":   sess.LastError,
		"retry_count":  sess.retryCount,
		"parts_ready":  len(sess.Parts),
		"logs":         logsCopy,
	})
}

func (s *HelperServer) handleCancel(w http.ResponseWriter, r *http.Request, sid string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess := s.session
	if sess == nil || sess.ID != sid {
		writeJSON(w, http.StatusNotFound, map[string]any{"ok": false, "error": "SESSION_NOT_FOUND"})
		return
	}
	if sess.State == "flashing" || sess.State == "boot_jump" {
		writeJSON(w, http.StatusConflict, map[string]any{
			"ok":      false,
			"error":   "FLASH_IN_PROGRESS",
			"message": "Tidak bisa membatalkan saat transfer USB sedang berjalan.",
		})
		return
	}
	sess.State = "cancelled"
	s.emitLog(sess, "[CANCEL] Sesi dibatalkan — buffer RAM dihapus.")
	wipeSessionLocked(sess)
	s.session = nil
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":    true,
		"state": "cancelled",
	})
}
