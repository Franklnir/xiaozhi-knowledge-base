package main

import (
	"context"
	"log"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/go-chi/chi/v5"
	"github.com/go-chi/chi/v5/middleware"
	"github.com/go-chi/cors"

	"gateway-go/internal/config"
	"gateway-go/internal/db"
	"gateway-go/internal/handler"
	"gateway-go/internal/hub"
	"gateway-go/internal/relaymqtt"
	"gateway-go/internal/requestid"
	"gateway-go/internal/research"
	"gateway-go/internal/store"
)

func main() {
	cfg := config.LoadConfig()

	log.Println("==================================================")
	log.Println("  Xiaozhi IoT Gateway (Go - Chi / net/http)")
	log.Printf("  Target Port : %s", cfg.Port)
	log.Printf("  MQTT Broker : %s", cfg.MQTTBrokerURL)
	log.Println("==================================================")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	// Initialize PostgreSQL Connection Pool
	database, err := db.NewPostgresPool(ctx, cfg.DatabaseURL)
	if err != nil {
		log.Fatalf("[FATAL] Failed to connect to database: %v", err)
	}
	defer database.Close()

	// Stores
	deviceStore := store.NewDeviceStore(database)
	audioStore := store.NewAudioStore(database)
	relayStore := store.NewRelayStore(database)
	clovaTokenStore := store.NewClovaTokenStore(database.Pool)
	clovaAlarmStore := store.NewClovaAlarmStore(database.Pool)

	// Hubs (Real-Time Pub/Sub & Device Registry)
	sseHub := hub.NewSSEHub()
	userEventHub := hub.NewUserEventHub()
	deviceHub := hub.NewDeviceHub()

	// MQTT Relay Engine (Mosquitto Integration)
	mqttRelay := relaymqtt.NewRelayMQTTService(cfg, relayStore, sseHub)
	mqttRelay.AttachClovaHub(deviceHub, userEventHub)
	if err := mqttRelay.Start(ctx); err != nil {
		log.Printf("[MQTT] Warning: %v", err)
	}

	// Handlers
	devHandler := handler.NewDeviceHandler(cfg, deviceStore, audioStore)
	streamHandler := handler.NewAudioStreamHandler(cfg, deviceStore, audioStore)
	sseHandler := handler.NewSSEHandler(cfg, sseHub, userEventHub, deviceHub)
	wsHandler := handler.NewWSDeviceHandler(cfg, deviceStore, audioStore, sseHub, deviceHub)
	clovaHandler := handler.NewClovaHandler(cfg, deviceHub)
	clovaHandler.AttachRealtime(userEventHub, mqttRelay)
	clovaHandler.AttachTokenVerifier(clovaTokenStore)
	clovaHandler.AttachAlarmStore(clovaAlarmStore)
	clovaHandler.AttachAudioStore(audioStore)
	relayHandler := handler.NewRelayHandler(cfg, relayStore, sseHub, userEventHub, mqttRelay)
	userEventsHandler := handler.NewUserEventsHandler(cfg, userEventHub)
	researchService := research.NewService()
	researchHandler := handler.NewResearchHandler(cfg, researchService)

	// Router
	r := chi.NewRouter()

	// Essential Middlewares (Zero-bloat)
	r.Use(requestid.Middleware)
	r.Use(middleware.RequestID)
	r.Use(middleware.RealIP)
	r.Use(middleware.RequestLogger(&sanitizedLogFormatter{}))
	r.Use(middleware.Recoverer)

	// CORS configuration
	r.Use(cors.Handler(cors.Options{
		AllowedOrigins:   []string{"*"},
		AllowedMethods:   []string{"GET", "POST", "OPTIONS"},
		AllowedHeaders:   []string{"*"},
		ExposedHeaders:   []string{"X-Request-ID"},
		AllowCredentials: true,
		MaxAge:           300,
	}))

	// Health & Diagnostics
	r.Get("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.Write([]byte(`{"status":"ok","service":"gateway-go"}`))
	})
	r.Get("/api/internal/status", sseHandler.HandleSystemStatus)
	r.Get("/api/internal/device/stats", sseHandler.HandleDeviceStats)
	r.Get("/api/internal/clova/status", clovaHandler.HandleClovaStatus)
	r.Get("/api/internal/clova/logs", clovaHandler.HandleClovaLogs)
	r.Post("/api/internal/clova/command", clovaHandler.HandleClovaCommand)
	r.Get("/api/internal/clova/unclaimed", clovaHandler.HandleClovaUnclaimed)
	r.Post("/api/internal/clova/claim", clovaHandler.HandleClovaClaim)
	r.Post("/api/internal/clova/disconnect", clovaHandler.HandleClovaDisconnect)
	r.Post("/api/internal/clova/alarms/sync", clovaHandler.HandleClovaAlarmSync)

	// Admin Server-Sent Events (SSE) Stream & Internal Broadcast
	r.Get("/admin/api/logs/stream", sseHandler.HandleLogsStream)
	r.Post("/api/internal/sse/emit", sseHandler.HandleInternalEmit)

	// Unified User Server-Sent Events (SSE) Stream & Internal Dispatcher
	// Serves dashboard materials, live API changes, relay status, and chat notifications with ~2KB RAM per client
	r.Get("/api/events/stream", userEventsHandler.HandleUserEventsStream)
	r.Get("/api/materials/stream-events", userEventsHandler.HandleUserEventsStream)
	r.Get("/api/relay-nyata/stream", userEventsHandler.HandleUserEventsStream)
	r.Post("/api/internal/events/emit", userEventsHandler.HandleEmitUserEvent)

	// Authenticated Clova ON+ 1-line WSS/MQTT endpoint (SHA-256 token + owner_id isolation)
	r.Get("/ws/device/clova", clovaHandler.HandleClovaMQTTWS)
	r.Get("/mqtt", clovaHandler.HandleClovaMQTTWS)

	// Persistent WebSocket ESP32 Connections (Goroutines ~2KB RAM/conn)
	r.Get("/ws/device/audio/{device_id}", wsHandler.HandleDeviceAudioWS)
	r.Get("/ws/device/{device_id}", wsHandler.HandleDeviceAudioWS)

	// Device Polling & Audio Queue Endpoints
	r.Get("/api/device/audio/commands", devHandler.HandleGetCommands)
	r.Post("/api/device/audio/ack", devHandler.HandleAck)
	r.Post("/api/device/audio/status", devHandler.HandleStatus)

	// Relay IoT Polling, Confirmation & Real-Time MQTT Control Endpoints
	r.Get("/api/device/relay/{slug}/commands", relayHandler.HandleGetCommands)
	r.Post("/api/device/relay/{slug}/status", relayHandler.HandlePostStatus)
	r.Post("/api/device/relay/{slug}/control", relayHandler.HandlePostControl)

	// High-Performance Audio Streaming Pipeline
	r.Get("/api/audio/stream/{video_id}", streamHandler.HandleStream)

	// High-Performance Concurrent Research & Document Fetcher Pipeline
	r.Post("/api/internal/research/fetch", researchHandler.HandleFetchResearch)
	r.Post("/api/internal/research/fetch-document", researchHandler.HandleFetchDocument)
	r.Post("/api/internal/research/live-info", researchHandler.HandleLiveInfo)

	server := &http.Server{
		Addr:        ":" + cfg.Port,
		Handler:     r,
		ReadTimeout: 30 * time.Second,
		// WriteTimeout is 0 (disabled) to allow long-lived audio streaming to ESP32 without interruption
		WriteTimeout: 0,
		IdleTimeout:  120 * time.Second,
	}

	// Server runner
	go func() {
		log.Printf("[HTTP] Gateway listening on http://0.0.0.0:%s", cfg.Port)
		if err := server.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("[FATAL] Server closed with error: %v", err)
		}
	}()

	// Graceful Shutdown
	quit := make(chan os.Signal, 1)
	signal.Notify(quit, os.Interrupt, syscall.SIGTERM)
	<-quit

	log.Println("[SHUTDOWN] Shutting down gateway gracefully...")
	shutdownCtx, shutdownCancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer shutdownCancel()

	if err := server.Shutdown(shutdownCtx); err != nil {
		log.Printf("[ERROR] Server forced to shutdown: %v", err)
	}
	log.Println("[SHUTDOWN] Gateway stopped cleanly.")
}

