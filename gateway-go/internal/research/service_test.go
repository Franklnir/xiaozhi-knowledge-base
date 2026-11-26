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

func TestStreamAndCleanDocument_DeepScrapeMetaTags(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html")
		html := `<!DOCTYPE html>
<html>
<head>
	<meta name="citation_title" content="Autonomous Robot Navigation Using Edge AI">
	<meta name="citation_author" content="Dr. Budi Santoso">
	<meta name="citation_abstract" content="This paper presents a novel edge computing approach for autonomous drones.">
	<meta name="citation_pdf_url" content="https://example.com/robot.pdf">
	<meta name="citation_doi" content="10.1016/j.robot.2025.01">
</head>
<body>
	<article>
		<p>Detailed body content of the academic paper describing the full experiments and results.</p>
	</article>
</body>
</html>`
		_, _ = w.Write([]byte(html))
	}))
	defer server.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	req := DocumentFetchRequest{
		RequestID: "test-meta-001",
		URL:       server.URL,
		MaxBytes:  1024 * 1024,
		MaxChars:  5000,
	}

	res := StreamAndCleanDocument(ctx, server.Client(), req)
	if !res.Success {
		t.Fatalf("expected successful deep scrape, got error: %s", res.Error)
	}

	if res.Metadata["title"] != "Autonomous Robot Navigation Using Edge AI" {
		t.Errorf("expected title in metadata, got: %s", res.Metadata["title"])
	}
	if res.Metadata["author"] != "Dr. Budi Santoso" {
		t.Errorf("expected author in metadata, got: %s", res.Metadata["author"])
	}
	if res.Metadata["pdf_url"] != "https://example.com/robot.pdf" {
		t.Errorf("expected pdf_url in metadata, got: %s", res.Metadata["pdf_url"])
	}
	if res.Metadata["doi"] != "10.1016/j.robot.2025.01" {
		t.Errorf("expected doi in metadata, got: %s", res.Metadata["doi"])
	}
	if !strings.Contains(res.Content, "novel edge computing approach") {
		t.Errorf("expected content to include abstract, got: %s", res.Content)
	}
}

func TestFetchOpenAlex_Mock(t *testing.T) {
	mockServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{
			"results": [
				{
					"id": "https://openalex.org/W123",
					"title": "Quantum Computing Frontiers",
					"publication_year": 2025,
					"cited_by_count": 88,
					"doi": "https://doi.org/10.1038/s41586-025",
					"abstract_inverted_index": {
						"Quantum": [0],
						"computing": [1],
						"breakthroughs": [2]
					},
					"authorships": [{"author": {"display_name": "Prof. John Doe"}}],
					"primary_location": {
						"landing_page_url": "https://nature.com/articles/s41586-025",
						"pdf_url": "https://nature.com/articles/s41586-025.pdf",
						"source": {"display_name": "Nature"}
					},
					"open_access": {"is_oa": true, "oa_url": "https://nature.com/articles/s41586-025.pdf"}
				}
			]
		}`)
	}))
	defer mockServer.Close()

	papers, err := FetchOpenAlex(context.Background(), mockServer.Client(), mockServer.URL, "quantum", 5)
	if err != nil {
		t.Fatalf("unexpected error from FetchOpenAlex: %v", err)
	}
	if len(papers) != 1 {
		t.Fatalf("expected 1 paper, got %d", len(papers))
	}
	p := papers[0]
	if p.Title != "Quantum Computing Frontiers" {
		t.Errorf("expected title 'Quantum Computing Frontiers', got '%s'", p.Title)
	}
	if p.Source != "OpenAlex" {
		t.Errorf("expected source 'OpenAlex', got '%s'", p.Source)
	}
	if p.CitationCount != 88 {
		t.Errorf("expected citations 88, got %d", p.CitationCount)
	}
	if p.Abstract != "Quantum computing breakthroughs" {
		t.Errorf("expected reconstructed abstract 'Quantum computing breakthroughs', got '%s'", p.Abstract)
	}
	if p.PDFURL != "https://nature.com/articles/s41586-025.pdf" {
		t.Errorf("expected pdf url, got '%s'", p.PDFURL)
	}
}

func TestFetchDOAJ_Mock(t *testing.T) {
	mockServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{
			"results": [
				{
					"bibjson": {
						"title": "Machine Learning in Agriculture",
						"year": "2024",
						"journal": {"title": "Journal of Agro-Informatics"},
						"author": [{"name": "Siti Rahma"}],
						"abstract": "Smart farming application using deep learning models.",
						"identifier": [{"type": "doi", "id": "10.1234/agro.2024"}],
						"link": [{"type": "fulltext", "url": "https://journal.agro.id/article.pdf"}]
					}
				}
			]
		}`)
	}))
	defer mockServer.Close()

	papers, err := FetchDOAJ(context.Background(), mockServer.Client(), mockServer.URL, "agriculture", 5)
	if err != nil {
		t.Fatalf("unexpected error from FetchDOAJ: %v", err)
	}
	if len(papers) != 1 {
		t.Fatalf("expected 1 paper, got %d", len(papers))
	}
	p := papers[0]
	if p.Title != "Machine Learning in Agriculture" {
		t.Errorf("expected title 'Machine Learning in Agriculture', got '%s'", p.Title)
	}
	if p.Source != "DOAJ" {
		t.Errorf("expected source 'DOAJ', got '%s'", p.Source)
	}
	if p.Year != 2024 {
		t.Errorf("expected year 2024, got %d", p.Year)
	}
	if p.PDFURL != "https://journal.agro.id/article.pdf" {
		t.Errorf("expected PDF URL, got '%s'", p.PDFURL)
	}
}

