package research

import "time"

// PaperItem represents an academic paper from CrossRef, arXiv, OpenAlex, DOAJ, PubMed, or Semantic Scholar.
type PaperItem struct {
	Title          string   `json:"title"`
	Authors        []string `json:"authors"`
	Year           int      `json:"year"`
	Abstract       string   `json:"abstract"`
	URL            string   `json:"url"`
	PDFURL         string   `json:"pdf_url"`
	Source         string   `json:"source"`
	CitationCount  int      `json:"citation_count"`
	ContentPreview string   `json:"content_preview,omitempty"`
	DOI            string   `json:"doi,omitempty"`
	Journal        string   `json:"journal,omitempty"`
}

// WebSourceItem represents an encyclopedic, news, or web source (Wikipedia / Google News).
type WebSourceItem struct {
	Title   string `json:"title"`
	Snippet string `json:"snippet"`
	URL     string `json:"url"`
	Source  string `json:"source"`
	PubDate string `json:"pub_date,omitempty"`
}

// WeatherResponse represents real-time weather information from Open-Meteo.
type WeatherResponse struct {
	Success     bool    `json:"success"`
	City        string  `json:"city"`
	Country     string  `json:"country,omitempty"`
	Temperature float64 `json:"temperature"`
	Windspeed   float64 `json:"windspeed"`
	WeatherDesc string  `json:"weather_desc"`
	IsDay       bool    `json:"is_day"`
	Message     string  `json:"message,omitempty"`
}

// LiveInfoRequest payload for real-time news and weather.
type LiveInfoRequest struct {
	RequestID string `json:"request_id"`
	Query     string `json:"query"`
	Type      string `json:"type,omitempty"` // "all", "news", "weather"
	City      string `json:"city,omitempty"`
}

// LiveInfoResponse is returned for general web news and weather queries.
type LiveInfoResponse struct {
	Success   bool             `json:"success"`
	RequestID string           `json:"request_id"`
	Query     string           `json:"query"`
	LatencyMS int64            `json:"latency_ms"`
	News      []WebSourceItem  `json:"news,omitempty"`
	Weather   *WeatherResponse `json:"weather,omitempty"`
	Message   string           `json:"message,omitempty"`
}

// ResearchRequest is the payload received from Python or external callers.
type ResearchRequest struct {
	RequestID  string `json:"request_id"`
	Query      string `json:"query"`
	MaxResults int    `json:"max_results"`
	FetchPDF   bool   `json:"fetch_pdf"`
	DeepScrape bool   `json:"deep_scrape"`
	Language   string `json:"language"` // e.g. "id", "en", or ""
}

// ResearchResponse is the structured response returned to Python.
type ResearchResponse struct {
	Success      bool            `json:"success"`
	RequestID    string          `json:"request_id"`
	Query        string          `json:"query"`
	TotalFound   int             `json:"total_found"`
	LatencyMS    int64           `json:"latency_ms"`
	Papers       []PaperItem     `json:"papers"`
	WebSources   []WebSourceItem `json:"web_sources"`
	FallbackUsed bool            `json:"fallback_used,omitempty"`
	Message      string          `json:"message,omitempty"`
}

// DocumentFetchRequest holds parameters for downloading and reading a document.
type DocumentFetchRequest struct {
	RequestID string `json:"request_id"`
	URL       string `json:"url"`
	MaxBytes  int64  `json:"max_bytes"` // Default: 7MB (7340032 bytes)
	MaxChars  int    `json:"max_chars"` // Default: 18000
}

// DocumentFetchResponse returns the safely streamed and truncated content.
type DocumentFetchResponse struct {
	Success    bool              `json:"success"`
	RequestID  string            `json:"request_id"`
	URL        string            `json:"url"`
	BytesRead  int64             `json:"bytes_read"`
	Truncated  bool              `json:"truncated"`
	Content    string            `json:"content"`
	Metadata   map[string]string `json:"metadata,omitempty"`
	Error      string            `json:"error,omitempty"`
	DurationMS int64             `json:"duration_ms"`
}

const (
	DefaultMaxPDFBytes = 7 * 1024 * 1024 // 7 MB
	DefaultMaxChars    = 18000
	DefaultTimeoutSec  = 15 * time.Second
	UserAgentResearch  = "XiaoZhi-Research/2.0 (research-gateway@xiaozhiscig.biz.id)"
)
