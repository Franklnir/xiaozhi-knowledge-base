package handler

import (
	"encoding/json"
	"net/http"
	"strings"

	"gateway-go/internal/config"
	"gateway-go/internal/requestid"
	"gateway-go/internal/research"
)

type ResearchHandler struct {
	cfg             *config.Config
	researchService *research.Service
}

func NewResearchHandler(cfg *config.Config, researchService *research.Service) *ResearchHandler {
	return &ResearchHandler{
		cfg:             cfg,
		researchService: researchService,
	}
}

func (h *ResearchHandler) checkInternalAuth(r *http.Request) bool {
	if h.cfg.InternalAPIKey == "" {
		return true
	}
	key := r.Header.Get("X-Internal-Key")
	if key == "" {
		key = r.Header.Get("X-Gateway-Key")
	}
	if key == "" {
		auth := r.Header.Get("Authorization")
		if strings.HasPrefix(auth, "Bearer ") {
			key = strings.TrimPrefix(auth, "Bearer ")
		}
	}
	return key == h.cfg.InternalAPIKey
}

// HandleFetchResearch handles concurrent academic and web research requests.
// POST /api/internal/research/fetch
func (h *ResearchHandler) HandleFetchResearch(w http.ResponseWriter, r *http.Request) {
	if !h.checkInternalAuth(r) {
		http.Error(w, `{"error":"unauthorized"}`, http.StatusUnauthorized)
		return
	}

	var req research.ResearchRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"success": false,
			"error":   "invalid request body: " + err.Error(),
		})
		return
	}

	// Prefer the transport ID so gateway logs and research results share one trace.
	reqID := r.Header.Get("X-Request-ID")
	if !requestid.Valid(reqID) {
		reqID = req.RequestID
	}
	if !requestid.Valid(reqID) {
		reqID = research.GenerateRequestID("res")
	}
	req.RequestID = reqID

	res := h.researchService.FetchAcademicResearch(r.Context(), req)

	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-Request-ID", reqID)
	_ = json.NewEncoder(w).Encode(res)
}

// HandleFetchDocument streams and safely extracts text from a document or PDF (max 7MB).
// POST /api/internal/research/fetch-document
func (h *ResearchHandler) HandleFetchDocument(w http.ResponseWriter, r *http.Request) {
	if !h.checkInternalAuth(r) {
		http.Error(w, `{"error":"unauthorized"}`, http.StatusUnauthorized)
		return
	}

	var req research.DocumentFetchRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"success": false,
			"error":   "invalid request body: " + err.Error(),
		})
		return
	}

	reqID := r.Header.Get("X-Request-ID")
	if !requestid.Valid(reqID) {
		reqID = req.RequestID
	}
	if !requestid.Valid(reqID) {
		reqID = research.GenerateRequestID("doc")
	}
	req.RequestID = reqID

	res := h.researchService.FetchDocument(r.Context(), req)

	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-Request-ID", reqID)
	_ = json.NewEncoder(w).Encode(res)
}

// HandleLiveInfo handles breaking news and real-time weather requests.
// POST /api/internal/research/live-info
func (h *ResearchHandler) HandleLiveInfo(w http.ResponseWriter, r *http.Request) {
	if !h.checkInternalAuth(r) {
		http.Error(w, `{"error":"unauthorized"}`, http.StatusUnauthorized)
		return
	}

	var req research.LiveInfoRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]interface{}{
			"success": false,
			"error":   "invalid request body: " + err.Error(),
		})
		return
	}

	reqID := r.Header.Get("X-Request-ID")
	if !requestid.Valid(reqID) {
		reqID = req.RequestID
	}
	if !requestid.Valid(reqID) {
		reqID = research.GenerateRequestID("live")
	}
	req.RequestID = reqID

	res := h.researchService.FetchLiveInfo(r.Context(), req)

	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("X-Request-ID", reqID)
	_ = json.NewEncoder(w).Encode(res)
}
