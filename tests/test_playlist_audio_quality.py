import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from xiaozhi.core.utils import normalize_audio_quality
from xiaozhi.database.sqlite_store import SQLiteStore
from xiaozhi.database.store import HFJsonStore
from xiaozhi.routers import playlist as playlist_router
from xiaozhi.routers import youtube as youtube_router
from xiaozhi.services import audio_cache_worker


def test_normalize_audio_quality():
    assert normalize_audio_quality(None) == "24k"
    assert normalize_audio_quality("") == "24k"
    assert normalize_audio_quality("24k") == "24k"
    assert normalize_audio_quality("sedang") == "24k"
    assert normalize_audio_quality("medium") == "24k"
    assert normalize_audio_quality("48k") == "48k"
    assert normalize_audio_quality("tinggi") == "48k"
    assert normalize_audio_quality("high") == "48k"
    assert normalize_audio_quality("studio") == "48k"
    assert normalize_audio_quality("unknown") == "24k"

    with pytest.raises(ValueError):
        normalize_audio_quality("999k", strict=True)


def test_sqlite_and_hf_store_audio_quality_roundtrip(tmp_path, monkeypatch):
    sqlite_store = SQLiteStore(str(tmp_path / "pl_q.db"))
    u1 = sqlite_store.create_user("q_sqlite", "password123")
    t1 = sqlite_store.add_playlist_track(
        u1["id"], "High Track", "https://youtu.be/aaaaaaaaaaa", "aaaaaaaaaaa", audio_quality="48k"
    )
    t2 = sqlite_store.add_playlist_track(
        u1["id"], "Default Track", "https://youtu.be/bbbbbbbbbbb", "bbbbbbbbbbb"
    )
    assert t1["audio_quality"] == "48k"
    assert t2["audio_quality"] == "24k"

    updated = sqlite_store.update_playlist_track(u1["id"], t2["id"], audio_quality="48k")
    assert updated["audio_quality"] == "48k"

    monkeypatch.setenv("HF_DB_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("HF_DB_LOCAL_ONLY", "1")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    hf_store = HFJsonStore()
    u2 = hf_store.create_user("q_hf", "password123")
    hf_t1 = hf_store.add_playlist_track(
        u2["id"], "HF High", "https://youtu.be/ccccccccccc", "ccccccccccc", audio_quality="high"
    )
    assert hf_t1["audio_quality"] == "48k"
    hf_updated = hf_store.update_playlist_track(u2["id"], hf_t1["id"], audio_quality="sedang")
    assert hf_updated["audio_quality"] == "24k"


def test_track_cache_status_respects_preferred_quality(tmp_path):
    vid = "QUAL_CHECK_01"
    f16 = tmp_path / f"{vid}_16000_16k.opus"
    f24 = tmp_path / f"{vid}_24000_24k.opus"
    f16.write_bytes(b"OggS" + b"1" * 12000)
    f24.write_bytes(b"OggS" + b"2" * 12000)

    with patch.object(audio_cache_worker, "AUDIO_CACHE_DIR", tmp_path):
        st_24 = audio_cache_worker.get_track_cache_status(vid, preferred_quality="24k")
        assert st_24["status"] == "ready"
        assert st_24["is_cached"] is True
        assert st_24["filename"] == f24.name

        st_48 = audio_cache_worker.get_track_cache_status(vid, preferred_quality="48k")
        assert st_48["status"] == "uncached"
        assert st_48["is_cached"] is False
        assert "24k" in st_48["cached_qualities"]

        f48 = tmp_path / f"{vid}_24000_48k.opus"
        f48.write_bytes(b"OggS" + b"4" * 15000)
        st_48_ready = audio_cache_worker.get_track_cache_status(vid, preferred_quality="48k")
        assert st_48_ready["status"] == "ready"
        assert st_48_ready["is_cached"] is True
        assert st_48_ready["filename"] == f48.name


def test_execute_download_and_cache_builds_48k_and_skips_existing_16k(tmp_path):
    vid = "PRECACHE_48K_01"
    # Pre-existing C3 16k file should be reused without re-encoding 16k
    f16 = tmp_path / f"{vid}_16000_16k.opus"
    f16.write_bytes(b"OggS" + b"C" * 12000)
    captured_cmds = []

    async def fake_subprocess(*args, **kwargs):
        captured_cmds.append(list(args))
        out_path = Path(args[-1])
        out_path.write_bytes(b"OggS" + b"H" * 14000)

        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[b"progress=end\n", b""])
        proc.wait = AsyncMock(return_value=0)
        proc.kill = MagicMock()
        return proc

    async def _run():
        with patch.object(audio_cache_worker, "AUDIO_CACHE_DIR", tmp_path), \
             patch("xiaozhi.services.youtube_streamer.extract_audio_url", new=AsyncMock(return_value=("http://example.com/audio.webm", "Title"))), \
             patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
             patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            await audio_cache_worker._execute_download_and_cache(
                video_id=vid,
                youtube_url=f"https://www.youtube.com/watch?v={vid}",
                bitrate="48k",
            )

    asyncio.run(_run())
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "-b:a" in cmd and "48k" in cmd
    assert "16k" not in cmd
    assert (tmp_path / f"{vid}_24000_48k.opus").is_file()


