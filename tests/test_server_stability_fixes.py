from __future__ import annotations

import asyncio
from pathlib import Path

from xiaozhi.mcp import bridge
from xiaozhi.services import audio_cache_worker as acw


class _FakeStdout:
    def __init__(self, lines=None, stall=False):
        self._lines = list(lines or [])
        self._stall = stall

    async def readline(self):
        if self._stall:
            await asyncio.sleep(5)
        if not self._lines:
            return b""
        return self._lines.pop(0)


class _FakeProc:
    def __init__(self, stdout):
        self.stdout = stdout
        self.returncode = None
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


def test_precache_max_runtime_bounds():
    assert acw._compute_precache_max_runtime(None) == 480.0
    assert acw._compute_precache_max_runtime(30) == 300.0
    assert acw._compute_precache_max_runtime(400) == 600.0
    assert acw._compute_precache_max_runtime(4800) == 900.0


def test_ffmpeg_watchdog_normal_and_stall_abort():
    seen = []
    ok_proc = _FakeProc(_FakeStdout([b"out_time_us=1000000\n", b"progress=end\n"]))
    err = asyncio.run(
        acw._read_ffmpeg_progress_with_watchdog(
            ok_proc,
            stall_timeout_sec=1.0,
            max_runtime_sec=5.0,
            on_kv=lambda k, v: seen.append((k, v)),
        )
    )
    assert err is None
    assert ("out_time_us", "1000000") in seen
    assert ("progress", "end") in seen

    stall_proc = _FakeProc(_FakeStdout(stall=True))
    err_stall = asyncio.run(
        acw._read_ffmpeg_progress_with_watchdog(
            stall_proc,
            stall_timeout_sec=0.05,
            max_runtime_sec=5.0,
            on_kv=lambda k, v: None,
        )
    )
    assert err_stall is not None and "stall" in err_stall.lower()
    assert stall_proc.terminated is True


def test_audio_cache_worker_removes_reconnect_at_eof_and_sets_rw_timeout():
    src = Path("xiaozhi/services/audio_cache_worker.py").read_text(encoding="utf-8")
    assert '"-reconnect_at_eof", "1"' not in src
    assert '"-rw_timeout", _FFMPEG_RW_TIMEOUT_US' in src


def test_bridge_capture_offloads_db_writes_and_backoffs():
    assert bridge._MAX_CONCURRENT_HANDSHAKES <= 4
    assert bridge._INVALID_ENDPOINT_MAX_COOLDOWN >= 1800

    calls = []

    class _FakeStore:
        def upsert_chat_transcript(self, **kwargs):
            calls.append(kwargs)

    # Outside running loop -> synchronous fallback works cleanly
    bridge._schedule_capture_db_write(_FakeStore(), {"owner_id": 1, "tool_name": "t1"})
    assert len(calls) == 1

    # Inside running loop -> offloaded to background thread task without blocking
    async def _run():
        bridge._capture_write_sem = None
        bridge._schedule_capture_db_write(_FakeStore(), {"owner_id": 2, "tool_name": "t2"})
        await asyncio.sleep(0.05)

    asyncio.run(_run())
    assert len(calls) == 2
    assert calls[1]["owner_id"] == 2
    assert calls[1]["tool_name"] == "t2"
