package research

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

var tagRegex = regexp.MustCompile(`<[^>]*>`)

func stripHTML(input string) string {
	cleaned := tagRegex.ReplaceAllString(input, "")
	return strings.TrimSpace(cleaned)
}

type crossrefResponse struct {
	Message struct {
		Items []struct {
			Title  []string `json:"title"`
			Author []struct {
				Given  string `json:"given"`
				Family string `json:"family"`
			} `json:"author"`
			Created struct {
				DateParts [][]int `json:"date-parts"`
			} `json:"created"`
			Abstract            string `json:"abstract"`
			URL                 string `json:"URL"`
			IsReferencedByCount int    `json:"is-referenced-by-count"`
			Link                []struct {
				URL         string `json:"URL"`
				ContentType string `json:"content-type"`
			} `json:"link"`
		} `json:"items"`
	} `json:"message"`
}

// FetchCrossRef queries the CrossRef REST API for academic papers.
func FetchCrossRef(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]PaperItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://api.crossref.org"
	}

	endpoint := fmt.Sprintf("%s/works?query=%s&rows=%d",
		strings.TrimSuffix(baseURL, "/"), url.QueryEscape(query), maxResults)

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}

	req.Header.Set("User-Agent", UserAgentResearch)
	req.Header.Set("Accept", "application/json")

	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("crossref returned status %d", resp.StatusCode)
	}

	var data crossrefResponse
	if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
		return nil, err
	}

	var papers []PaperItem
	for _, item := range data.Message.Items {
		title := ""
		if len(item.Title) > 0 {
			title = strings.TrimSpace(item.Title[0])
		}
		if title == "" {
			continue
		}

		var authors []string
		for _, a := range item.Author {
			name := strings.TrimSpace(a.Given + " " + a.Family)
			if name != "" {
				authors = append(authors, name)
			}
		}

		year := 0
		if len(item.Created.DateParts) > 0 && len(item.Created.DateParts[0]) > 0 {
			year = item.Created.DateParts[0][0]
		}

		pdfURL := ""
		for _, link := range item.Link {
			if strings.Contains(strings.ToLower(link.ContentType), "pdf") || strings.HasSuffix(strings.ToLower(link.URL), ".pdf") {
				pdfURL = link.URL
				break
			}
		}

		abstract := stripHTML(item.Abstract)

		papers = append(papers, PaperItem{
			Title:         title,
			Authors:       authors,
			Year:          year,
			Abstract:      abstract,
			URL:           item.URL,
			PDFURL:        pdfURL,
			Source:        "CrossRef",
			CitationCount: item.IsReferencedByCount,
		})
	}

	return papers, nil
}