def test_stream_selects_track_audio_quality_48k_vs_24k(tmp_path):
    async def _run():
        store = SQLiteStore(str(tmp_path / "stream_q.db"))
        user = store.create_user("stream_q_user", "password123")
        uid = user["id"]

        vid = "STREAM_QUAL_01"
        t = store.add_playlist_track(
            uid,
            title="HiFi Song",
            youtube_url=f"https://www.youtube.com/watch?v={vid}",
            video_id=vid,
            audio_quality="48k",
        )

        f16 = tmp_path / f"{vid}_16000_16k.opus"
        f24 = tmp_path / f"{vid}_24000_24k.opus"
        f48 = tmp_path / f"{vid}_24000_48k.opus"
        f16.write_bytes(b"OggS" + b"1" * 12000)
        f24.write_bytes(b"OggS" + b"2" * 12000)
        f48.write_bytes(b"OggS" + b"4" * 12000)

        with patch.object(youtube_router, "AUDIO_CACHE_DIR", tmp_path), \
             patch.object(youtube_router, "get_store", return_value=store):
            req_s3 = Request({
                "type": "http",
                "method": "GET",
                "path": f"/api/audio/stream/{vid}",
                "headers": [(b"host", b"testserver")],
                "query_string": b"",
            })
            resp_48 = await youtube_router.audio_stream_ogg_opus(
                video_id=vid, request=req_s3, br="auto", chip="esp32s3", start=0.0, owner_id=uid
            )
            assert resp_48.headers.get("X-Adaptive-Bitrate") == "48k"
            assert resp_48.headers.get("X-Audio-Sample-Rate") == "24000"
            body_48 = b"".join([c async for c in resp_48.body_iterator])
            assert body_48 == f48.read_bytes()

            # Switch track to 24k -> S3 auto stream now picks 24k cache file
            store.update_playlist_track(uid, t["id"], audio_quality="24k")
            resp_24 = await youtube_router.audio_stream_ogg_opus(
                video_id=vid, request=req_s3, br="auto", chip="esp32s3", start=0.0, owner_id=uid
            )
            assert resp_24.headers.get("X-Adaptive-Bitrate") == "24k"
            body_24 = b"".join([c async for c in resp_24.body_iterator])
            assert body_24 == f24.read_bytes()

            # ESP32-C3 still receives lightweight 16kHz@16k profile
            req_c3 = Request({
                "type": "http",
                "method": "GET",
                "path": f"/api/audio/stream/{vid}",
                "headers": [(b"host", b"testserver")],
                "query_string": b"",
            })
            resp_c3 = await youtube_router.audio_stream_ogg_opus(
                video_id=vid, request=req_c3, br="auto", chip="esp32c3", start=0.0, owner_id=uid
            )
            assert resp_c3.headers.get("X-Audio-Sample-Rate") == "16000"
            body_c3 = b"".join([c async for c in resp_c3.body_iterator])
            assert body_c3 == f16.read_bytes()

    asyncio.run(_run())


