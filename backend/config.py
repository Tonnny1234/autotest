"""Central configuration, loaded from environment / .env."""
from __future__ import annotations

import os
from pathlib import Path

try:  # optional dependency
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


class Settings:
    # --- LLM ---
    provider: str = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
    llm_timeout: int = _int("LLM_TIMEOUT", 180)
    llm_fallback: bool = _bool("LLM_FALLBACK", True)
    llm_write_code: bool = _bool("LLM_WRITE_CODE", True)

    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")

    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5")

    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # --- Runner ---
    headless: bool = _bool("HEADLESS", True)
    browser: str = os.getenv("BROWSER", "chromium")
    test_timeout_ms: int = _int("TEST_TIMEOUT_MS", 60_000)

    # --- Paths ---
    runs_dir: Path = Path(os.getenv("RUNS_DIR", ROOT / "runs")).resolve()
    runner_dir: Path = ROOT / "runner"
    frontend_dir: Path = ROOT / "frontend"

    def model_name(self) -> str:
        return {
            "ollama": self.ollama_model,
            "anthropic": self.anthropic_model,
            "openai": self.openai_model,
        }.get(self.provider, "rule-based")


settings = Settings()
settings.runs_dir.mkdir(parents=True, exist_ok=True)