// sanitizedLogFormatter mirrors chi's default request logger while masking
// sensitive query parameters (e.g. token=...) strictly in the logged string.
type sanitizedLogFormatter struct{}

func (f *sanitizedLogFormatter) NewLogEntry(r *http.Request) middleware.LogEntry {
	scheme := "http"
	if r.TLS != nil {
		scheme = "https"
	}
	return &sanitizedLogEntry{
		method:     r.Method,
		scheme:     scheme,
		host:       r.Host,
		requestURI: redactSensitiveQuery(r.RequestURI),
		proto:      r.Proto,
		remoteAddr: r.RemoteAddr,
		reqID:      middleware.GetReqID(r.Context()),
	}
}

type sanitizedLogEntry struct {
	method     string
	scheme     string
	host       string
	requestURI string
	proto      string
	remoteAddr string
	reqID      string
}

func (e *sanitizedLogEntry) Write(status, bytes int, _ http.Header, elapsed time.Duration, _ interface{}) {
	if e.reqID != "" {
		log.Printf("[%s] \"%s %s://%s%s %s\" from %s - %03d %dB in %s",
			e.reqID, e.method, e.scheme, e.host, e.requestURI, e.proto, e.remoteAddr, status, bytes, elapsed)
		return
	}
	log.Printf("\"%s %s://%s%s %s\" from %s - %03d %dB in %s",
		e.method, e.scheme, e.host, e.requestURI, e.proto, e.remoteAddr, status, bytes, elapsed)
}

func (e *sanitizedLogEntry) Panic(v interface{}, _ []byte) {
	if e.reqID != "" {
		log.Printf("[%s] PANIC %s %s://%s%s: %+v", e.reqID, e.method, e.scheme, e.host, e.requestURI, v)
		return
	}
	log.Printf("PANIC %s %s://%s%s: %+v", e.method, e.scheme, e.host, e.requestURI, v)
}

func redactSensitiveQuery(rawURI string) string {
	idx := strings.IndexByte(rawURI, '?')
	if idx < 0 || idx == len(rawURI)-1 {
		return rawURI
	}
	path := rawURI[:idx]
	rawQuery := rawURI[idx+1:]
	vals, err := url.ParseQuery(rawQuery)
	if err != nil {
		return path + "?<redacted>"
	}
	changed := false
	for _, key := range []string{"token", "access_token", "api_key", "secret"} {
		if _, ok := vals[key]; ok {
			vals.Set(key, "REDACTED")
			changed = true
		}
	}
	if !changed {
		return rawURI
	}
	return path + "?" + vals.Encode()
}
