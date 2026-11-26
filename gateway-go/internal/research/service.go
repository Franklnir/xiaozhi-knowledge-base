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

var (
	titleNormRegex = regexp.MustCompile(`[^a-z0-9]`)
	noiseWordRegex = regexp.MustCompile(`(?i)\b(apakah|bagaimana|mengapa|kenapa|apa|itu|yang|dan|di|dari|pada|untuk|dengan|dalam|the|and|of|in|to|a|an|is|for|on)\b`)
)

// Service handles concurrent research operations.
type Service struct {
	httpClient *http.Client
}

// NewService creates a new research service instance with optimized connection pooling.
func NewService() *Service {
	tr := &http.Transport{
		MaxIdleConns:        150,
		MaxIdleConnsPerHost: 30,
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

// FetchAcademicResearch performs concurrent fan-out research across CrossRef, arXiv, OpenAlex, DOAJ, PubMed, and Wikipedia.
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

	log.Printf("[RESEARCH][%s] Starting 6-way parallel fan-out academic search for '%s' (max=%d)", reqID, cleanQuery, maxResults)

	researchCtx, cancel := context.WithTimeout(ctx, DefaultTimeoutSec)
	defer cancel()

	var (
		wg         sync.WaitGroup
		mu         sync.Mutex
		allPapers  []PaperItem
		webSources []WebSourceItem
	)

	// Helper to safely collect papers
	addPapers := func(papers []PaperItem, source string, elapsed int64) {
		if len(papers) == 0 {
			return
		}
		mu.Lock()
		allPapers = append(allPapers, papers...)
		mu.Unlock()
		log.Printf("[RESEARCH][%s] %s returned %d papers (%dms)", reqID, source, len(papers), elapsed)
	}

	// 1. Goroutine: CrossRef (Global publisher index)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 6*time.Second)
		defer subCancel()
		papers, err := FetchCrossRef(subCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] CrossRef notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		addPapers(papers, "CrossRef", elapsed)
	}()

	// 2. Goroutine: arXiv (Physics, CS, Math, AI preprints - fast 4s timeout)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 4*time.Second)
		defer subCancel()
		papers, err := FetchArxiv(subCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] arXiv notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		addPapers(papers, "arXiv", elapsed)
	}()

	// 3. Goroutine: OpenAlex (100M+ international research papers & citation graphs)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 5*time.Second)
		defer subCancel()
		papers, err := FetchOpenAlex(subCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] OpenAlex notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		addPapers(papers, "OpenAlex", elapsed)
	}()

	// 4. Goroutine: DOAJ (Directory of Open Access Journals)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 5*time.Second)
		defer subCancel()
		papers, err := FetchDOAJ(subCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] DOAJ notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		addPapers(papers, "DOAJ", elapsed)
	}()

	// 5. Goroutine: PubMed / NCBI (Health, medicine, biology)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 5*time.Second)
		defer subCancel()
		papers, err := FetchPubMed(subCtx, s.httpClient, "", cleanQuery, maxResults)
		elapsed := time.Since(t0).Milliseconds()
		if err != nil {
			log.Printf("[RESEARCH][%s] PubMed notice: %v (%dms)", reqID, err, elapsed)
			return
		}
		addPapers(papers, "PubMed", elapsed)
	}()

	// 6. Goroutine: Wikipedia OpenSearch (Encyclopedic reference)
	wg.Add(1)
	go func() {
		defer wg.Done()
		t0 := time.Now()
		subCtx, subCancel := context.WithTimeout(researchCtx, 5*time.Second)
		defer subCancel()
		sources, err := FetchWikipedia(subCtx, s.httpClient, "", cleanQuery, maxResults, req.Language)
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

	fallbackUsed := false

	// --- INTELLIGENT INTENT FALLBACK ---
	// If 0 papers found, attempt intent relaxation fallback
	if len(allPapers) == 0 {
		relaxedQuery := noiseWordRegex.ReplaceAllString(cleanQuery, " ")
		relaxedQuery = strings.TrimSpace(spaceRegex.ReplaceAllString(relaxedQuery, " "))

		if relaxedQuery != "" && relaxedQuery != cleanQuery {
			log.Printf("[RESEARCH][%s] Primary search 0 papers. Initiating relaxed intent search: '%s'", reqID, relaxedQuery)
			fallbackUsed = true

			var fbWg sync.WaitGroup
			fbWg.Add(2)

			// Try OpenAlex with relaxed query
			go func() {
				defer fbWg.Done()
				t0 := time.Now()
				papers, err := FetchOpenAlex(researchCtx, s.httpClient, "", relaxedQuery, maxResults)
				if err == nil && len(papers) > 0 {
					addPapers(papers, "OpenAlex-Fallback", time.Since(t0).Milliseconds())
				}
			}()

			// Try Wikipedia with relaxed query
			go func() {
				defer fbWg.Done()
				t0 := time.Now()
				sources, err := FetchWikipedia(researchCtx, s.httpClient, "", relaxedQuery, maxResults, req.Language)
				if err == nil && len(sources) > 0 {
					mu.Lock()
					webSources = append(webSources, sources...)
					mu.Unlock()
					log.Printf("[RESEARCH][%s] Wikipedia-Fallback returned %d sources (%dms)", reqID, len(sources), time.Since(t0).Milliseconds())
				}
			}()

			fbWg.Wait()
		}
	}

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

	// Sort papers: Open-Access PDF availability first, then citation count descending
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

	// Deep Scraping & Preview: Extract citation preview for top papers if requested
	if (req.FetchPDF || req.DeepScrape) && len(dedupedPapers) > 0 {
		for i := 0; i < len(dedupedPapers) && i < 2; i++ {
			if dedupedPapers[i].ContentPreview != "" {
				continue
			}
			targetURL := dedupedPapers[i].PDFURL
			if targetURL == "" {
				targetURL = dedupedPapers[i].URL
			}
			if targetURL != "" && strings.HasPrefix(targetURL, "http") {
				docRes := StreamAndCleanDocument(researchCtx, s.httpClient, DocumentFetchRequest{
					RequestID: reqID,
					URL:       targetURL,
					MaxBytes:  DefaultMaxPDFBytes,
					MaxChars:  2500, // Short preview for research card
				})
				if docRes.Success && docRes.Content != "" {
					dedupedPapers[i].ContentPreview = docRes.Content
					// Enrich abstract if missing
					if dedupedPapers[i].Abstract == "" && docRes.Metadata["abstract"] != "" {
						dedupedPapers[i].Abstract = docRes.Metadata["abstract"]
					}
				}
			}
		}
	}

	totalLatency := time.Since(start).Milliseconds()
	log.Printf("[RESEARCH][%s] Fan-out complete in %dms. Returning %d papers and %d web sources (fallback=%v).",
		reqID, totalLatency, len(dedupedPapers), len(webSources), fallbackUsed)

	return ResearchResponse{
		Success:      len(dedupedPapers) > 0 || len(webSources) > 0,
		RequestID:    reqID,
		Query:        cleanQuery,
		TotalFound:   len(dedupedPapers) + len(webSources),
		LatencyMS:    totalLatency,
		Papers:       dedupedPapers,
		WebSources:   webSources,
		FallbackUsed: fallbackUsed,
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

// FetchLiveInfo retrieves breaking news and real-time weather concurrently.
func (s *Service) FetchLiveInfo(ctx context.Context, req LiveInfoRequest) LiveInfoResponse {
	start := time.Now()
	reqID := req.RequestID
	if reqID == "" {
		reqID = GenerateRequestID("live")
	}

	cleanQuery := strings.TrimSpace(req.Query)
	infoCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()

	res := LiveInfoResponse{
		RequestID: reqID,
		Query:     cleanQuery,
	}

	var (
		wg      sync.WaitGroup
		mu      sync.Mutex
		news    []WebSourceItem
		weather *WeatherResponse
	)

	// Fetch weather if city is specified or query mentions cuaca / suhu
	needWeather := req.City != "" || strings.Contains(strings.ToLower(cleanQuery), "cuaca") || strings.Contains(strings.ToLower(cleanQuery), "suhu")
	targetCity := req.City
	if targetCity == "" && needWeather {
		parts := strings.Fields(cleanQuery)
		for i, p := range parts {
			if (strings.EqualFold(p, "cuaca") || strings.EqualFold(p, "suhu") || strings.EqualFold(p, "di")) && i+1 < len(parts) {
				next := strings.Trim(parts[i+1], "?.,")
				if !strings.EqualFold(next, "di") && len(next) > 2 {
					targetCity = next
					break
				}
			}
		}
		if targetCity == "" {
			targetCity = "Jakarta"
		}
	}

	if needWeather && targetCity != "" {
		wg.Add(1)
		go func() {
			defer wg.Done()
			w, err := FetchLiveWeather(infoCtx, s.httpClient, targetCity)
			if err == nil && w != nil {
				mu.Lock()
				weather = w
				mu.Unlock()
			}
		}()
	}

	// Fetch live news (Google News RSS)
	wg.Add(1)
	go func() {
		defer wg.Done()
		newsQuery := cleanQuery
		if newsQuery == "" && targetCity != "" {
			newsQuery = targetCity
		}
		if newsQuery != "" {
			items, err := FetchLiveNews(infoCtx, s.httpClient, "", newsQuery, 5)
			if err == nil && len(items) > 0 {
				mu.Lock()
				news = items
				mu.Unlock()
			}
		}
	}()

	wg.Wait()

	res.News = news
	res.Weather = weather
	res.Success = len(news) > 0 || (weather != nil && weather.Success)
	res.LatencyMS = time.Since(start).Milliseconds()

	log.Printf("[LIVE-INFO][%s] Complete in %dms. Returning %d news items, weather=%v",
		reqID, res.LatencyMS, len(news), weather != nil)

	return res
}
