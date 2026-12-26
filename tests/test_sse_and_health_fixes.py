"""Regression tests for SSE gateway URL normalization and non-blocking /health/storage."""

import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from xiaozhi.main import app
from xiaozhi.services.sse_service import _normalize_gateway_emit_url


def test_normalize_gateway_emit_url_handles_base_and_full_urls():
    assert _normalize_gateway_emit_url("", "/api/internal/sse/emit") == "http://gateway:8080/api/internal/sse/emit"
    assert _normalize_gateway_emit_url("   ", "/api/internal/sse/emit") == "http://gateway:8080/api/internal/sse/emit"
    assert _normalize_gateway_emit_url("http://gateway:8080", "/api/internal/sse/emit") == "http://gateway:8080/api/internal/sse/emit"
    assert _normalize_gateway_emit_url("http://gateway:8080/", "/api/internal/sse/emit") == "http://gateway:8080/api/internal/sse/emit"
    assert (
        _normalize_gateway_emit_url("http://gateway:8080/api/internal/sse/emit", "/api/internal/sse/emit")
        == "http://gateway:8080/api/internal/sse/emit"
    )
    assert (
        _normalize_gateway_emit_url("http://custom-gw:9000/custom/path", "/api/internal/sse/emit")
        == "http://custom-gw:9000/custom/path"
    )
    assert (
        _normalize_gateway_emit_url("http://gateway:8080", "/api/internal/events/emit")
        == "http://gateway:8080/api/internal/events/emit"
    )
    assert (
        _normalize_gateway_emit_url("not-a-url", "/api/internal/sse/emit")
        == "http://gateway:8080/api/internal/sse/emit"
    )


def test_health_storage_runs_s3_probe_off_event_loop(monkeypatch):
    caller_threads = []
    main_thread = threading.get_ident()

    class FakeS3:
        def list_buckets(self):
            caller_threads.append(threading.get_ident())
            time.sleep(0.05)
            return {"Buckets": [{"Name": "pub"}, {"Name": "priv"}]}

    fake_storage = SimpleNamespace(has_s3=True, _get_s3=lambda: FakeS3())
    monkeypatch.setattr("xiaozhi.services.object_storage.storage_service", fake_storage)
    monkeypatch.setattr("xiaozhi.config.S3_BUCKET_PUBLIC", "pub")
    monkeypatch.setattr("xiaozhi.config.S3_BUCKET_PRIVATE", "priv")
    monkeypatch.setattr("xiaozhi.dependencies.get_current_user", lambda _req: {"role": "admin"})

    client = TestClient(app)
    res = client.get("/health/storage")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "healthy"
    assert body["bucket_public"]["exists"] is True
    assert body["bucket_private"]["exists"] is True
    assert len(caller_threads) == 1
    assert caller_threads[0] != main_thread


def test_health_storage_anonymous_hides_details(monkeypatch):
    class FakeS3:
        def list_buckets(self):
            return {"Buckets": [{"Name": "pub"}, {"Name": "priv"}]}

    fake_storage = SimpleNamespace(has_s3=True, _get_s3=lambda: FakeS3())
    monkeypatch.setattr("xiaozhi.services.object_storage.storage_service", fake_storage)
    monkeypatch.setattr("xiaozhi.config.S3_BUCKET_PUBLIC", "pub")
    monkeypatch.setattr("xiaozhi.config.S3_BUCKET_PRIVATE", "priv")
    monkeypatch.setattr("xiaozhi.dependencies.get_current_user", lambda _req: None)

    client = TestClient(app)
    res = client.get("/health/storage")
    assert res.status_code == 200
    assert res.json() == {"status": "healthy"}
