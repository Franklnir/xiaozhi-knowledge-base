package handler

import (
	"encoding/json"
	"fmt"
	"log"
	"math/rand"
	"net/url"
	"strings"
	"sync"
	"time"
)

const (
	ClovaPlaylistMinRepeat = 1
	ClovaPlaylistMaxRepeat = 10
)

// ClovaPlaylistTrack represents a single YouTube track from the user's playlist.
type ClovaPlaylistTrack struct {
	TrackID  int64  `json:"track_id"`
	VideoID  string `json:"video_id"`
	Title    string `json:"title"`
	Duration string `json:"duration,omitempty"`
}

// ClovaPlaylistStateSnapshot is the JSON-safe state sent to /clova UI & SSE.
type ClovaPlaylistStateSnapshot struct {
	Active        bool   `json:"active"`
	MAC           string `json:"mac"`
	Shuffle       bool   `json:"shuffle"`
	RepeatCount   int    `json:"repeat_count"`
	CurrentRepeat int    `json:"current_repeat"`
	Cursor        int    `json:"cursor"`
	TotalTracks   int    `json:"total_tracks"`
	ActiveTrackID int64  `json:"active_track_id"`
	ActiveVideoID string `json:"active_video_id"`
	ActiveTitle   string `json:"active_title"`
}

type clovaPlaylistSession struct {
	OwnerID       int64
	MAC           string
	Tracks        []ClovaPlaylistTrack
	Order         []int
	Cursor        int
	Shuffle       bool
	RepeatCount   int
	CurrentRepeat int
	Active        bool
	ActiveTrackID int64
	ActiveVideoID string
	ActiveTitle   string
	UpdatedAt     time.Time
}

type clovaPlaylistManager struct {
	mu       sync.Mutex
	sessions map[string]*clovaPlaylistSession
	rng      *rand.Rand
}

func newClovaPlaylistManager() *clovaPlaylistManager {
	return &clovaPlaylistManager{
		sessions: make(map[string]*clovaPlaylistSession),
		rng:      rand.New(rand.NewSource(time.Now().UnixNano())),
	}
}

func clampClovaRepeat(n int) int {
	if n < ClovaPlaylistMinRepeat {
		return ClovaPlaylistMinRepeat
	}
	if n > ClovaPlaylistMaxRepeat {
		return ClovaPlaylistMaxRepeat
	}
	return n
}

func playlistKey(ownerID int64, mac string) string {
	return fmt.Sprintf("%d:%s", ownerID, strings.ToUpper(strings.TrimSpace(mac)))
}

func (s *clovaPlaylistSession) snapshot() ClovaPlaylistStateSnapshot {
	if s == nil {
		return ClovaPlaylistStateSnapshot{RepeatCount: 1, CurrentRepeat: 1}
	}
	return ClovaPlaylistStateSnapshot{
		Active:        s.Active,
		MAC:           s.MAC,
		Shuffle:       s.Shuffle,
		RepeatCount:   clampClovaRepeat(s.RepeatCount),
		CurrentRepeat: s.CurrentRepeat,
		Cursor:        s.Cursor,
		TotalTracks:   len(s.Tracks),
		ActiveTrackID: s.ActiveTrackID,
		ActiveVideoID: s.ActiveVideoID,
		ActiveTitle:   s.ActiveTitle,
	}
}

func (m *clovaPlaylistManager) buildOrder(n int, startIdx int, shuffle bool) []int {
	if n <= 0 {
		return nil
	}
	if startIdx < 0 || startIdx >= n {
		startIdx = 0
	}
	order := make([]int, n)
	for i := 0; i < n; i++ {
		order[i] = i
	}
	if !shuffle {
		return order
	}
	// Put startIdx at position 0, then Fisher-Yates shuffle the remaining indices
	rest := make([]int, 0, n-1)
	for i := 0; i < n; i++ {
		if i != startIdx {
			rest = append(rest, i)
		}
	}
	for i := len(rest) - 1; i > 0; i-- {
		j := m.rng.Intn(i + 1)
		rest[i], rest[j] = rest[j], rest[i]
	}
	out := make([]int, 0, n)
	out = append(out, startIdx)
	out = append(out, rest...)
	return out
}

func (h *ClovaHandler) ensurePlaylistManager() *clovaPlaylistManager {
	if h.playlists == nil {
		h.playlists = newClovaPlaylistManager()
	}
	return h.playlists
}

