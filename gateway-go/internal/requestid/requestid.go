package requestid

import (
	"crypto/rand"
	"encoding/hex"
	"log"
	"net/http"
)

// Valid limits caller supplied IDs before they reach response headers or logs.
func Valid(id string) bool {
	if len(id) == 0 || len(id) > 64 {
		return false
	}
	for i := 0; i < len(id); i++ {
		c := id[i]
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') {
			continue
		}
		if i > 0 && (c == '-' || c == '_' || c == '.' || c == ':') {
			continue
		}
		return false
	}
	return true
}

func New() string {
	var random [16]byte
	_, _ = rand.Read(random[:])
	return "req-" + hex.EncodeToString(random[:])
}

func Middleware(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id := r.Header.Get("X-Request-ID")
		if !Valid(id) {
			id = New()
			r.Header.Set("X-Request-ID", id)
		}
		w.Header().Set("X-Request-ID", id)
		log.Printf("[%s] HTTP %s %s", id, r.Method, r.URL.Path)
		next.ServeHTTP(w, r)
	})
}
