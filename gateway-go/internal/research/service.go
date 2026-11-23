package research

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"log"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

var titleNormRegex = regexp.MustCompile(`[^a-z0-9]`)

// Service handles concurrent research operations.
type Service struct {
	httpClient *http.Client
}

// NewService creates a new research service instance with optimized connection pooling.
func NewService() *Service {
	tr := &http.Transport{
		MaxIdleConns:        100,
		MaxIdleConnsPerHost: 20,
		IdleConnTimeout:     90 * time.Second,
		DisableCompression: false,
	}
	return &Service{
		httpClient: &http.Client{
			Transport: tr,
			Timeout:   DefaultTimeoutSec,
		},
	}
}

// GenerateRequestID creates a traceable request identifier.
func GenerateRequestID(prefix string) string {
	var b [8]byte
	_, _ = rand.Read(b[:])
	if prefix == "" {
		prefix = "res"
	}
	return fmt.Sprintf("%s-%s", prefix, hex.EncodeToString(b[:]))
}

// FetchAcademicResearch performs concurrent fan-out research across CrossRef, arXiv, and Wikipedia.
func (s *Service) FetchAcademicResearch(ctx context.Context, req ResearchRequest) ResearchResponse {
	start := time.Now()

	reqID := req.RequestID
	if reqID == "" {
		reqID = GenerateRequestID("res")
	}
	req.RequestID = reqID

	maxResults := req.MaxResults
	if maxResults <= 0 {
		maxResults = 5
	}

	cleanQuery := strings.TrimSpace(req.Query)
	if cleanQuery == "" {
		return ResearchResponse{
			Success:   false,
			RequestID: reqID,
			Query:     req.Query,
			Message:   "query cannot be empty",
		}
	}

	log.Printf("[RESEARCH][%s] Starting parallel academic search for '%s' (max=%d)", reqID, cleanQuery, maxResults)

	// Ensure overall timeout context
	researchCtx, cancel := context.WithTimeout(ctx, DefaultTimeoutSec)
	defer cancel()

	var (
		wg         sync.WaitGroup
		mu         sync.Mutex
		allPapers  []PaperItem
		webSources []WebSourceItem
	)

	// 1. Goroutine: CrossRef Search (Primary, high reliability)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		papers, err := FetchCrossRef(researchCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] CrossRef notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		mu.Lock()
		allPapers = append(allPapers, papers...)
		mu.Unlock()
		log.Printf("[RESEARCH][%s] CrossRef returned %d papers (%dms)", reqID, len(papers), elapsed)
	}()

	// 2. Goroutine: arXiv Search (Secondary, preprints)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		papers, err := FetchArxiv(researchCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] arXiv notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		mu.Lock()
		allPapers = append(allPapers, papers...)
		mu.Unlock()
		log.Printf("[RESEARCH][%s] arXiv returned %d papers (%dms)", reqID, len(papers), elapsed)
	}()

	// 3. Goroutine: Wikipedia OpenSearch (Encyclopedic reference)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		sources, err := FetchWikipedia(researchCtx, s.httpClient, "", cleanQuery, maxResults, req.Language)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] Wikipedia notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		mu.Lock()
		webSources = append(webSources, sources...)
		mu.Unlock()
		log.Printf("[RESEARCH][%s] Wikipedia returned %d sources (%dms)", reqID, len(sources), elapsed)
	}()

	wg.Wait()

	// Deduplicate papers by normalized title
	seenTitles := make(map[string]bool)
	var dedupedPapers []PaperItem

	for _, p := range allPapers {
		norm := titleNormRegex.ReplaceAllString(strings.ToLower(p.Title), "")
		if norm == "" || seenTitles[norm] {
			continue
		}
		seenTitles[norm] = true
		dedupedPapers = append(dedupedPapers, p)
	}

	// Sort papers: open-access PDF availability first, then citation count descending
	sort.SliceStable(dedupedPapers, func(i, j int) bool {
		hasPDFi := dedupedPapers[i].PDFURL != ""
		hasPDFj := dedupedPapers[j].PDFURL != ""
		if hasPDFi != hasPDFj {
			return hasPDFi
		}
		return dedupedPapers[i].CitationCount > dedupedPapers[j].CitationCount
	})

	if len(dedupedPapers) > maxResults {
		dedupedPapers = dedupedPapers[:maxResults]
	}

	// Optional: Fetch PDF / content preview for the top paper if requested
	if req.FetchPDF && len(dedupedPapers) > 0 {
		for i := 0; i < len(dedupedPapers) && i < 2; i++ {
			targetURL := dedupedPapers[i].PDFURL
			if targetURL == "" {
				targetURL = dedupedPapers[i].URL
			}
			if targetURL != "" {
				docRes := StreamAndCleanDocument(researchCtx, s.httpClient, DocumentFetchRequest{
					RequestID: reqID,
					URL:       targetURL,
					MaxBytes:  DefaultMaxPDFBytes,
					MaxChars:  2000, // Short preview for paper item
				})
				if docRes.Success && docRes.Content != "" {
					dedupedPapers[i].ContentPreview = docRes.Content
				}
			}
		}
	}

	totalLatency := time.Since(start).Milliseconds()
	log.Printf("[RESEARCH][%s] Completed in %dms. Returning %d papers and %d web sources.",
		reqID, totalLatency, len(dedupedPapers), len(webSources))

	return ResearchResponse{
		Success:    len(dedupedPapers) > 0 || len(webSources) > 0,
		RequestID:  reqID,
		Query:      cleanQuery,
		TotalFound: len(dedupedPapers) + len(webSources),
		LatencyMS:  totalLatency,
		Papers:     dedupedPapers,
		WebSources: webSources,
	}
}

// FetchDocument streams and parses a single document or PDF safely.
func (s *Service) FetchDocument(ctx context.Context, req DocumentFetchRequest) DocumentFetchResponse {
	if req.RequestID == "" {
		req.RequestID = GenerateRequestID("doc")
	}
	log.Printf("[RESEARCH][%s] Streaming document from %s (limit: %d bytes)", req.RequestID, req.URL, req.MaxBytes)
	return StreamAndCleanDocument(ctx, s.httpClient, req)
}
