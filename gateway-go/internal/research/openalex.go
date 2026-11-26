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

type openAlexResponse struct {
	Results []struct {
		ID                    string                 `json:"id"`
		DOI                   string                 `json:"doi"`
		Title                 string                 `json:"title"`
		DisplayName           string                 `json:"display_name"`
		PublicationYear       int                    `json:"publication_year"`
		CitedByCount          int                    `json:"cited_by_count"`
		AbstractInvertedIndex map[string][]int       `json:"abstract_inverted_index"`
		Authorships           []struct {
			Author struct {
				DisplayName string `json:"display_name"`
			} `json:"author"`
		} `json:"authorships"`
		PrimaryLocation struct {
			LandingPageURL string `json:"landing_page_url"`
			PDFURL         string `json:"pdf_url"`
			Source         struct {
				DisplayName string `json:"display_name"`
			} `json:"source"`
		} `json:"primary_location"`
		OpenAccess struct {
			IsOA  bool   `json:"is_oa"`
			OAURL string `json:"oa_url"`
		} `json:"open_access"`
	} `json:"results"`
}

// FetchOpenAlex queries OpenAlex API for scholarly works with citation count and open access info.
func FetchOpenAlex(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]PaperItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://api.openalex.org"
	}

	endpoint := fmt.Sprintf("%s/works?search=%s&per-page=%d",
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
		return nil, fmt.Errorf("openalex returned status %d", resp.StatusCode)
	}

	var data openAlexResponse
	if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
		return nil, err
	}

	var papers []PaperItem
	for _, res := range data.Results {
		title := strings.TrimSpace(res.Title)
		if title == "" {
			title = strings.TrimSpace(res.DisplayName)
		}
		if title == "" {
			continue
		}

		var authors []string
		for _, a := range res.Authorships {
			name := strings.TrimSpace(a.Author.DisplayName)
			if name != "" {
				authors = append(authors, name)
			}
		}

		abstract := reconstructAbstract(res.AbstractInvertedIndex)

		// Prioritize open access PDF or primary location PDF
		pdfURL := res.OpenAccess.OAURL
		if pdfURL == "" {
			pdfURL = res.PrimaryLocation.PDFURL
		}

		paperURL := res.DOI
		if paperURL == "" {
			paperURL = res.PrimaryLocation.LandingPageURL
		}
		if paperURL == "" {
			paperURL = res.ID
		}

		journal := strings.TrimSpace(res.PrimaryLocation.Source.DisplayName)

		papers = append(papers, PaperItem{
			Title:         title,
			Authors:       authors,
			Year:          res.PublicationYear,
			Abstract:      abstract,
			URL:           paperURL,
			PDFURL:        pdfURL,
			Source:        "OpenAlex",
			CitationCount: res.CitedByCount,
			DOI:           res.DOI,
			Journal:       journal,
		})
	}

	return papers, nil
}

// reconstructAbstract converts OpenAlex's inverted index into coherent plaintext abstract.
func reconstructAbstract(invertedIndex map[string][]int) string {
	if len(invertedIndex) == 0 {
		return ""
	}

	maxPos := -1
	for _, positions := range invertedIndex {
		for _, pos := range positions {
			if pos > maxPos && pos < 4000 {
				maxPos = pos
			}
		}
	}

	if maxPos < 0 {
		return ""
	}

	words := make([]string, maxPos+1)
	for word, positions := range invertedIndex {
		for _, pos := range positions {
			if pos <= maxPos {
				words[pos] = word
			}
		}
	}

	return strings.TrimSpace(strings.Join(words, " "))
}
