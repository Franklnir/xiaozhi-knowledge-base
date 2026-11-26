package research

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"
	"unicode"
)

var (
	scriptRegex  = regexp.MustCompile(`(?is)<script.*?</script>|<style.*?</style>|<noscript.*?</noscript>|<header.*?</header>|<footer.*?</footer>|<nav.*?</nav>`)
	metaRegex    = regexp.MustCompile(`(?i)<meta\s+[^>]*?(?:name|property)=["']([^"']+)["'][^>]*?content=["']([^"']*)["'][^>]*>|<meta\s+[^>]*?content=["']([^"']*)["'][^>]*?(?:name|property)=["']([^"']+)["'][^>]*>`)
	articleRegex = regexp.MustCompile(`(?is)<(?:article|main)[^>]*>(.*?)</(?:article|main)>`)
	spaceRegex   = regexp.MustCompile(`\s+`)
)

// StreamAndCleanDocument safely downloads a document up to maxBytes (7MB) and extracts text up to maxChars (18000).
func StreamAndCleanDocument(ctx context.Context, client *http.Client, req DocumentFetchRequest) DocumentFetchResponse {
	start := time.Now()

	maxBytes := req.MaxBytes
	if maxBytes <= 0 {
		maxBytes = DefaultMaxPDFBytes
	}
	maxChars := req.MaxChars
	if maxChars <= 0 {
		maxChars = DefaultMaxChars
	}

	res := DocumentFetchResponse{
		RequestID: req.RequestID,
		URL:       req.URL,
		Metadata:  make(map[string]string),
	}

	if client == nil {
		client = &http.Client{Timeout: 15 * time.Second}
	}

	httpReq, err := http.NewRequestWithContext(ctx, http.MethodGet, req.URL, nil)
	if err != nil {
		res.Success = false
		res.Error = fmt.Sprintf("invalid request: %v", err)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}

	httpReq.Header.Set("User-Agent", UserAgentResearch)
	httpReq.Header.Set("Accept", "text/html,application/xhtml+xml,application/xml,text/plain,application/pdf;q=0.9,*/*;q=0.8")

	resp, err := client.Do(httpReq)
	if err != nil {
		res.Success = false
		res.Error = fmt.Sprintf("network error: %v", err)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		res.Success = false
		res.Error = fmt.Sprintf("http status %d", resp.StatusCode)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}

	// 1. Check Content-Length header upfront
	if resp.ContentLength > maxBytes {
		res.Success = false
		res.Error = fmt.Sprintf("file size (%d bytes) exceeds maximum limit of %d bytes (7 MB)", resp.ContentLength, maxBytes)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}

	// 2. Read with io.LimitReader to protect memory (read maxBytes + 1 to detect overflow)
	limitReader := io.LimitReader(resp.Body, maxBytes+1)
	buf, err := io.ReadAll(limitReader)
	if err != nil && err != io.EOF {
		res.Success = false
		res.Error = fmt.Sprintf("read error: %v", err)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}

	bytesRead := int64(len(buf))
	if bytesRead > maxBytes {
		res.Success = false
		res.BytesRead = maxBytes
		res.Error = fmt.Sprintf("payload stream exceeded limit of %d bytes (7 MB)", maxBytes)
		res.DurationMS = time.Since(start).Milliseconds()
		return res
	}
	res.BytesRead = bytesRead

	// 3. Extract and clean content based on content type
	contentType := strings.ToLower(resp.Header.Get("Content-Type"))
	rawStr := ""

	if strings.Contains(contentType, "pdf") || strings.HasSuffix(strings.ToLower(req.URL), ".pdf") {
		// Printable text extraction from PDF buffer
		rawStr = extractPrintableText(buf)
	} else if strings.Contains(contentType, "html") {
		htmlContent := string(buf)

		// Deep scrape: extract citation and OpenGraph meta tags
		metaMatches := metaRegex.FindAllStringSubmatch(htmlContent, -1)
		for _, m := range metaMatches {
			k, v := "", ""
			if m[1] != "" {
				k = strings.ToLower(strings.TrimSpace(m[1]))
				v = strings.TrimSpace(m[2])
			} else if m[4] != "" {
				k = strings.ToLower(strings.TrimSpace(m[4]))
				v = strings.TrimSpace(m[3])
			}
			if k != "" && v != "" {
				switch k {
				case "citation_title", "og:title":
					if res.Metadata["title"] == "" {
						res.Metadata["title"] = v
					}
				case "citation_pdf_url":
					res.Metadata["pdf_url"] = v
				case "citation_abstract", "dc.description", "og:description", "description":
					if res.Metadata["abstract"] == "" || len(v) > len(res.Metadata["abstract"]) {
						res.Metadata["abstract"] = v
					}
				case "citation_doi", "dc.identifier":
					if res.Metadata["doi"] == "" {
						res.Metadata["doi"] = v
					}
				case "citation_author":
					if res.Metadata["author"] == "" {
						res.Metadata["author"] = v
					}
				}
			}
		}

		// Strip scripts, nav, header, footer
		noScript := scriptRegex.ReplaceAllString(htmlContent, " ")

		// If article/main tags exist, prioritize them for cleaner content
		if artMatch := articleRegex.FindStringSubmatch(noScript); len(artMatch) > 1 && len(artMatch[1]) > 100 {
			rawStr = stripHTML(artMatch[1])
		} else {
			rawStr = stripHTML(noScript)
		}

		// Prepend extracted abstract/summary if available and informative
		if res.Metadata["abstract"] != "" && !strings.Contains(rawStr, res.Metadata["abstract"][:min(len(res.Metadata["abstract"]), 50)]) {
			rawStr = fmt.Sprintf("[Intisari/Abstrak]: %s\n\n%s", res.Metadata["abstract"], rawStr)
		}
	} else {
		rawStr = string(buf)
	}

	cleaned := spaceRegex.ReplaceAllString(rawStr, " ")
	cleaned = strings.TrimSpace(cleaned)

	runes := []rune(cleaned)
	if len(runes) > maxChars {
		res.Content = string(runes[:maxChars])
		res.Truncated = true
	} else {
		res.Content = cleaned
		res.Truncated = false
	}

	res.Success = true
	res.DurationMS = time.Since(start).Milliseconds()
	return res
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}

func extractPrintableText(data []byte) string {
	var sb strings.Builder
	for _, b := range data {
		if b >= 32 && b <= 126 || b == '\n' || b == '\t' || b == '\r' {
			sb.WriteByte(b)
		} else if unicode.IsPrint(rune(b)) {
			sb.WriteRune(rune(b))
		}
	}
	return sb.String()
}
