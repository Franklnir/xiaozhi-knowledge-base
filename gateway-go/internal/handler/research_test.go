package handler

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"gateway-go/internal/config"
	"gateway-go/internal/research"
)

func TestResearchHandler_RequestIDTracking(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: ""}
	svc := research.NewService()
	h := NewResearchHandler(cfg, svc)

	// The transport ID must win when a caller supplies conflicting IDs.
	body := []byte(`{"request_id":"res-custom-999","query":"artificial intelligence","max_results":2}`)
	req := httptest.NewRequest(http.MethodPost, "/api/internal/research/fetch", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Request-ID", "gateway-transport-123")
	w := httptest.NewRecorder()

	h.HandleFetchResearch(w, req)

	resp := w.Result()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 OK, got %d", resp.StatusCode)
	}

	headerReqID := resp.Header.Get("X-Request-ID")
	if headerReqID != "gateway-transport-123" {
		t.Errorf("expected transport request ID, got '%s'", headerReqID)
	}

	var jsonRes research.ResearchResponse
	if err := json.NewDecoder(resp.Body).Decode(&jsonRes); err != nil {
		t.Fatalf("failed to decode response: %v", err)
	}

	if jsonRes.RequestID != headerReqID {
		t.Errorf("expected response request_id '%s', got '%s'", headerReqID, jsonRes.RequestID)
	}
}

func TestResearchHandler_GeneratedRequestID(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: ""}
	svc := research.NewService()
	h := NewResearchHandler(cfg, svc)

	// Test 2: Caller does NOT send request_id, handler should generate one
	body := []byte(`{"query":"quantum physics","max_results":1}`)
	req := httptest.NewRequest(http.MethodPost, "/api/internal/research/fetch", bytes.NewReader(body))
	req.Header.Set("Content-Type", "application/json")
	w := httptest.NewRecorder()

	h.HandleFetchResearch(w, req)

	resp := w.Result()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 OK, got %d", resp.StatusCode)
	}

	headerReqID := resp.Header.Get("X-Request-ID")
	if !strings.HasPrefix(headerReqID, "res-") {
		t.Errorf("expected generated X-Request-ID with 'res-' prefix, got '%s'", headerReqID)
	}

	var jsonRes research.ResearchResponse
	if err := json.NewDecoder(resp.Body).Decode(&jsonRes); err != nil {
		t.Fatalf("failed to decode response: %v", err)
	}

	if jsonRes.RequestID != headerReqID {
		t.Errorf("expected JSON request_id (%s) to match header (%s)", jsonRes.RequestID, headerReqID)
	}
}
