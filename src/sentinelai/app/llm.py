"""Local Ollama chat client wrapper with targeted retries and FakeLLM."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Sequence

import httpx
import ollama
from pydantic import ValidationError

from sentinelai.config import AppConfig

LOCAL_OLLAMA_HOST = "http://127.0.0.1:11434"
RETRY_DELAYS_S: tuple[float, ...] = (2.0, 5.0)


class InfraError(RuntimeError):
    """Raised when the local Ollama server fails or rejects a request."""


@dataclass(frozen=True)
class ToolCallReq:
    """Single tool call proposed by an LLM message."""

    name: str
    arguments: Any


@dataclass(frozen=True)
class LLMResponse:
    """Normalized, JSON-serialisable response from one LLM chat call."""

    content: str
    tool_calls: list[ToolCallReq]
    raw_message: dict[str, Any]


def _serialize_message(msg: Any) -> tuple[str, list[ToolCallReq], dict[str, Any]]:
    """Convert an Ollama Message object or dict into JSON-serialisable form."""
    if isinstance(msg, dict):
        role = str(msg.get("role", "assistant"))
        content = msg.get("content") or ""
        thinking = msg.get("thinking")
        raw_calls = msg.get("tool_calls") or []
    else:
        role = str(getattr(msg, "role", "assistant"))
        content = getattr(msg, "content", None) or ""
        thinking = getattr(msg, "thinking", None)
        raw_calls = getattr(msg, "tool_calls", None) or []

    parsed_calls: list[ToolCallReq] = []
    serial_calls: list[dict[str, Any]] = []
    for tc in raw_calls:
        if isinstance(tc, dict):
            fn = tc.get("function") or {}
            name = str(fn.get("name", ""))
            args = fn.get("arguments")
        else:
            fn = getattr(tc, "function", None)
            name = str(getattr(fn, "name", "")) if fn is not None else ""
            args = getattr(fn, "arguments", None) if fn is not None else None
        parsed_calls.append(ToolCallReq(name=name, arguments=args))
        serial_calls.append({"function": {"name": name, "arguments": args}})

    raw_msg: dict[str, Any] = {"role": role, "content": str(content)}
    if thinking is not None:
        raw_msg["thinking"] = str(thinking)
    if serial_calls:
        raw_msg["tool_calls"] = serial_calls

    return str(content), parsed_calls, raw_msg


def _fetch_ollama_version(timeout_s: int) -> str:
    """Read Ollama server version from the fixed local endpoint via urllib."""
    url = f"{LOCAL_OLLAMA_HOST}/api/version"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        version = payload.get("version")
        if not version or not str(version).strip():
            raise InfraError(f"Ollama version missing in response from {url}.")
        return str(version).strip()
    except InfraError:
        raise
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise InfraError(f"Failed to read Ollama version from {url}: {exc}") from exc


class OllamaClient:
    """Wrapper around ``ollama.Client`` pinned to ``http://127.0.0.1:11434``."""

    def __init__(
        self,
        config: AppConfig,
        seed: int,
        *,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        version_fetcher: Callable[[], str] | None = None,
    ) -> None:
        self._config = config
        self.seed = seed
        self._sleep = sleep_fn
        self._version_fetcher = version_fetcher or (
            lambda: _fetch_ollama_version(config.model.request_timeout_s)
        )
        # Pin explicitly to LOCAL_OLLAMA_HOST so OLLAMA_HOST env var is ignored.
        self._client = (
            client
            if client is not None
            else ollama.Client(
                host=LOCAL_OLLAMA_HOST,
                timeout=config.model.request_timeout_s,
            )
        )

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        """Send one chat turn with targeted retries (2s, 5s) on transient errors."""
        options = {
            "temperature": self._config.model.temperature,
            "seed": self.seed,
            "num_ctx": self._config.model.num_ctx,
        }
        attempts = len(RETRY_DELAYS_S) + 1

        for attempt in range(attempts):
            try:
                resp = self._client.chat(
                    model=self._config.model.name,
                    messages=list(messages),
                    tools=list(tools),
                    options=options,
                    think=self._config.model.think,
                )
                msg = resp.get("message") if isinstance(resp, dict) else resp.message
                content, calls, raw_msg = _serialize_message(msg)
                return LLMResponse(content=content, tool_calls=calls, raw_message=raw_msg)
            except (ollama.RequestError, ValidationError) as exc:
                raise InfraError(f"Ollama request/validation error: {exc}") from exc
            except ollama.ResponseError as exc:
                status = getattr(exc, "status_code", None)
                if status is not None and 500 <= status < 600 and attempt < len(RETRY_DELAYS_S):
                    self._sleep(RETRY_DELAYS_S[attempt])
                    continue
                raise InfraError(f"Ollama API error (status={status}): {exc}") from exc
            except (
                httpx.TransportError,
                ConnectionError,
                TimeoutError,
            ) as exc:
                if attempt < len(RETRY_DELAYS_S):
                    self._sleep(RETRY_DELAYS_S[attempt])
                    continue
                raise InfraError(
                    f"Ollama connection/timeout error after {attempts} attempts: {exc}"
                ) from exc

        raise InfraError("Ollama chat failed after retries.")

    def model_info(self) -> dict[str, str]:
        """Return model name, digest from ``client.list()``, and Ollama version.

        Raises ``InfraError`` if the model, its digest, or the Ollama version
        is missing. Never returns ``"unknown"``.
        """
        target = self._config.model.name
        digest: str | None = None
        found_model = False
        try:
            listing = self._client.list()
            models = listing.get("models", []) if isinstance(listing, dict) else listing.models
            for item in models:
                name = (
                    item.get("model") or item.get("name")
                    if isinstance(item, dict)
                    else getattr(item, "model", None) or getattr(item, "name", None)
                )
                if name == target:
                    found_model = True
                    item_digest = (
                        item.get("digest")
                        if isinstance(item, dict)
                        else getattr(item, "digest", None)
                    )
                    if item_digest and str(item_digest).strip():
                        digest = str(item_digest).strip()
                    break
        except InfraError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise InfraError(f"Failed to query Ollama model list: {exc}") from exc

        if not found_model:
            raise InfraError(f"Model '{target}' not found in local Ollama model list.")
        if not digest:
            raise InfraError(f"Model '{target}' is missing a digest in Ollama response.")

        version = self._version_fetcher()
        if not version or not str(version).strip() or str(version).strip().lower() == "unknown":
            raise InfraError("Ollama version is missing or empty.")

        return {
            "model_name": target,
            "model_digest": digest,
            "ollama_version": str(version).strip(),
        }


class FakeLLM:
    """Deterministic scripted LLM client for unit tests."""

    def __init__(self, script: Sequence[LLMResponse | Exception]) -> None:
        self._script = list(script)
        self._index = 0
        self.calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []

    def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> LLMResponse:
        """Record call inputs and return the next scripted response or raise."""
        self.calls.append((json.loads(json.dumps(list(messages))), json.loads(json.dumps(list(tools)))))
        if self._index >= len(self._script):
            raise AssertionError("FakeLLM script exhausted unexpectedly.")
        item = self._script[self._index]
        self._index += 1
        if isinstance(item, Exception):
            raise item
        return item
