package research

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

type doajResponse struct {
	Results []struct {
		BibJSON struct {
			Title   string `json:"title"`
			Year    string `json:"year"`
			Journal struct {
				Title string `json:"title"`
			} `json:"journal"`
			Author []struct {
				Name string `json:"name"`
			} `json:"author"`
			Abstract   string `json:"abstract"`
			Identifier []struct {
				Type string `json:"type"`
				ID   string `json:"id"`
			} `json:"identifier"`
			Link []struct {
				Type string `json:"type"`
				URL  string `json:"url"`
			} `json:"link"`
		} `json:"bibjson"`
	} `json:"results"`
}

// FetchDOAJ searches the Directory of Open Access Journals for peer-reviewed OA articles.
func FetchDOAJ(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]PaperItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://doaj.org/api/v2/search/articles"
	}

	endpoint := fmt.Sprintf("%s/%s?pageSize=%d",
		strings.TrimSuffix(baseURL, "/"), url.PathEscape(query), maxResults)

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
		return nil, fmt.Errorf("doaj returned status %d", resp.StatusCode)
	}

	var data doajResponse
	if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
		return nil, err
	}

	var papers []PaperItem
	for _, res := range data.Results {
		bib := res.BibJSON
		title := strings.TrimSpace(bib.Title)
		if title == "" {
			continue
		}

		var authors []string
		for _, a := range bib.Author {
			name := strings.TrimSpace(a.Name)
			if name != "" {
				authors = append(authors, name)
			}
		}

		year, _ := strconv.Atoi(strings.TrimSpace(bib.Year))

		doi := ""
		for _, id := range bib.Identifier {
			if strings.EqualFold(id.Type, "doi") {
				doi = id.ID
				break
			}
		}

		pdfURL := ""
		paperURL := ""
		for _, link := range bib.Link {
			u := strings.TrimSpace(link.URL)
			if u == "" {
				continue
			}
			if strings.EqualFold(link.Type, "fulltext") || strings.HasSuffix(strings.ToLower(u), ".pdf") {
				pdfURL = u
			}
			if paperURL == "" {
				paperURL = u
			}
		}
		if paperURL == "" && doi != "" {
			paperURL = "https://doi.org/" + doi
		}

		papers = append(papers, PaperItem{
			Title:    title,
			Authors:  authors,
			Year:     year,
			Abstract: strings.TrimSpace(bib.Abstract),
			URL:      paperURL,
			PDFURL:   pdfURL,
			Source:   "DOAJ",
			DOI:      doi,
			Journal:  strings.TrimSpace(bib.Journal.Title),
		})
	}

	return papers, nil
}
