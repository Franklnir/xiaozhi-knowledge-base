package research

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// FetchWikipedia queries the Wikipedia OpenSearch API for reference material.
func FetchWikipedia(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int, language string) ([]WebSourceItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 8 * time.Second}
	}

	langs := []string{"id", "en"}
	if language == "id" || language == "en" {
		langs = []string{language}
	}

	var allSources []WebSourceItem
	seenURLs := make(map[string]bool)

	for _, lang := range langs {
		endpoint := fmt.Sprintf("https://%s.wikipedia.org/w/api.php?action=opensearch&search=%s&limit=%d&namespace=0&format=json",
			lang, url.QueryEscape(query), maxResults)
		if baseURL != "" {
			endpoint = fmt.Sprintf("%s?lang=%s&search=%s&limit=%d", strings.TrimSuffix(baseURL, "/"), lang, url.QueryEscape(query), maxResults)
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
		if err != nil {
			continue
		}
		req.Header.Set("User-Agent", UserAgentResearch)

		resp, err := client.Do(req)
		if err != nil {
			continue
		}

		if resp.StatusCode != http.StatusOK {
			resp.Body.Close()
			continue
		}

		var raw []json.RawMessage
		err = json.NewDecoder(resp.Body).Decode(&raw)
		resp.Body.Close()
		if err != nil || len(raw) < 4 {
			continue
		}

		var titles []string
		var snippets []string
		var urls []string

		_ = json.Unmarshal(raw[1], &titles)
		_ = json.Unmarshal(raw[2], &snippets)
		_ = json.Unmarshal(raw[3], &urls)

		count := len(titles)
		if len(urls) < count {
			count = len(urls)
		}

		for i := 0; i < count; i++ {
			u := urls[i]
			if u == "" || seenURLs[u] {
				continue
			}
			seenURLs[u] = true

			snip := ""
			if i < len(snippets) {
				snip = strings.TrimSpace(snippets[i])
			}

			allSources = append(allSources, WebSourceItem{
				Title:   strings.TrimSpace(titles[i]),
				Snippet: snip,
				URL:     u,
				Source:  fmt.Sprintf("Wikipedia (%s)", strings.ToUpper(lang)),
			})

			if len(allSources) >= maxResults*2 {
				break
			}
		}
	}

	return allSources, nil
}