def test_playlist_api_add_update_and_play_audio_quality(tmp_path):
    async def _run():
        store = SQLiteStore(str(tmp_path / "api_q.db"))
        user = store.create_user("api_q_user", "password123")
        enqueued = []

        async def fake_enqueue(vid, url, sample_rate=24000, bitrate="24k", duration_sec=None):
            enqueued.append((vid, bitrate))
            return True

        def make_json_request(method: str, path: str, payload: dict) -> Request:
            body = json.dumps(payload).encode("utf-8")

            async def receive():
                return {"type": "http.request", "body": body}

            return Request({
                "type": "http",
                "method": method,
                "path": path,
                "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            }, receive)

        with patch.object(playlist_router, "get_store", return_value=store), \
             patch.object(playlist_router, "require_user", return_value=user), \
             patch.object(playlist_router, "enqueue_precache", side_effect=fake_enqueue), \
             patch.object(playlist_router, "check_media_duration_limit", return_value={"valid": True, "duration_sec": 180, "formatted_duration": "03:00", "title": "Song HQ", "artist": "Artist"}), \
             patch.object(audio_cache_worker, "AUDIO_CACHE_DIR", tmp_path):
            # Reject invalid audio_quality
            with pytest.raises(HTTPException) as exc:
                await playlist_router.api_add_playlist_track(
                    make_json_request("POST", "/api/v1/playlist", {
                        "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        "audio_quality": "invalid_br",
                    })
                )
            assert exc.value.status_code == 400

            # Add with 24k (Sedang)
            add_res = await playlist_router.api_add_playlist_track(
                make_json_request("POST", "/api/v1/playlist", {
                    "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "audio_quality": "24k",
                })
            )
            await asyncio.sleep(0.05)
            assert add_res["track"]["audio_quality"] == "24k"
            assert ("dQw4w9WgXcQ", "24k") in enqueued

            # Edit quality to 48k -> automatically re-enqueues 48k precache
            track_id = add_res["track"]["id"]
            upd_res = await playlist_router.api_update_playlist_track(
                track_id,
                make_json_request("PUT", f"/api/v1/playlist/{track_id}", {
                    "title": "Song HQ",
                    "audio_quality": "48k",
                }),
            )
            await asyncio.sleep(0.05)
            assert upd_res["track"]["audio_quality"] == "48k"
            assert ("dQw4w9WgXcQ", "48k") in enqueued

            # Play passes &br=48k in stream URL
            play_res = await playlist_router.api_play_playlist_track(
                track_id,
                Request({
                    "type": "http",
                    "method": "POST",
                    "path": f"/api/v1/playlist/{track_id}/play",
                    "headers": [(b"host", b"testserver")],
                }),
            )
            assert "&br=48k" in play_res["stream_url"]

    asyncio.run(_run())


def test_playlist_template_contains_audio_quality_controls():
    html = Path("templates/playlist.html").read_text(encoding="utf-8")
    assert 'name="addAudioQuality"' in html
    assert 'name="editAudioQuality"' in html
    assert 'Sedang (24k)' in html
    assert 'Tinggi (48k)' in html


def test_enqueue_precache_supersedes_queued_and_active_quality_change(tmp_path):
    vid_q = "QUEUE_SWITCH_01"
    vid_a = "ACTIVE_SWITCH_01"

    async def _run():
        with patch.object(audio_cache_worker, "AUDIO_CACHE_DIR", tmp_path), \
             patch.object(audio_cache_worker, "_ensure_worker_running", return_value=None):
            # 1. Changing quality while waiting in queue updates target in place
            audio_cache_worker.delete_track_cache(vid_q)
            ok1 = await audio_cache_worker.enqueue_precache(vid_q, f"https://youtu.be/{vid_q}", bitrate="24k")
            assert ok1 is True
            assert audio_cache_worker._queued_requests[vid_q] == "24k"

            # Same quality -> ignored
            assert await audio_cache_worker.enqueue_precache(vid_q, f"https://youtu.be/{vid_q}", bitrate="24k") is False
            # Different quality -> updates queued target to 48k
            ok2 = await audio_cache_worker.enqueue_precache(vid_q, f"https://youtu.be/{vid_q}", bitrate="48k")
            assert ok2 is True
            assert audio_cache_worker._queued_requests[vid_q] == "48k"
            assert audio_cache_worker._progress_state[vid_q]["audio_quality"] == "48k"

            # 2. Changing quality while actively downloading kills stale proc and queues replacement
            audio_cache_worker.delete_track_cache(vid_a)
            fake_proc = MagicMock()
            fake_proc.kill = MagicMock()
            audio_cache_worker._active_downloads.add(vid_a)
            audio_cache_worker._active_qualities[vid_a] = "24k"
            audio_cache_worker._active_processes[vid_a] = fake_proc
            audio_cache_worker._progress_state[vid_a] = {"status": "downloading", "percent": 40, "audio_quality": "24k"}

            # Same quality -> ignored, proc not killed
            assert await audio_cache_worker.enqueue_precache(vid_a, f"https://youtu.be/{vid_a}", bitrate="24k") is False
            fake_proc.kill.assert_not_called()

            # Switch to 48k -> kills active 24k proc and queues 48k
            switched = await audio_cache_worker.enqueue_precache(vid_a, f"https://youtu.be/{vid_a}", bitrate="48k")
            assert switched is True
            fake_proc.kill.assert_called_once()
            assert vid_a in audio_cache_worker._cancelled_downloads
            assert vid_a in audio_cache_worker._queue_set
            assert audio_cache_worker._queued_requests[vid_a] == "48k"
            assert audio_cache_worker._progress_state[vid_a]["audio_quality"] == "48k"

            # Drain test items cleanly from module queue
            audio_cache_worker.delete_track_cache(vid_q)
            audio_cache_worker.delete_track_cache(vid_a)
            while not audio_cache_worker._queue.empty():
                audio_cache_worker._queue.get_nowait()
                audio_cache_worker._queue.task_done()

    asyncio.run(_run())


def test_precache_reuses_extracted_url_and_uses_fast_opus_compression(tmp_path):
    import yt_dlp

    vid = "FAST_REUSE_01"
    url = f"https://www.youtube.com/watch?v={vid}"
    fake_info = {
        "id": vid,
        "title": "Fast Reuse Song",
        "duration": 180,
        "is_live": False,
        "uploader": "Artist",
        "url": "https://cdn.example.com/audio_128k.webm",
    }

    captured_cmds = []

    async def fake_subprocess(*args, **kwargs):
        cmd_list = list(args)
        captured_cmds.append(cmd_list)
        # Dual-profile build: write both tmp outputs present in command
        for item in cmd_list:
            if item.endswith(".opus") and ".tmp." in item:
                Path(item).write_bytes(b"OggS" + b"F" * 14000)

        proc = MagicMock()
        proc.returncode = 0
        proc.stdout = MagicMock()
        proc.stdout.readline = AsyncMock(side_effect=[b"progress=end\n", b""])
        proc.wait = AsyncMock(return_value=0)
        proc.kill = MagicMock()
        return proc

    async def _run():
        audio_cache_worker._extracted_url_cache.clear()
        with patch.object(yt_dlp.YoutubeDL, "extract_info", return_value=fake_info):
            res = audio_cache_worker.check_media_duration_limit(url, max_seconds=4200, platform="youtube")
            assert res["valid"] is True

        extract_spy = AsyncMock(side_effect=AssertionError("extract_audio_url should not be called when cached URL is fresh"))
        with patch.object(audio_cache_worker, "AUDIO_CACHE_DIR", tmp_path), \
             patch("xiaozhi.services.youtube_streamer.extract_audio_url", new=extract_spy), \
             patch("shutil.which", return_value="/usr/bin/ffmpeg"), \
             patch("asyncio.create_subprocess_exec", side_effect=fake_subprocess):
            await audio_cache_worker._execute_download_and_cache(
                video_id=vid,
                youtube_url=url,
                bitrate="48k",
            )

    asyncio.run(_run())
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "https://cdn.example.com/audio_128k.webm" in cmd
    assert "-compression_level" in cmd and "2" in cmd
    assert "16k" in cmd and "48k" in cmd
    assert (tmp_path / f"{vid}_16000_16k.opus").is_file()
    assert (tmp_path / f"{vid}_24000_48k.opus").is_file()
