package store

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

// ClovaTokenStore verifies SHA-256 hashed 1-line Clova MQTT/WSS tokens against PostgreSQL.
type ClovaTokenStore struct {
	pool *pgxpool.Pool
}

func NewClovaTokenStore(pool *pgxpool.Pool) *ClovaTokenStore {
	return &ClovaTokenStore{pool: pool}
}

func HashClovaToken(plainToken string) string {
	sum := sha256.Sum256([]byte(strings.TrimSpace(plainToken)))
	return hex.EncodeToString(sum[:])
}

// VerifyToken validates a clv_live_* token against clova_mqtt_tokens (revoked_at IS NULL).
func (s *ClovaTokenStore) VerifyToken(ctx context.Context, plainToken string) (int64, string, error) {
	tok := strings.TrimSpace(plainToken)
	if !strings.HasPrefix(tok, "clv_live_") || len(tok) < 20 {
		return 0, "", fmt.Errorf("invalid token format")
	}
	if s == nil || s.pool == nil {
		return 0, "", fmt.Errorf("token store unavailable")
	}

	hash := HashClovaToken(tok)
	var tokenID int64
	var ownerID int64
	var boundMAC string

	err := s.pool.QueryRow(
		ctx,
		`SELECT id, owner_id, COALESCE(mac, '') FROM clova_mqtt_tokens WHERE token_hash = $1 AND revoked_at IS NULL LIMIT 1`,
		hash,
	).Scan(&tokenID, &ownerID, &boundMAC)
	if err != nil {
		return 0, "", fmt.Errorf("token not found or revoked")
	}

	go func(id int64) {
		updCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_, _ = s.pool.Exec(updCtx, `UPDATE clova_mqtt_tokens SET last_used_at = NOW() WHERE id = $1`, id)
	}(tokenID)

	return ownerID, strings.TrimSpace(boundMAC), nil
}
