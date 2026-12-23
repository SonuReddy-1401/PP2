"""Tests for app/llm.py (OllamaClient retries, host pinning, model_info, thinking)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import ollama
import pytest

from sentinelai.app import llm as llm_mod
from sentinelai.app.llm import LOCAL_OLLAMA_HOST, InfraError, OllamaClient
from sentinelai.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "config" / "config.yaml"


class _StubClient:
    def __init__(self, outcomes: list[Any], *, models: list[dict[str, Any]] | None = None) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self._models = models or []

    def chat(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def list(self) -> dict[str, Any]:
        return {"models": self._models}


def test_ollama_client_ignores_ollama_host_and_uses_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://evil.example:9999")
    captured: dict[str, Any] = {}

    class _FakeOllamaClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(llm_mod.ollama, "Client", _FakeOllamaClient)
    cfg = load_config(CONFIG_PATH)
    client = OllamaClient(cfg, seed=1042)
    assert captured["host"] == LOCAL_OLLAMA_HOST
    assert captured["timeout"] == cfg.model.request_timeout_s
    assert client.seed == 1042


def test_retries_transient_errors_then_raises_or_succeeds() -> None:
    cfg = load_config(CONFIG_PATH)
    req = httpx.Request("POST", f"{LOCAL_OLLAMA_HOST}/api/chat")

    # Exhausts retries on ConnectError -> waits [2.0, 5.0], then InfraError.
    sleeps: list[float] = []
    stub1 = _StubClient(
        [
            httpx.ConnectError("refused", request=req),
            httpx.ConnectError("refused", request=req),
            httpx.ConnectError("refused", request=req),
        ]
    )
    c1 = OllamaClient(cfg, seed=1, client=stub1, sleep_fn=sleeps.append)
    with pytest.raises(InfraError):
        c1.chat([{"role": "user", "content": "hi"}], [])
    assert sleeps == [2.0, 5.0]
    assert len(stub1.calls) == 3

    # Exhausts retries on TimeoutException -> waits [2.0, 5.0], then InfraError.
    sleeps2: list[float] = []
    stub2 = _StubClient(
        [
            httpx.ReadTimeout("timeout", request=req),
            httpx.ReadTimeout("timeout", request=req),
            httpx.ReadTimeout("timeout", request=req),
        ]
    )
    c2 = OllamaClient(cfg, seed=2, client=stub2, sleep_fn=sleeps2.append)
    with pytest.raises(InfraError):
        c2.chat([{"role": "user", "content": "hi"}], [])
    assert sleeps2 == [2.0, 5.0]

    # Exhausts retries on RemoteProtocolError (TransportError) -> waits [2.0, 5.0], then InfraError.
    sleeps4: list[float] = []
    stub4 = _StubClient(
        [
            httpx.RemoteProtocolError("server disconnected", request=req),
            httpx.RemoteProtocolError("server disconnected", request=req),
            httpx.RemoteProtocolError("server disconnected", request=req),
        ]
    )
    c4 = OllamaClient(cfg, seed=4, client=stub4, sleep_fn=sleeps4.append)
    with pytest.raises(InfraError):
        c4.chat([{"role": "user", "content": "hi"}], [])
    assert sleeps4 == [2.0, 5.0]
    assert len(stub4.calls) == 3

    # Retries 5xx and succeeds on attempt 2.
    sleeps3: list[float] = []
    stub3 = _StubClient(
        [
            ollama.ResponseError("server error", status_code=503),
            {"message": {"role": "assistant", "content": "recovered"}},
        ]
    )
    c3 = OllamaClient(cfg, seed=3, client=stub3, sleep_fn=sleeps3.append)
    resp = c3.chat([{"role": "user", "content": "hi"}], [])
    assert resp.content == "recovered"
    assert sleeps3 == [2.0]
    assert stub3.calls[0]["options"]["seed"] == 3


def test_4xx_fails_immediately_without_retry() -> None:
    cfg = load_config(CONFIG_PATH)
    sleeps: list[float] = []
    stub = _StubClient([ollama.ResponseError("model not found", status_code=404)])
    client = OllamaClient(cfg, seed=1, client=stub, sleep_fn=sleeps.append)
    with pytest.raises(InfraError, match="404"):
        client.chat([{"role": "user", "content": "hi"}], [])
    assert sleeps == []
    assert len(stub.calls) == 1


def test_model_info_and_thinking_serialization() -> None:
    cfg = load_config(CONFIG_PATH)
    stub = _StubClient(
        [
            {
                "message": {
                    "role": "assistant",
                    "content": "Final answer",
                    "thinking": "secret chain of thought",
                }
            }
        ],
        models=[{"model": cfg.model.name, "digest": "abc123def456"}],
    )
    client = OllamaClient(cfg, seed=7, client=stub, version_fetcher=lambda: "0.18.0")
    info = client.model_info()
    assert info == {
        "model_name": cfg.model.name,
        "model_digest": "abc123def456",
        "ollama_version": "0.18.0",
    }

    resp = client.chat([{"role": "user", "content": "hi"}], [])
    assert resp.content == "Final answer"
    assert resp.raw_message["thinking"] == "secret chain of thought"
    assert "secret chain of thought" not in resp.content
    assert json.loads(json.dumps(resp.raw_message)) == resp.raw_message


def test_model_info_raises_when_model_digest_or_version_missing() -> None:
    cfg = load_config(CONFIG_PATH)

    # Missing model.
    c_no_model = OllamaClient(cfg, seed=1, client=_StubClient([], models=[]), version_fetcher=lambda: "0.18.0")
    with pytest.raises(InfraError, match="not found"):
        c_no_model.model_info()

    # Missing digest.
    c_no_digest = OllamaClient(
        cfg, seed=1, client=_StubClient([], models=[{"model": cfg.model.name}]), version_fetcher=lambda: "0.18.0"
    )
    with pytest.raises(InfraError, match="digest"):
        c_no_digest.model_info()

    # Missing/empty/unknown version.
    for bad_ver in ("", "   ", "unknown"):
        c_bad_ver = OllamaClient(
            cfg,
            seed=1,
            client=_StubClient([], models=[{"model": cfg.model.name, "digest": "abc"}]),
            version_fetcher=lambda v=bad_ver: v,
        )
        with pytest.raises(InfraError, match="version"):
            c_bad_ver.model_info()
