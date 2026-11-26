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

type rssResponse struct {
	XMLName xml.Name `xml:"rss"`
	Channel struct {
		Items []struct {
			Title   string `xml:"title"`
			Link    string `xml:"link"`
			PubDate string `xml:"pubDate"`
			Source  struct {
				Text string `xml:",chardata"`
				URL  string `xml:"url,attr"`
			} `xml:"source"`
		} `xml:"item"`
	} `xml:"channel"`
}

// FetchLiveNews queries Google News RSS for real-time news headlines and events.
func FetchLiveNews(ctx context.Context, client *http.Client, baseURL string, query string, maxResults int) ([]WebSourceItem, error) {
	if client == nil {
		client = &http.Client{Timeout: 8 * time.Second}
	}
	if baseURL == "" {
		baseURL = "https://news.google.com/rss/search"
	}

	endpoint := fmt.Sprintf("%s?q=%s&hl=id&gl=ID&ceid=ID:id",
		strings.TrimSuffix(baseURL, "/"), url.QueryEscape(query))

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

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("google news rss returned status %d", resp.StatusCode)
	}

	var data rssResponse
	if err := xml.NewDecoder(resp.Body).Decode(&data); err != nil {
		return nil, err
	}

	var items []WebSourceItem
	for _, item := range data.Channel.Items {
		title := strings.TrimSpace(item.Title)
		if title == "" || strings.EqualFold(title, "Google Berita") || strings.EqualFold(title, "Google News") {
			continue
		}

		sourceName := strings.TrimSpace(item.Source.Text)
		if sourceName == "" {
			sourceName = "Google News"
		}

		items = append(items, WebSourceItem{
			Title:   title,
			Snippet: fmt.Sprintf("Berita Terkini (%s). Diterbitkan: %s.", sourceName, item.PubDate),
			URL:     strings.TrimSpace(item.Link),
			Source:  sourceName,
			PubDate: strings.TrimSpace(item.PubDate),
		})

		if maxResults > 0 && len(items) >= maxResults {
			break
		}
	}

	return items, nil
}
