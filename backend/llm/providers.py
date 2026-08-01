"""Pluggable LLM providers.

Every provider implements the same tiny interface:

    provider.complete(system: str, user: str) -> str
    provider.available() -> bool

Nothing here depends on a vendor SDK - plain HTTP via httpx - so switching
between a local Ollama model and a cloud API is a one-line env change.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import httpx

from ..config import settings


class LLMError(RuntimeError):
    pass


class LLMProvider:
    name = "base"
    model = ""

    def available(self) -> bool:  # pragma: no cover - overridden
        return False

    def complete(self, system: str, user: str) -> str:  # pragma: no cover
        raise NotImplementedError

    # -- helpers shared by all providers ------------------------------------
    def complete_json(self, system: str, user: str) -> Any:
        """Complete and coerce the answer into JSON, tolerating markdown fences."""
        raw = self.complete(system + "\n\nRespond with JSON only. No prose, no markdown fences.", user)
        return extract_json(raw)

    def complete_code(self, system: str, user: str) -> str:
        raw = self.complete(system, user)
        return extract_code(raw)


# ---------------------------------------------------------------------------
# Ollama - local, offline, no API key
# ---------------------------------------------------------------------------
class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(self) -> None:
        self.base_url = settings.ollama_base_url
        self.model = settings.ollama_model

    def available(self) -> bool:
        try:
            r = httpx.get(f"{self.base_url}/api/tags", timeout=5)
            if r.status_code != 200:
                return False
            tags = [m.get("name", "") for m in r.json().get("models", [])]
            # accept an exact match or the same model family (":latest" etc.)
            base = self.model.split(":")[0]
            return any(t == self.model or t.split(":")[0] == base for t in tags) or bool(tags)
        except Exception:
            return False

    def complete(self, system: str, user: str) -> str:
        payload = {
            "model": self.model,
            "stream": False,
            "options": {"temperature": 0.1, "num_ctx": 8192},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            r = httpx.post(
                f"{self.base_url}/api/chat", json=payload, timeout=settings.llm_timeout
            )
            r.raise_for_status()
        except Exception as exc:
            raise LLMError(f"Ollama request failed: {exc}") from exc
        return r.json().get("message", {}).get("content", "")


# ---------------------------------------------------------------------------
# Anthropic
# ---------------------------------------------------------------------------
class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self) -> None:
        self.api_key = settings.anthropic_api_key
        self.model = settings.anthropic_model

    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, system: str, user: str) -> str:
        if not self.api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")
        payload = {
            "model": self.model,
            "max_tokens": 8000,
            "temperature": 0.1,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        try:
            r = httpx.post(
                "https://api.anthropic.com/v1/messages",
                json=payload,
                timeout=settings.llm_timeout,
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
            )
            r.raise_for_status()
        except Exception as exc:
            raise LLMError(f"Anthropic request failed: {exc}") from exc
        blocks: List[Dict[str, Any]] = r.json().get("content", [])
        return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")


# ---------------------------------------------------------------------------
# OpenAI (also covers any OpenAI-compatible server: vLLM, LM Studio, LiteLLM)
# ---------------------------------------------------------------------------
class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self) -> None:
        self.api_key = settings.openai_api_key
        self.base_url = settings.openai_base_url
        self.model = settings.openai_model

    def available(self) -> bool:
        return bool(self.api_key) or "localhost" in self.base_url or "127.0.0.1" in self.base_url

    def complete(self, system: str, user: str) -> str:
        payload = {
            "model": self.model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            r = httpx.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                timeout=settings.llm_timeout,
                headers={
                    "Authorization": f"Bearer {self.api_key or 'not-needed'}",
                    "Content-Type": "application/json",
                },
            )
            r.raise_for_status()
        except Exception as exc:
            raise LLMError(f"OpenAI request failed: {exc}") from exc
        return r.json()["choices"][0]["message"]["content"]


class NullProvider(LLMProvider):
    """Explicitly disables the LLM - the deterministic engine handles everything."""

    name = "none"
    model = "rule-based"

    def available(self) -> bool:
        return False

    def complete(self, system: str, user: str) -> str:
        raise LLMError("LLM disabled (LLM_PROVIDER=none)")


_REGISTRY = {
    "ollama": OllamaProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "none": NullProvider,
}


def get_provider(name: Optional[str] = None) -> LLMProvider:
    key = (name or settings.provider or "none").strip().lower()
    cls = _REGISTRY.get(key, NullProvider)
    return cls()


# ---------------------------------------------------------------------------
# Output cleaning
# ---------------------------------------------------------------------------
_FENCE = re.compile(r"```(?:[a-zA-Z]+)?\s*(.*?)```", re.S)


def strip_fences(text: str) -> str:
    m = _FENCE.search(text or "")
    return (m.group(1) if m else (text or "")).strip()


def extract_code(text: str) -> str:
    """Pull TypeScript out of a model answer."""
    cleaned = strip_fences(text)
    # Some models prepend a sentence before the code; cut to the first import/test.
    for anchor in ("import ", "const { test", "test.describe", "test("):
        idx = cleaned.find(anchor)
        if idx > 0:
            cleaned = cleaned[idx:]
            break
    return cleaned.strip()


def extract_json(text: str) -> Any:
    """Best-effort JSON extraction from a chatty model."""
    cleaned = strip_fences(text)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    # find the outermost {...} or [...]
    for opener, closer in (("[", "]"), ("{", "}")):
        start = cleaned.find(opener)
        end = cleaned.rfind(closer)
        if start != -1 and end > start:
            chunk = cleaned[start : end + 1]
            try:
                return json.loads(chunk)
            except Exception:
                # trailing-comma repair
                try:
                    return json.loads(re.sub(r",\s*([}\]])", r"\1", chunk))
                except Exception:
                    continue
    raise LLMError("Could not parse JSON from model output")
