package relaymqtt

import (
	"encoding/json"
	"fmt"
	"log"
	"net"
	"strconv"
	"strings"
	"time"

	mqtt "github.com/eclipse/paho.mqtt.golang"

	"gateway-go/internal/hub"
	"gateway-go/internal/store"
)

// AttachClovaHub wires DeviceHub and UserEventHub so Clova MQTT telemetry/logs flow directly to SSE.
func (s *RelayMQTTService) AttachClovaHub(deviceHub *hub.DeviceHub, userEventHub *hub.UserEventHub) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.deviceHub = deviceHub
	s.userEventHub = userEventHub
}

func (s *RelayMQTTService) subscribeClovaTopics(c mqtt.Client) {
	topics := map[string]mqtt.MessageHandler{
		"clova/+/+/telemetry": func(_ mqtt.Client, msg mqtt.Message) {
			go s.handleClovaTelemetry(msg.Topic(), msg.Payload())
		},
		"clova/+/+/lwt": func(_ mqtt.Client, msg mqtt.Message) {
			go s.handleClovaLWT(msg.Topic(), string(msg.Payload()))
		},
		"clova/+/+/log": func(_ mqtt.Client, msg mqtt.Message) {
			go s.handleClovaLog(msg.Topic(), msg.Payload())
		},
		"clova/+/+/ack": func(_ mqtt.Client, msg mqtt.Message) {
			go s.handleClovaAck(msg.Topic(), msg.Payload())
		},
	}
	for topic, handler := range topics {
		if err := subscribeAndWait(c, topic, handler); err != nil {
			log.Printf("[MQTT][CLOVA] Warning: gagal subscribe %s: %v", topic, err)
		}
	}
	log.Println("[MQTT][CLOVA] Subscribed to clova/+/+/{telemetry,lwt,log,ack}")
}

func parseClovaTopic(topic string) (int64, string, string, bool) {
	parts := strings.Split(strings.Trim(topic, "/"), "/")
	if len(parts) != 4 || parts[0] != "clova" {
		return 0, "", "", false
	}
	ownerID, err := strconv.ParseInt(parts[1], 10, 64)
	if err != nil || ownerID <= 0 {
		return 0, "", "", false
	}
	normMAC := store.NormalizeMAC(parts[2])
	cleanMAC := store.CleanHexMAC(parts[2])
	if normMAC == "" || cleanMAC == "" {
		return 0, "", "", false
	}
	return ownerID, normMAC, cleanMAC, true
}

func (s *RelayMQTTService) handleClovaTelemetry(topic string, payload []byte) {
	ownerID, normMAC, cleanMAC, ok := parseClovaTopic(topic)
	if !ok {
		return
	}
	s.mu.RLock()
	dh := s.deviceHub
	ueh := s.userEventHub
	s.mu.RUnlock()
	if dh == nil {
		return
	}

	var t hub.ClovaTelemetry
	if err := json.Unmarshal(payload, &t); err != nil {
		return
	}
	if t.LANIP != "" {
		if ip := net.ParseIP(strings.TrimSpace(t.LANIP)); ip == nil || ip.To4() == nil {
			t.LANIP = ""
		}
	}
	t.Transport = "mqtt"
	dev := dh.UpdateClovaTelemetry(ownerID, normMAC, cleanMAC, t)
	if ueh != nil {
		ueh.Broadcast(ownerID, "clova_update", map[string]any{
			"mac":    dev.MAC,
			"online": true,
			"device": dev,
		})
	}
}

func (s *RelayMQTTService) handleClovaLWT(topic, raw string) {
	ownerID, normMAC, _, ok := parseClovaTopic(topic)
	if !ok {
		return
	}
	status := strings.ToLower(strings.TrimSpace(raw))
	online := status == "online" || status == "1" || status == "true"

	s.mu.RLock()
	dh := s.deviceHub
	ueh := s.userEventHub
	s.mu.RUnlock()
	if dh != nil && !online {
		dh.Unregister(normMAC)
	}
	if ueh != nil {
		ueh.Broadcast(ownerID, "clova_update", map[string]any{
			"mac":    normMAC,
			"online": online,
			"status": status,
		})
	}
}

func (s *RelayMQTTService) handleClovaLog(topic string, payload []byte) {
	ownerID, normMAC, _, ok := parseClovaTopic(topic)
	if !ok {
		return
	}
	var msg struct {
		Level     string `json:"level"`
		Message   string `json:"message"`
		RequestID string `json:"request_id"`
	}
	if err := json.Unmarshal(payload, &msg); err != nil {
		msg.Level = "info"
		msg.Message = strings.TrimSpace(string(payload))
	}
	if msg.Level == "" {
		msg.Level = "info"
	}
	if len(msg.Message) > 512 {
		msg.Message = msg.Message[:512]
	}

	s.mu.RLock()
	dh := s.deviceHub
	ueh := s.userEventHub
	s.mu.RUnlock()

	var entry hub.ClovaLogEntry
	if dh != nil {
		entry = dh.AppendClovaLog(normMAC, msg.Level, msg.Message, msg.RequestID)
	}
	if ueh != nil {
		ueh.Broadcast(ownerID, "clova_log", map[string]any{
			"mac":   normMAC,
			"entry": entry,
		})
	}
}

func (s *RelayMQTTService) handleClovaAck(topic string, payload []byte) {
	ownerID, normMAC, _, ok := parseClovaTopic(topic)
	if !ok {
		return
	}
	var ack map[string]any
	if err := json.Unmarshal(payload, &ack); err != nil {
		return
	}
	reqID, _ := ack["request_id"].(string)
	action, _ := ack["action"].(string)
	status, _ := ack["status"].(string)
	detail, _ := ack["detail"].(string)

	s.mu.RLock()
	dh := s.deviceHub
	ueh := s.userEventHub
	s.mu.RUnlock()

	if dh != nil {
		dh.AppendClovaLog(normMAC, "ack", fmt.Sprintf("%s: %s %s", action, status, detail), reqID)
	}
	if ueh != nil {
		ueh.Broadcast(ownerID, "clova_ack", map[string]any{
			"mac":        normMAC,
			"request_id": reqID,
			"action":     action,
			"status":     status,
			"detail":     detail,
		})
	}
}

// PublishClovaCommand publishes a validated command JSON to clova/<owner_id>/<clean_mac>/cmd.
func (s *RelayMQTTService) PublishClovaCommand(ownerID int64, mac string, payload []byte) error {
	s.mu.RLock()
	client := s.client
	connected := s.connected
	s.mu.RUnlock()

	if !connected || client == nil {
		return fmt.Errorf("mqtt broker not connected")
	}
	cleanMAC := store.CleanHexMAC(mac)
	if ownerID <= 0 || cleanMAC == "" {
		return fmt.Errorf("invalid owner_id or mac")
	}
	topic := fmt.Sprintf("clova/%d/%s/cmd", ownerID, cleanMAC)
	token := client.Publish(topic, 1, false, payload)
	if !token.WaitTimeout(3 * time.Second) {
		return fmt.Errorf("timeout publishing clova command to %s", topic)
	}
	if token.Error() != nil {
		return fmt.Errorf("publish clova command: %w", token.Error())
	}
	log.Printf("[MQTT][CLOVA] Published %s (%d bytes)", topic, len(payload))
	return nil
}