// GetClovaPlaylistState returns the current Clova Direct playlist snapshot for (ownerID, mac).
func (h *ClovaHandler) GetClovaPlaylistState(ownerID int64, mac string) ClovaPlaylistStateSnapshot {
	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	defer mgr.mu.Unlock()
	sess := mgr.sessions[playlistKey(ownerID, mac)]
	return sess.snapshot()
}

// StopClovaPlaylist clears the active auto-advance flag so manual Stop never triggers auto-next.
func (h *ClovaHandler) StopClovaPlaylist(ownerID int64, mac string) ClovaPlaylistStateSnapshot {
	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	sess := mgr.sessions[playlistKey(ownerID, mac)]
	if sess != nil {
		sess.Active = false
		sess.UpdatedAt = time.Now()
	}
	snap := sess.snapshot()
	mgr.mu.Unlock()
	h.broadcastPlaylistState(ownerID, snap)
	return snap
}

func (h *ClovaHandler) broadcastPlaylistState(ownerID int64, snap ClovaPlaylistStateSnapshot) {
	if h.userEventHub != nil {
		h.userEventHub.Broadcast(ownerID, "clova_playlist_state", map[string]any{
			"active":          snap.Active,
			"mac":             snap.MAC,
			"shuffle":         snap.Shuffle,
			"repeat_count":    snap.RepeatCount,
			"current_repeat":  snap.CurrentRepeat,
			"cursor":          snap.Cursor,
			"total_tracks":    snap.TotalTracks,
			"active_track_id": snap.ActiveTrackID,
			"active_video_id": snap.ActiveVideoID,
			"active_title":    snap.ActiveTitle,
		})
	}
}

// dispatchClovaDirectTrack sends a Direct YouTube play command ONLY to the owned Clova device.
// YouTube tracks stay 100% Direct ("mode":"clova", zero auto-fallback).
// TikTok tracks ("tt_...") are routed via the authenticated server MP3 stream since Clova's
// direct WebM/Opus decoder only supports YouTube googlevideo streams.
func (h *ClovaHandler) buildClovaPlaylistAudioPayload(ownerID int64, mac string, track ClovaPlaylistTrack, repeatCur int, repeatMax int, shuffle bool, hasNext bool) (map[string]any, string) {
	vid := strings.TrimSpace(track.VideoID)
	isTikTok := strings.HasPrefix(strings.ToLower(vid), "tt_")
	payload := map[string]any{
		"type":           "audio_command",
		"action":         "play",
		"mode":           "clova",
		"video_id":       vid,
		"title":          track.Title,
		"duration":       track.Duration,
		"playlist_track": track.TrackID,
		"repeat_current": repeatCur,
		"repeat_count":   repeatMax,
		"shuffle":        shuffle,
		"has_next":       hasNext,
	}
	label := "Playlist Direct"
	if isTikTok {
		baseURL := ""
		if h.cfg != nil {
			baseURL = strings.TrimRight(strings.TrimSpace(h.cfg.ServerBaseURL), "/")
		}
		if baseURL == "" {
			baseURL = "https://xiaozhiscig.biz.id"
		}
		payload["mode"] = "server"
		payload["stream_url"] = fmt.Sprintf(
			"%s/api/audio/stream/%s?fmt=mp3&owner_id=%d&mac=%s",
			baseURL,
			url.PathEscape(vid),
			ownerID,
			url.QueryEscape(mac),
		)
		label = "Playlist TikTok (via Server)"
	}
	return payload, label
}

func (h *ClovaHandler) dispatchClovaDirectTrack(ownerID int64, mac string, track ClovaPlaylistTrack, repeatCur int, repeatMax int, shuffle bool, hasNext bool, reqID string) (string, bool) {
	payloadMap, label := h.buildClovaPlaylistAudioPayload(ownerID, mac, track, repeatCur, repeatMax, shuffle, hasNext)
	audioPayload, _ := json.Marshal(payloadMap)
	transport := ""
	sent := false
	if _, ok := h.deviceHub.EnqueueCommandForOwner(ownerID, mac, "clova", audioPayload); ok {
		sent = true
		transport = "ws"
	}
	if h.mqttPub != nil {
		if err := h.mqttPub.PublishClovaCommand(ownerID, mac, audioPayload); err == nil {
			sent = true
			if transport == "" {
				transport = "mqtt"
			} else {
				transport = "ws+mqtt"
			}
		}
	}
	if sent {
		extra := fmt.Sprintf("putaran %d/%d", repeatCur, repeatMax)
		if shuffle {
			extra += ", acak"
		}
		entry := h.deviceHub.AppendClovaLogWithSource(
			mac,
			"control",
			"cmd",
			fmt.Sprintf("→ %s (%s): %s", label, extra, track.Title),
			reqID,
		)
		if h.userEventHub != nil {
			h.userEventHub.Broadcast(ownerID, "clova_log", map[string]any{
				"mac":    mac,
				"source": "control",
				"entry":  entry,
			})
		}
	}
	return transport, sent
}

