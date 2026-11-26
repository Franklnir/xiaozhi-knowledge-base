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

type geoResponse struct {
	Results []struct {
		Name      string  `json:"name"`
		Country   string  `json:"country"`
		Latitude  float64 `json:"latitude"`
		Longitude float64 `json:"longitude"`
	} `json:"results"`
}

type meteoResponse struct {
	CurrentWeather struct {
		Temperature float64 `json:"temperature"`
		Windspeed   float64 `json:"windspeed"`
		WeatherCode int     `json:"weathercode"`
		IsDay       int     `json:"is_day"`
	} `json:"current_weather"`
}

func decodeWeatherCode(code int) string {
	switch code {
	case 0:
		return "Cerah / Langit Bersih"
	case 1, 2:
		return "Cerah Berawan"
	case 3:
		return "Berawan Mendung"
	case 45, 48:
		return "Berkabut"
	case 51, 53, 55:
		return "Gerimis Ringan"
	case 61, 63:
		return "Hujan Sedang"
	case 65:
		return "Hujan Lebat"
	case 80, 81, 82:
		return "Hujan Deras / Disertai Angin"
	case 95, 96, 99:
		return "Badai Petir / Kilat"
	default:
		return "Kondisi Berawan Normal"
	}
}

// FetchLiveWeather geocodes the city name and retrieves current weather conditions via Open-Meteo.
func FetchLiveWeather(ctx context.Context, client *http.Client, city string) (*WeatherResponse, error) {
	if client == nil {
		client = &http.Client{Timeout: 8 * time.Second}
	}

	cleanCity := strings.TrimSpace(city)
	if cleanCity == "" {
		cleanCity = "Jakarta"
	}

	// 1. Geocode city name to Latitude and Longitude
	geoEndpoint := fmt.Sprintf("https://geocoding-api.open-meteo.com/v1/search?name=%s&count=1&format=json",
		url.QueryEscape(cleanCity))

	reqGeo, err := http.NewRequestWithContext(ctx, http.MethodGet, geoEndpoint, nil)
	if err != nil {
		return nil, err
	}
	reqGeo.Header.Set("User-Agent", UserAgentResearch)

	respGeo, err := client.Do(reqGeo)
	if err != nil {
		return nil, err
	}
	defer respGeo.Body.Close()

	if respGeo.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("geocoding returned status %d", respGeo.StatusCode)
	}

	var geoData geoResponse
	if err := json.NewDecoder(respGeo.Body).Decode(&geoData); err != nil {
		return nil, err
	}

	if len(geoData.Results) == 0 {
		return &WeatherResponse{
			Success: false,
			City:    cleanCity,
			Message: fmt.Sprintf("Kota '%s' tidak ditemukan dalam peta geocoding.", cleanCity),
		}, nil
	}

	target := geoData.Results[0]

	// 2. Query Current Weather for coordinates
	weatherEndpoint := fmt.Sprintf("https://api.open-meteo.com/v1/forecast?latitude=%.4f&longitude=%.4f&current_weather=true",
		target.Latitude, target.Longitude)

	reqWeather, err := http.NewRequestWithContext(ctx, http.MethodGet, weatherEndpoint, nil)
	if err != nil {
		return nil, err
	}
	reqWeather.Header.Set("User-Agent", UserAgentResearch)

	respWeather, err := client.Do(reqWeather)
	if err != nil {
		return nil, err
	}
	defer respWeather.Body.Close()

	if respWeather.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("open-meteo weather returned status %d", respWeather.StatusCode)
	}

	var weatherData meteoResponse
	if err := json.NewDecoder(respWeather.Body).Decode(&weatherData); err != nil {
		return nil, err
	}

	cw := weatherData.CurrentWeather
	return &WeatherResponse{
		Success:     true,
		City:        target.Name,
		Country:     target.Country,
		Temperature: cw.Temperature,
		Windspeed:   cw.Windspeed,
		WeatherDesc: decodeWeatherCode(cw.WeatherCode),
		IsDay:       cw.IsDay == 1,
	}, nil
}
