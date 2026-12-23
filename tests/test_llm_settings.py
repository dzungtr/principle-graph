"""LLM limits are env-backed, validated, and wired through the composition root."""
import pytest

from principle_graph import cli, runtime
from principle_graph.config import ConfigError, Settings

_VARS = {
    "PG_SCAN_MAX_TOKENS": ("scan_max_tokens", 16384),
    "PG_CONSOLIDATION_MAX_TOKENS": ("consolidation_max_tokens", 16384),
    "PG_EXTRACTION_MAX_TOKENS": ("extraction_max_tokens", 16384),
    "PG_LLM_RETRIES": ("llm_retries", 2),
    "PG_LLM_TIMEOUT": ("llm_timeout", 60.0),
    "PG_SCAN_BATCH_SIZE": ("scan_batch_size", 4),
    "PG_CONSOLIDATION_BATCH_SIZE": ("consolidation_batch_size", 80),
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (*_VARS, "PG_REASONING_EFFORT", "MODEL_GATEWAY_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_defaults():
    settings = Settings.from_env()
    for attribute, default in _VARS.values():
        assert getattr(settings, attribute) == default
    assert settings.reasoning_effort == ""
    assert settings.llm_api_key == "local-placeholder"


@pytest.mark.parametrize("name", _VARS)
def test_override(monkeypatch, name):
    monkeypatch.setenv(name, "7")
    assert getattr(Settings.from_env(), _VARS[name][0]) == 7


@pytest.mark.parametrize("name", _VARS)
@pytest.mark.parametrize("value", ["abc", "-1", "nan"])
def test_invalid_numbers_fail_loudly(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


@pytest.mark.parametrize("name", [n for n in _VARS if n != "PG_LLM_RETRIES"])
def test_zero_is_only_valid_for_retries(monkeypatch, name):
    monkeypatch.setenv(name, "0")
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_unknown_reasoning_effort_fails_loudly(monkeypatch):
    monkeypatch.setenv("PG_REASONING_EFFORT", "lots")
    with pytest.raises(ConfigError, match="PG_REASONING_EFFORT"):
        Settings.from_env()


def test_cli_reports_invalid_configuration(monkeypatch, capsys):
    monkeypatch.setenv("PG_LLM_RETRIES", "many")
    assert cli.main(["check"]) == 2
    assert "Invalid configuration: PG_LLM_RETRIES" in capsys.readouterr().err


def test_settings_reach_the_ingest_seams(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = Settings(
        llm_api_key="k", llm_timeout=7, llm_retries=5, reasoning_effort="low",
        scan_max_tokens=1, consolidation_max_tokens=2, extraction_max_tokens=3,
        scan_batch_size=6, consolidation_batch_size=9)
    orchestrator = runtime.build_ingest(settings, object(), None)
    scanner, extractor = orchestrator.scanner, orchestrator.extractor
    client = extractor.client
    assert (client.api_key, client.timeout, client.retries, client.reasoning_effort) == ("k", 7, 5, "low")
    assert (scanner.scan_max_tokens, scanner.consolidation_max_tokens, extractor.max_tokens) == (1, 2, 3)
    assert (scanner.batch_size, scanner.consolidation_batch_size) == (6, 9)