// StartClovaDirectPlaylist starts a Clova-only Direct YouTube playlist session.
func (h *ClovaHandler) StartClovaDirectPlaylist(
	ownerID int64,
	mac string,
	tracks []ClovaPlaylistTrack,
	startTrackID int64,
	startIndex int,
	shuffle bool,
	repeatCount int,
	reqID string,
) (ClovaPlaylistStateSnapshot, string, bool) {
	if len(tracks) == 0 {
		return ClovaPlaylistStateSnapshot{RepeatCount: 1, CurrentRepeat: 1}, "", false
	}
	rep := clampClovaRepeat(repeatCount)
	chosenIdx := 0
	if startTrackID > 0 {
		for i, t := range tracks {
			if t.TrackID == startTrackID {
				chosenIdx = i
				break
			}
		}
	} else if startIndex >= 0 && startIndex < len(tracks) {
		chosenIdx = startIndex
	}

	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	order := mgr.buildOrder(len(tracks), chosenIdx, shuffle)
	cursor := 0
	if !shuffle {
		cursor = chosenIdx
	}
	curTrack := tracks[order[cursor]]
	sess := &clovaPlaylistSession{
		OwnerID:       ownerID,
		MAC:           mac,
		Tracks:        tracks,
		Order:         order,
		Cursor:        cursor,
		Shuffle:       shuffle,
		RepeatCount:   rep,
		CurrentRepeat: 1,
		Active:        true,
		ActiveTrackID: curTrack.TrackID,
		ActiveVideoID: curTrack.VideoID,
		ActiveTitle:   curTrack.Title,
		UpdatedAt:     time.Now(),
	}
	mgr.sessions[playlistKey(ownerID, mac)] = sess
	snap := sess.snapshot()
	mgr.mu.Unlock()

	hasNext := (1 < rep) || (cursor+1 < len(order))
	transport, sent := h.dispatchClovaDirectTrack(ownerID, mac, curTrack, 1, rep, shuffle, hasNext, reqID)
	if !sent {
		mgr.mu.Lock()
		if cur := mgr.sessions[playlistKey(ownerID, mac)]; cur == sess {
			cur.Active = false
			snap = cur.snapshot()
		}
		mgr.mu.Unlock()
	}
	h.broadcastPlaylistState(ownerID, snap)
	return snap, transport, sent
}

// StepClovaDirectPlaylist moves to next (+1) or previous (-1) track in an active Clova playlist.
func (h *ClovaHandler) StepClovaDirectPlaylist(ownerID int64, mac string, delta int, reqID string) (ClovaPlaylistStateSnapshot, string, bool, string) {
	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	sess := mgr.sessions[playlistKey(ownerID, mac)]
	if sess == nil || len(sess.Tracks) == 0 || len(sess.Order) == 0 {
		mgr.mu.Unlock()
		return ClovaPlaylistStateSnapshot{RepeatCount: 1, CurrentRepeat: 1}, "", false, "Belum ada sesi playlist Clova yang aktif."
	}
	nextCursor := sess.Cursor + delta
	if nextCursor < 0 {
		nextCursor = len(sess.Order) - 1
	} else if nextCursor >= len(sess.Order) {
		nextCursor = 0
	}
	sess.Cursor = nextCursor
	sess.CurrentRepeat = 1
	sess.Active = true
	curTrack := sess.Tracks[sess.Order[sess.Cursor]]
	sess.ActiveTrackID = curTrack.TrackID
	sess.ActiveVideoID = curTrack.VideoID
	sess.ActiveTitle = curTrack.Title
	sess.UpdatedAt = time.Now()
	rep := sess.RepeatCount
	shuf := sess.Shuffle
	hasNext := (1 < rep) || (sess.Cursor+1 < len(sess.Order))
	snap := sess.snapshot()
	mgr.mu.Unlock()

	transport, sent := h.dispatchClovaDirectTrack(ownerID, mac, curTrack, 1, rep, shuf, hasNext, reqID)
	h.broadcastPlaylistState(ownerID, snap)
	if !sent {
		return snap, "", false, "Gagal mengirim perintah lagu ke Clova ON+."
	}
	return snap, transport, true, ""
}

