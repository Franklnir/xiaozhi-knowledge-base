package research

import (
	"context"
	"encoding/xml"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type arxivFeed struct {
	XMLName xml.Name     `xml:"feed"`
	Entries []arxivEntry `xml:"entry"`
}

type arxivEntry struct {
	Title     string        `xml:"title"`
	Summary   string        `xml:"summary"`
	Published string        `xml:"published"`
	Authors   []arxivAuthor `xml:"author"`
	Links     []arxivLink   `xml:"link"`
}

type arxivAuthor struct {
	Name string `xml:"name"`
}

type arxivLink struct {
	Title string `xml:"title,attr"`
	Rel   string `xml:"rel,attr"`
	Type  string `xml:"type,attr"`
	Href  string `xml:"href,attr"`
}

// FetchArxiv queries the arXiv API via HTTPS for open-access papers.
func FetchArxiv(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]PaperItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://export.arxiv.org"
	}

	endpoint := fmt.Sprintf("%s/api/query?search_query=all:%s&start=0&max_results=%d",
		strings.TrimSuffix(baseURL, "/"), url.QueryEscape(query), maxResults)

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}

	req.Header.Set("User-Agent", UserAgentResearch)

	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusTooManyRequests {
		return nil, fmt.Errorf("arxiv rate limit 429")
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("arxiv returned status %d", resp.StatusCode)
	}

	var feed arxivFeed
	if err := xml.NewDecoder(resp.Body).Decode(&feed); err != nil {
		return nil, err
	}

	var papers []PaperItem
	for _, entry := range feed.Entries {
		title := strings.TrimSpace(strings.ReplaceAll(entry.Title, "\n", " "))
		if title == "" {
			continue
		}

		var authors []string
		for _, a := range entry.Authors {
			name := strings.TrimSpace(a.Name)
			if name != "" {
				authors = append(authors, name)
			}
		}

		year := 0
		if len(entry.Published) >= 4 {
			fmt.Sscanf(entry.Published[:4], "%d", &year)
		}

		docURL := ""
		pdfURL := ""
		for _, l := range entry.Links {
			href := strings.Replace(l.Href, "http://", "https://", 1)
			if l.Title == "pdf" || l.Type == "application/pdf" {
				pdfURL = href
			} else if l.Rel == "alternate" || strings.Contains(href, "/abs/") {
				docURL = href
			}
		}

		if pdfURL == "" && docURL != "" && strings.Contains(docURL, "/abs/") {
			pdfURL = strings.Replace(docURL, "/abs/", "/pdf/", 1) + ".pdf"
		}

		summary := strings.TrimSpace(strings.ReplaceAll(entry.Summary, "\n", " "))

		papers = append(papers, PaperItem{
			Title:         title,
			Authors:       authors,
			Year:          year,
			Abstract:      summary,
			URL:           docURL,
			PDFURL:        pdfURL,
			Source:        "arXiv",
			CitationCount: 0,
		})
	}

	return papers, nil
}
