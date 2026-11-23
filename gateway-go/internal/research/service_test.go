package research

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestGenerateRequestID(t *testing.T) {
	id1 := GenerateRequestID("res")
	id2 := GenerateRequestID("res")

	if !strings.HasPrefix(id1, "res-") {
		t.Errorf("expected prefix 'res-', got %s", id1)
	}
	if id1 == id2 {
		t.Errorf("expected unique IDs, got duplicate: %s", id1)
	}
}

func TestStreamAndCleanDocument_SizeLimitProtection(t *testing.T) {
	// 1. Mock server that sends 8 MB of data (exceeding 7 MB limit)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/plain")
		chunk := strings.Repeat("A", 1024*1024) // 1 MB
		for i := 0; i < 8; i++ {
			_, _ = w.Write([]byte(chunk))
		}
	}))
	defer server.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	req := DocumentFetchRequest{
		RequestID: "test-req-001",
		URL:       server.URL,
		MaxBytes:  7 * 1024 * 1024, // 7 MB
		MaxChars:  18000,
	}

	res := StreamAndCleanDocument(ctx, server.Client(), req)

	if res.Success {
		t.Fatalf("expected request to fail due to 7 MB size limit, but it succeeded")
	}
	if !strings.Contains(res.Error, "exceeded limit") && !strings.Contains(res.Error, "exceeds maximum limit") {
		t.Errorf("expected size limit error message, got: %s", res.Error)
	}
	if res.RequestID != "test-req-001" {
		t.Errorf("expected RequestID 'test-req-001', got '%s'", res.RequestID)
	}
}

func TestStreamAndCleanDocument_ValidExtractionAndCharLimit(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html")
		html := `<html><head><script>alert('bad');</script></head><body><h1>Scientific Article</h1><p>` +
			strings.Repeat("Penelitian AI dan IoT. ", 1500) +
			`</p></body></html>`
		_, _ = w.Write([]byte(html))
	}))
	defer server.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	req := DocumentFetchRequest{
		RequestID: "test-req-002",
		URL:       server.URL,
		MaxBytes:  7 * 1024 * 1024,
		MaxChars:  500, // Limit to 500 characters
	}

	res := StreamAndCleanDocument(ctx, server.Client(), req)

	if !res.Success {
		t.Fatalf("expected successful extraction, got error: %s", res.Error)
	}
	if strings.Contains(res.Content, "script") || strings.Contains(res.Content, "alert") {
		t.Errorf("expected script tags to be stripped, got: %s", res.Content)
	}
	if len([]rune(res.Content)) > 500 {
		t.Errorf("expected content length <= 500, got %d", len([]rune(res.Content)))
	}
	if !res.Truncated {
		t.Errorf("expected Truncated=true when input > maxChars")
	}
	if res.RequestID != "test-req-002" {
		t.Errorf("expected RequestID 'test-req-002', got '%s'", res.RequestID)
	}
}

func TestFetchAcademicResearch_MockFanOut(t *testing.T) {
	// Mock CrossRef
	mockCrossRef := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{
			"message": {
				"items": [
					{
						"title": ["Deep Learning in Robotics"],
						"author": [{"given": "Alice", "family": "Smith"}],
						"created": {"date-parts": [[2024, 1, 1]]},
						"URL": "https://doi.org/10.1234/robotics",
						"is-referenced-by-count": 42,
						"link": [{"URL": "https://doi.org/10.1234/robotics.pdf", "content-type": "application/pdf"}]
					}
				]
			}
		}`)
	}))
	defer mockCrossRef.Close()

	// Direct test of FetchCrossRef using mock server
	papers, err := FetchCrossRef(context.Background(), mockCrossRef.Client(), mockCrossRef.URL, "robotics", 5)
	if err != nil {
		t.Fatalf("unexpected error from FetchCrossRef: %v", err)
	}
	if len(papers) != 1 {
		t.Fatalf("expected 1 paper, got %d", len(papers))
	}
	if papers[0].Title != "Deep Learning in Robotics" {
		t.Errorf("expected title 'Deep Learning in Robotics', got '%s'", papers[0].Title)
	}
	if papers[0].CitationCount != 42 {
		t.Errorf("expected citation count 42, got %d", papers[0].CitationCount)
	}
	if papers[0].PDFURL != "https://doi.org/10.1234/robotics.pdf" {
		t.Errorf("expected pdf url, got '%s'", papers[0].PDFURL)
	}
}