// UpdateClovaDirectPlaylistMode updates shuffle and/or repeat_count (1..10) on the active Clova session.
func (h *ClovaHandler) UpdateClovaDirectPlaylistMode(ownerID int64, mac string, shuffle *bool, repeatCount *int) (ClovaPlaylistStateSnapshot, bool) {
	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	sess := mgr.sessions[playlistKey(ownerID, mac)]
	if sess == nil {
		mgr.mu.Unlock()
		return ClovaPlaylistStateSnapshot{RepeatCount: 1, CurrentRepeat: 1}, false
	}
	if repeatCount != nil {
		sess.RepeatCount = clampClovaRepeat(*repeatCount)
		if sess.CurrentRepeat > sess.RepeatCount {
			sess.CurrentRepeat = sess.RepeatCount
		}
	}
	if shuffle != nil && *shuffle != sess.Shuffle {
		curTrackIdx := 0
		if sess.Cursor >= 0 && sess.Cursor < len(sess.Order) {
			curTrackIdx = sess.Order[sess.Cursor]
		}
		sess.Shuffle = *shuffle
		sess.Order = mgr.buildOrder(len(sess.Tracks), curTrackIdx, sess.Shuffle)
		if sess.Shuffle {
			sess.Cursor = 0
		} else {
			sess.Cursor = curTrackIdx
		}
	}
	sess.UpdatedAt = time.Now()
	snap := sess.snapshot()
	mgr.mu.Unlock()

	h.broadcastPlaylistState(ownerID, snap)
	return snap, true
}

// OnClovaTrackFinished is called ONLY from Clova's audio_status=="finished" handler.
// It replays up to RepeatCount (max 10) and then advances to the next track in the Clova Direct playlist.
func (h *ClovaHandler) OnClovaTrackFinished(ownerID int64, mac string, finishedVideoID string, reqID string) {
	mgr := h.ensurePlaylistManager()
	mgr.mu.Lock()
	sess := mgr.sessions[playlistKey(ownerID, mac)]
	if sess == nil || !sess.Active || len(sess.Tracks) == 0 || len(sess.Order) == 0 {
		mgr.mu.Unlock()
		return
	}
	if finishedVideoID != "" && sess.ActiveVideoID != "" && !strings.EqualFold(finishedVideoID, sess.ActiveVideoID) {
		mgr.mu.Unlock()
		return
	}

	var nextTrack ClovaPlaylistTrack
	var nextRepeat int
	var shouldDispatch bool

	if sess.CurrentRepeat < clampClovaRepeat(sess.RepeatCount) {
		sess.CurrentRepeat++
		nextTrack = sess.Tracks[sess.Order[sess.Cursor]]
		nextRepeat = sess.CurrentRepeat
		shouldDispatch = true
	} else if sess.Cursor+1 < len(sess.Order) {
		sess.Cursor++
		sess.CurrentRepeat = 1
		nextTrack = sess.Tracks[sess.Order[sess.Cursor]]
		nextRepeat = 1
		shouldDispatch = true
	} else {
		// All tracks and repeats completed
		sess.Active = false
		shouldDispatch = false
	}

	if shouldDispatch {
		sess.ActiveTrackID = nextTrack.TrackID
		sess.ActiveVideoID = nextTrack.VideoID
		sess.ActiveTitle = nextTrack.Title
	}
	sess.UpdatedAt = time.Now()
	repMax := clampClovaRepeat(sess.RepeatCount)
	shuf := sess.Shuffle
	hasNext := shouldDispatch && ((nextRepeat < repMax) || (sess.Cursor+1 < len(sess.Order)))
	snap := sess.snapshot()
	mgr.mu.Unlock()

	h.broadcastPlaylistState(ownerID, snap)
	if shouldDispatch {
		log.Printf("[%s] [CLOVA-PLAYLIST] Auto-advance owner=%d mac=%s track=%s (%s) repeat=%d/%d shuffle=%v has_next=%v",
			reqID, ownerID, mac, nextTrack.Title, nextTrack.VideoID, nextRepeat, repMax, shuf, hasNext)
		h.dispatchClovaDirectTrack(ownerID, mac, nextTrack, nextRepeat, repMax, shuf, hasNext, reqID)
	}
}
