package store

import (
	"context"
	"fmt"
	"strings"

	"github.com/jackc/pgx/v5/pgxpool"
)

// ClovaAlarmSlot mirrors a user's scheduled Clova ON+ alarm slot (max 6 slots, max 300s duration).
type ClovaAlarmSlot struct {
	SlotNo          int      `json:"slot_no"`
	Enabled         bool     `json:"enabled"`
	Label           string   `json:"label"`
	Days            []string `json:"days"`
	TimeHHMM        string   `json:"time_hhmm"`
	PresetID        string   `json:"preset_id"`
	SoundSource     string   `json:"sound_source"`
	PlaylistVideoID string   `json:"playlist_video_id"`
	PlaylistTitle   string   `json:"playlist_title"`
	DurationSec     int      `json:"duration_sec"`
	TzOffsetSec     int      `json:"tz_offset_sec"`
}

// ClovaAlarmStore reads owner-scoped alarm schedules from PostgreSQL so gateway-go can push
// lightweight WSS sync frames on connect/save with zero polling overhead.
type ClovaAlarmStore struct {
	pool *pgxpool.Pool
}

func NewClovaAlarmStore(pool *pgxpool.Pool) *ClovaAlarmStore {
	return &ClovaAlarmStore{pool: pool}
}

func parseAlarmDaysCSV(csv string) []string {
	parts := strings.Split(strings.TrimSpace(csv), ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		d := strings.ToLower(strings.TrimSpace(p))
		if d != "" {
			out = append(out, d)
		}
	}
	return out
}

// GetOwnerAlarms fetches all saved alarm slots (1..6) strictly scoped by ownerID + device MAC.
func (s *ClovaAlarmStore) GetOwnerAlarms(ctx context.Context, ownerID int64, mac string) ([]ClovaAlarmSlot, error) {
	if s == nil || s.pool == nil || ownerID <= 0 {
		return nil, nil
	}
	normMAC := NormalizeMAC(mac)
	conn, err := s.pool.Acquire(ctx)
	if err != nil {
		return nil, fmt.Errorf("acquire conn error: %w", err)
	}
	defer conn.Release()

	tx, err := conn.Begin(ctx)
	if err != nil {
		return nil, fmt.Errorf("begin tx error: %w", err)
	}
	defer func() { _ = tx.Rollback(ctx) }()

	uid := fmt.Sprintf("%d", ownerID)
	if _, err := tx.Exec(
		ctx,
		"SELECT set_config('app.user_id', $1, true), set_config('app.current_user_id', $1, true), set_config('app.user_role', 'user', true), set_config('app.is_admin', 'false', true)",
		uid,
	); err != nil {
		return nil, fmt.Errorf("set RLS context error: %w", err)
	}

	rows, err := tx.Query(
		ctx,
		`SELECT slot_no, enabled, COALESCE(label, ''), COALESCE(days_csv, ''), time_hhmm, preset_id,
		        COALESCE(sound_source, 'preset'), COALESCE(playlist_video_id, ''), COALESCE(playlist_title, ''),
		        duration_sec, tz_offset_sec
		 FROM public.clova_alarm_schedules
		 WHERE owner_id = $1 AND (
		     mac = $2
		     OR ($2 <> '' AND mac = '' AND NOT EXISTS (
		         SELECT 1 FROM public.clova_alarm_schedules s2 WHERE s2.owner_id = $1 AND s2.mac <> ''
		     ))
		 )
		 ORDER BY slot_no ASC`,
		ownerID,
		normMAC,
	)
	if err != nil {
		return nil, fmt.Errorf("query clova_alarm_schedules error: %w", err)
	}
	defer rows.Close()

	alarms := make([]ClovaAlarmSlot, 0, 6)
	for rows.Next() {
		var slot ClovaAlarmSlot
		var daysCSV string
		if err := rows.Scan(
			&slot.SlotNo,
			&slot.Enabled,
			&slot.Label,
			&daysCSV,
			&slot.TimeHHMM,
			&slot.PresetID,
			&slot.SoundSource,
			&slot.PlaylistVideoID,
			&slot.PlaylistTitle,
			&slot.DurationSec,
			&slot.TzOffsetSec,
		); err != nil {
			return nil, fmt.Errorf("scan alarm slot error: %w", err)
		}
		if slot.SoundSource != "playlist" || strings.TrimSpace(slot.PlaylistVideoID) == "" {
			slot.SoundSource = "preset"
		}
		slot.Days = parseAlarmDaysCSV(daysCSV)
		alarms = append(alarms, slot)
	}
	_ = tx.Commit(ctx)
	return alarms, nil
}