func TestFetchPubMed_Mock(t *testing.T) {
	mockServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if strings.Contains(r.URL.Path, "esearch.fcgi") {
			fmt.Fprint(w, `{"esearchresult": {"idlist": ["12345678"]}}`)
		} else if strings.Contains(r.URL.Path, "esummary.fcgi") {
			fmt.Fprint(w, `{
				"result": {
					"uids": ["12345678"],
					"12345678": {
						"title": "Clinical Efficacy of Novel Vaccines.",
						"pubdate": "2025 Jan",
						"source": "The Lancet",
						"authors": [{"name": "Dr. Sarah Connor"}],
						"articleids": [
							{"idtype": "doi", "value": "10.1016/lancet.2025"},
							{"idtype": "pmc", "value": "PMC99999"}
						]
					}
				}
			}`)
		}
	}))
	defer mockServer.Close()

	papers, err := FetchPubMed(context.Background(), mockServer.Client(), mockServer.URL, "vaccine", 5)
	if err != nil {
		t.Fatalf("unexpected error from FetchPubMed: %v", err)
	}
	if len(papers) != 1 {
		t.Fatalf("expected 1 paper, got %d", len(papers))
	}
	p := papers[0]
	if p.Title != "Clinical Efficacy of Novel Vaccines" {
		t.Errorf("expected title stripped of trailing period, got '%s'", p.Title)
	}
	if p.Source != "PubMed" {
		t.Errorf("expected source 'PubMed', got '%s'", p.Source)
	}
	if p.Year != 2025 {
		t.Errorf("expected year 2025, got %d", p.Year)
	}
	if p.PDFURL != "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC99999/pdf/" {
		t.Errorf("expected PMC PDF URL, got '%s'", p.PDFURL)
	}
}

func TestFetchLiveNews_Mock(t *testing.T) {
	mockServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/xml")
		fmt.Fprint(w, `<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
	<channel>
		<title>Google News</title>
		<item>
			<title>Timnas Indonesia Raih Kemenangan Bersejarah</title>
			<link>https://news.google.com/articles/123</link>
			<pubDate>Thu, 26 Nov 2026 10:00:00 GMT</pubDate>
			<source url="https://kompas.com">Kompas</source>
		</item>
	</channel>
</rss>`)
	}))
	defer mockServer.Close()

	items, err := FetchLiveNews(context.Background(), mockServer.Client(), mockServer.URL, "timnas", 2)
	if err != nil {
		t.Fatalf("unexpected error from FetchLiveNews: %v", err)
	}
	if len(items) != 1 {
		t.Fatalf("expected 1 news item, got %d", len(items))
	}
	if items[0].Title != "Timnas Indonesia Raih Kemenangan Bersejarah" {
		t.Errorf("expected news title, got '%s'", items[0].Title)
	}
	if items[0].Source != "Kompas" {
		t.Errorf("expected source Kompas, got '%s'", items[0].Source)
	}
}

func TestFetchLiveWeather_Decode(t *testing.T) {
	desc1 := decodeWeatherCode(0)
	if !strings.Contains(desc1, "Cerah") {
		t.Errorf("expected Cerah for code 0, got %s", desc1)
	}

	desc2 := decodeWeatherCode(61)
	if !strings.Contains(desc2, "Hujan") {
		t.Errorf("expected Hujan for code 61, got %s", desc2)
	}

	desc3 := decodeWeatherCode(95)
	if !strings.Contains(desc3, "Badai Petir") {
		t.Errorf("expected Badai Petir for code 95, got %s", desc3)
	}
}
