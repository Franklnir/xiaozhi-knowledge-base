package research

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var yearRegex = regexp.MustCompile(`\b(19\d\d|20\d\d)\b`)

type pubMedSearchResponse struct {
	ESearchResult struct {
		IDList []string `json:"idlist"`
	} `json:"esearchresult"`
}

type pubMedSummaryResponse struct {
	Result map[string]json.RawMessage `json:"result"`
}

type pubMedDoc struct {
	Title   string `json:"title"`
	PubDate string `json:"pubdate"`
	Source  string `json:"source"`
	Authors []struct {
		Name string `json:"name"`
	} `json:"authors"`
	ArticleIDs []struct {
		IDType string `json:"idtype"`
		Value  string `json:"value"`
	} `json:"articleids"`
}

// FetchPubMed queries NCBI PubMed E-utilities for biomedical and health sciences research.
func FetchPubMed(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]PaperItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
	}

	// 1. ESearch to get PubMed IDs
	searchEndpoint := fmt.Sprintf("%s/esearch.fcgi?db=pubmed&term=%s&retmode=json&retmax=%d",
		strings.TrimSuffix(baseURL, "/"), url.QueryEscape(query), maxResults)

	reqSearch, err := http.NewRequestWithContext(ctx, http.MethodGet, searchEndpoint, nil)
	if err != nil {
		return nil, err
	}
	reqSearch.Header.Set("User-Agent", UserAgentResearch)

	respSearch, err := client.Do(reqSearch)
	if err != nil {
		return nil, err
	}
	defer respSearch.Body.Close()

	if respSearch.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("pubmed esearch returned status %d", respSearch.StatusCode)
	}

	var searchData pubMedSearchResponse
	if err := json.NewDecoder(respSearch.Body).Decode(&searchData); err != nil {
		return nil, err
	}

	idList := searchData.ESearchResult.IDList
	if len(idList) == 0 {
		return nil, nil
	}

	// 2. ESummary to get document metadata
	idsParam := strings.Join(idList, ",")
	summaryEndpoint := fmt.Sprintf("%s/esummary.fcgi?db=pubmed&id=%s&retmode=json",
		strings.TrimSuffix(baseURL, "/"), idsParam)

	reqSummary, err := http.NewRequestWithContext(ctx, http.MethodGet, summaryEndpoint, nil)
	if err != nil {
		return nil, err
	}
	reqSummary.Header.Set("User-Agent", UserAgentResearch)

	respSummary, err := client.Do(reqSummary)
	if err != nil {
		return nil, err
	}
	defer respSummary.Body.Close()

	if respSummary.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("pubmed esummary returned status %d", respSummary.StatusCode)
	}

	var summaryData pubMedSummaryResponse
	if err := json.NewDecoder(respSummary.Body).Decode(&summaryData); err != nil {
		return nil, err
	}

	var papers []PaperItem
	for _, pmid := range idList {
		rawDoc, exists := summaryData.Result[pmid]
		if !exists {
			continue
		}

		var doc pubMedDoc
		if err := json.Unmarshal(rawDoc, &doc); err != nil {
			continue
		}

		title := strings.TrimSpace(doc.Title)
		title = strings.TrimSuffix(title, ".")
		if title == "" {
			continue
		}

		var authors []string
		for _, a := range doc.Authors {
			name := strings.TrimSpace(a.Name)
			if name != "" {
				authors = append(authors, name)
			}
		}

		year := 0
		if m := yearRegex.FindString(doc.PubDate); m != "" {
			year, _ = strconv.Atoi(m)
		}

		doi := ""
		pdfURL := ""
		for _, aid := range doc.ArticleIDs {
			if strings.EqualFold(aid.IDType, "doi") {
				doi = aid.Value
			}
			if strings.EqualFold(aid.IDType, "pmc") {
				pdfURL = fmt.Sprintf("https://www.ncbi.nlm.nih.gov/pmc/articles/%s/pdf/", aid.Value)
			}
		}

		paperURL := fmt.Sprintf("https://pubmed.ncbi.nlm.nih.gov/%s/", pmid)

		papers = append(papers, PaperItem{
			Title:    title,
			Authors:  authors,
			Year:     year,
			Abstract: fmt.Sprintf("PMID: %s. Publikasi terindeks di NCBI PubMed/MEDLINE. Jurnal: %s.", pmid, doc.Source),
			URL:      paperURL,
			PDFURL:   pdfURL,
			Source:   "PubMed",
			DOI:      doi,
			Journal:  strings.TrimSpace(doc.Source),
		})
	}

	return papers, nil
}
