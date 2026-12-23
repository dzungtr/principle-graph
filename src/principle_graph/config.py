"""Environment-backed configuration for the local graph service."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass


def _env_float(name: str, default: float) -> float:
    """Parse a float env var, falling back to *default* when unset or invalid."""
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if 0.0 < value <= 1.0 else default


# Values the gateway accepts for ``reasoning_effort``; unset sends none.
REASONING_EFFORTS = ("max", "xhigh", "high", "medium", "low", "minimal", "none")


class ConfigError(ValueError):
    """An env var holds a value that cannot be used."""


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    """Parse an integer env var; unset or blank gives *default*, bad values raise."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = None
    if value is None or value < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}, got {raw!r}")
    return value


def _env_seconds(name: str, default: float) -> float:
    """Parse a positive duration env var; unset or blank gives *default*, bad values raise."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0.0
    if not (math.isfinite(value) and value > 0):
        raise ConfigError(f"{name} must be a number of seconds > 0, got {raw!r}")
    return value


def _env_reasoning_effort(name: str) -> str:
    raw = os.getenv(name, "").strip()
    if raw and raw not in REASONING_EFFORTS:
        raise ConfigError(f"{name} must be one of {', '.join(REASONING_EFFORTS)}, got {raw!r}")
    return raw


@dataclass(frozen=True)
class Settings:
    uri: str = "bolt://localhost:7687"
    user: str = "neo4j"
    password: str = "principlegraph"
    database: str = "neo4j"
    llm_base_url: str = "http://localhost:8000"
    llm_model: str = "z-ai/glm-5.3-flash"
    llm_api_key: str = "local-placeholder"
    llm_timeout: float = 60.0
    # Extra attempts after an unusable reply (see llm_gateway).
    llm_retries: int = 2
    reasoning_effort: str = ""
    scan_max_tokens: int = 16384
    consolidation_max_tokens: int = 16384
    extraction_max_tokens: int = 16384
    # Chunks per scan call, and candidates per consolidation call.
    scan_batch_size: int = 4
    consolidation_batch_size: int = 80
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "bge-m3"
    # Mirrors fanout.QUERY_SEED_SIMILARITY; pinned equal by test.
    query_seed_similarity: float = 0.60
    rejected_log_path: str = ".pg/rejected.jsonl"
    # Repeat-extraction behavior for re-ingested claims (PRD #57): keep-first
    # (default) or refresh. Validated by ledger.resolve_repeat_mode at the
    # write boundary; invalid PG_REPEAT_MODE fails fast on `pg ingest`.
    repeat_mode: str = "keep-first"
    # ADR-0006 novelty gate: pinned Jev model via the OpenRouter Decisions API.
    jev_base_url: str = "https://openrouter.ai/api/alpha/decisions"
    jev_model: str = "typesafe/jev-1.13"
    jev_timeout: float = 10.0

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            uri=os.getenv("NEO4J_URI", cls.uri),
            user=os.getenv("NEO4J_USER", cls.user),
            password=os.getenv("NEO4J_PASSWORD", cls.password),
            database=os.getenv("NEO4J_DATABASE", cls.database),
            llm_base_url=os.getenv("MODEL_GATEWAY_URL", os.getenv("APERTURE_BASE_URL", cls.llm_base_url)),
            llm_model=os.getenv("LLM_MODEL", os.getenv("MODEL_GATEWAY_MODEL", cls.llm_model)),
            llm_api_key=os.getenv("MODEL_GATEWAY_API_KEY") or cls.llm_api_key,
            llm_timeout=_env_seconds("PG_LLM_TIMEOUT", cls.llm_timeout),
            llm_retries=_env_int("PG_LLM_RETRIES", cls.llm_retries, minimum=0),
            reasoning_effort=_env_reasoning_effort("PG_REASONING_EFFORT"),
            scan_max_tokens=_env_int("PG_SCAN_MAX_TOKENS", cls.scan_max_tokens),
            consolidation_max_tokens=_env_int(
                "PG_CONSOLIDATION_MAX_TOKENS", cls.consolidation_max_tokens),
            extraction_max_tokens=_env_int("PG_EXTRACTION_MAX_TOKENS", cls.extraction_max_tokens),
            scan_batch_size=_env_int("PG_SCAN_BATCH_SIZE", cls.scan_batch_size),
            consolidation_batch_size=_env_int(
                "PG_CONSOLIDATION_BATCH_SIZE", cls.consolidation_batch_size),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", cls.ollama_base_url),
            ollama_model=os.getenv("OLLAMA_MODEL", cls.ollama_model),
            query_seed_similarity=_env_float("PG_QUERY_SEED_SIMILARITY", cls.query_seed_similarity),
            rejected_log_path=os.getenv("PG_REJECTED_LOG_PATH", cls.rejected_log_path),
            repeat_mode=os.getenv("PG_REPEAT_MODE", cls.repeat_mode),
            jev_base_url=os.getenv("PG_JEV_BASE_URL", cls.jev_base_url),
            jev_model=os.getenv("PG_JEV_MODEL", cls.jev_model),
            jev_timeout=float(os.getenv("PG_JEV_TIMEOUT", cls.jev_timeout)),
        )