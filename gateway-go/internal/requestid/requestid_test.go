package requestid

import (
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
)

func TestMiddlewareKeepsSafeIDAndReplacesUnsafeID(t *testing.T) {
	seen := ""
	next := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		seen = r.Header.Get("X-Request-ID")
		w.WriteHeader(http.StatusForbidden)
	})
	for _, input := range []string{"trace-123", "", "bad\nlog", strings.Repeat("a", 65)} {
		req := httptest.NewRequest(http.MethodGet, "/missing", nil)
		if input != "" {
			req.Header.Set("X-Request-ID", input)
		}
		response := httptest.NewRecorder()
		Middleware(next).ServeHTTP(response, req)
		got := response.Header().Get("X-Request-ID")
		if got == "" || got != seen || response.Code != http.StatusForbidden {
			t.Fatalf("request %q: response ID %q, handler ID %q, status %d", input, got, seen, response.Code)
		}
		if input == "trace-123" && got != input {
			t.Fatalf("valid caller ID was replaced: %q", got)
		}
		if input != "trace-123" && !regexp.MustCompile(`^req-[0-9a-f]{32}$`).MatchString(got) {
			t.Fatalf("unsafe caller ID was not replaced: %q", got)
		}
	}
}
