package handler

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"gateway-go/internal/config"
	"gateway-go/internal/hub"
)

func TestClovaHandlerAuthAndTenantIsolation(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	dh.Register(&hub.ConnectedDevice{
		MAC:     "C0:84:7D:00:C8:20",
		Chip:    "clova",
		OwnerID: 42,
	})
	dh.UpdateClovaStatus("C0:84:7D:00:C8:20", "192.168.1.9", "GEORGIA", "http://192.168.1.9/", "clova.local", "1.2.3")
	h := NewClovaHandler(cfg, dh)

	// 1. Missing key -> 401
	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=42", nil)
	h.HandleClovaStatus(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 without key, got %d", rec.Code)
	}

	// 2. Wrong owner -> empty list (strict tenant isolation)
	rec2 := httptest.NewRecorder()
	req2 := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=99", nil)
	req2.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaStatus(rec2, req2)
	if rec2.Code != http.StatusOK || !strings.Contains(rec2.Body.String(), `"count":0`) {
		t.Fatalf("expected count:0 for other owner, got %d %s", rec2.Code, rec2.Body.String())
	}

	// 3. Correct owner -> sees Clova IP & dashboard URL
	rec3 := httptest.NewRecorder()
	req3 := httptest.NewRequest(http.MethodGet, "/api/internal/clova/status?owner_id=42", nil)
	req3.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaStatus(rec3, req3)
	if rec3.Code != http.StatusOK || !strings.Contains(rec3.Body.String(), "192.168.1.9") {
		t.Fatalf("expected Clova status for owner 42, got %d %s", rec3.Code, rec3.Body.String())
	}

	// 4. Unconfirmed reset -> 400
	rec4 := httptest.NewRecorder()
	req4 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"reset_wifi","confirmed":false}`))
	req4.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec4, req4)
	if rec4.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for unconfirmed reset, got %d", rec4.Code)
	}

	// 5. Cross-owner reset -> 404
	rec5 := httptest.NewRecorder()
	req5 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":99,"action":"reset_wifi","confirmed":true}`))
	req5.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec5, req5)
	if rec5.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for cross-owner reset, got %d", rec5.Code)
	}

	// 6. Valid confirmed reset -> 200 & queued on device channel
	rec6 := httptest.NewRecorder()
	req6 := httptest.NewRequest(http.MethodPost, "/api/internal/clova/command", bytes.NewBufferString(`{"owner_id":42,"action":"reset_wifi","confirmed":true}`))
	req6.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaCommand(rec6, req6)
	if rec6.Code != http.StatusOK {
		t.Fatalf("expected 200 for valid reset, got %d %s", rec6.Code, rec6.Body.String())
	}
	dev, _ := dh.Get("C0:84:7D:00:C8:20")
	select {
	case msg := <-dev.CommandChannel():
		if !strings.Contains(string(msg), `"action":"reset_wifi"`) {
			t.Fatalf("unexpected command payload: %s", msg)
		}
	default:
		t.Fatal("expected reset_wifi command queued on device channel")
	}
}

func TestClovaClaimUnclaimedSafety(t *testing.T) {
	cfg := &config.Config{InternalAPIKey: "test-secret-key"}
	dh := hub.NewDeviceHub()
	h := NewClovaHandler(cfg, dh)

	// 1. Register two unclaimed Clova devices -> ambiguous (409)
	dh.Register(&hub.ConnectedDevice{MAC: "C0:84:7D:00:C8:20", Chip: "clova", OwnerID: 0})
	dh.Register(&hub.ConnectedDevice{MAC: "C0:84:7D:00:C8:21", Chip: "clova", OwnerID: 0})

	recAmb := httptest.NewRecorder()
	reqAmb := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":true}`))
	reqAmb.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recAmb, reqAmb)
	if recAmb.Code != http.StatusConflict || !strings.Contains(recAmb.Body.String(), "ambiguous") {
		t.Fatalf("expected 409 ambiguous with 2 unclaimed devices, got %d %s", recAmb.Code, recAmb.Body.String())
	}

	// Remove second device -> only 1 unclaimed left
	dh.Unregister("C0:84:7D:00:C8:21")

	// 2. Unconfirmed claim -> 400
	recNoConf := httptest.NewRecorder()
	reqNoConf := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":false}`))
	reqNoConf.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recNoConf, reqNoConf)
	if recNoConf.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for unconfirmed claim, got %d", recNoConf.Code)
	}

	// 3. Valid claim by owner 42 -> 200
	recOK := httptest.NewRecorder()
	reqOK := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":42,"confirmed":true}`))
	reqOK.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recOK, reqOK)
	if recOK.Code != http.StatusOK || !strings.Contains(recOK.Body.String(), "C0:84:7D:00:C8:20") {
		t.Fatalf("expected 200 claimed for owner 42, got %d %s", recOK.Code, recOK.Body.String())
	}

	// 4. Other owner cannot steal already-owned device -> 409
	recSteal := httptest.NewRecorder()
	reqSteal := httptest.NewRequest(http.MethodPost, "/api/internal/clova/claim", bytes.NewBufferString(`{"owner_id":99,"mac":"C0:84:7D:00:C8:20","confirmed":true}`))
	reqSteal.Header.Set("X-Internal-Key", "test-secret-key")
	h.HandleClovaClaim(recSteal, reqSteal)
	if recSteal.Code != http.StatusConflict || !strings.Contains(recSteal.Body.String(), "already_owned") {
		t.Fatalf("expected 409 already_owned for owner 99, got %d %s", recSteal.Code, recSteal.Body.String())
	}
}
