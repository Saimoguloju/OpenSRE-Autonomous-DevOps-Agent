"""Tests for configuration parsing and validation."""

import pytest

from config import Config


def test_validate_requires_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cfg = Config()
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        cfg.validate()


def test_validate_passes_with_api_key_and_console_fallback(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("SIMULATION_MODE", "true")
    # No channels configured -> warns but does not raise.
    Config().validate()


def test_real_mode_without_db_url_warns_and_disables_db_monitor(monkeypatch, caplog):
    # Kubernetes-only deployments must not be blocked by a missing DATABASE_URL.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("SIMULATION_MODE", "false")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    cfg = Config()
    with caplog.at_level("WARNING", logger="opensre.config"):
        cfg.validate()
    assert "DATABASE_URL" in caplog.text
    assert cfg.database_monitoring_enabled is False


def test_validate_openai_provider_requires_openai_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Config().validate()


def test_validate_openai_provider_passes_with_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("SIMULATION_MODE", "true")
    Config().validate()


def test_validate_google_provider_requires_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="GOOGLE_API_KEY"):
        Config().validate()


def test_validate_unknown_provider_raises(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "bogus")
    with pytest.raises(ValueError, match="Unknown LLM_PROVIDER"):
        Config().validate()


def test_llm_provider_defaults_to_anthropic(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert Config().llm_provider == "anthropic"


def test_whatsapp_recipients_parsing(monkeypatch):
    monkeypatch.setenv("WHATSAPP_ALERT_NUMBERS", "whatsapp:+1111, whatsapp:+2222 , ")
    cfg = Config()
    assert cfg.whatsapp_recipients == ["whatsapp:+1111", "whatsapp:+2222"]


def test_whatsapp_recipients_empty(monkeypatch):
    monkeypatch.delenv("WHATSAPP_ALERT_NUMBERS", raising=False)
    assert Config().whatsapp_recipients == []


def test_auto_remediate_defaults_off(monkeypatch):
    monkeypatch.delenv("AUTO_REMEDIATE", raising=False)
    assert Config().auto_remediate is False


def test_auto_remediate_enabled(monkeypatch):
    monkeypatch.setenv("AUTO_REMEDIATE", "true")
    assert Config().auto_remediate is True


def test_auto_approve_min_confidence_default(monkeypatch):
    monkeypatch.delenv("AUTO_APPROVE_MIN_CONFIDENCE", raising=False)
    assert Config().auto_approve_min_confidence == 80


def test_threshold_defaults(monkeypatch):
    for var in ("CPU_THRESHOLD_PCT", "MEMORY_THRESHOLD_PCT", "POLL_INTERVAL_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    cfg = Config()
    assert cfg.cpu_threshold_pct == 85
    assert cfg.memory_threshold_pct == 90
    assert cfg.poll_interval_seconds == 30
