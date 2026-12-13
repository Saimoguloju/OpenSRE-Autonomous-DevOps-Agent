"""Provider structured-output paths, exercised against fake SDK clients.

These verify the exact request each vendor receives (forced tool use for
Claude, json_schema for OpenAI), response parsing, token accounting, the
repair retry, and the compatibility fallbacks — without network access.
"""

import json
from types import SimpleNamespace

import pytest

from agent.metrics import LLM_STRUCTURED_FAILURES, LLM_TOKENS
from agent.schemas import AuditVerdict
from config import config
from llm.anthropic_provider import AnthropicProvider
from llm.base import StructuredOutputError, extract_json
from llm.openai_provider import OpenAIProvider

_VALID = {
    "confidence_score": 72,
    "planned_action_addresses_root_cause": True,
    "safe_to_automate": False,
    "critique": "Plausible, but evidence is thin.",
}


# ── Anthropic ────────────────────────────────────────────────────────────────


class _FakeAnthropicMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.replies.pop(0)


def _anthropic_reply(block, input_tokens=120, output_tokens=30):
    return SimpleNamespace(
        content=[block],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _tool_use(payload):
    return SimpleNamespace(type="tool_use", input=payload)


def _text(text):
    return SimpleNamespace(type="text", text=text)


@pytest.fixture
def anthropic(monkeypatch):
    monkeypatch.setattr(config, "anthropic_api_key", "sk-ant-test")
    monkeypatch.setattr(config, "model", "claude-test")
    provider = AnthropicProvider()

    def install(*replies):
        fake = _FakeAnthropicMessages(replies)
        provider._client = SimpleNamespace(messages=fake)
        return fake

    return provider, install


def test_anthropic_structured_uses_forced_tool_and_counts_tokens(anthropic):
    provider, install = anthropic
    fake = install(_anthropic_reply(_tool_use(_VALID)))
    counter = LLM_TOKENS.labels(
        provider="anthropic", model="claude-test", direction="input"
    )
    before = counter._value.get()

    verdict, usage = provider.structured("sys", "user", AuditVerdict)

    assert verdict == AuditVerdict(**_VALID)
    call = fake.calls[0]
    assert call["model"] == "claude-test"
    assert call["tool_choice"] == {"type": "tool", "name": "submit_result"}
    assert call["tools"][0]["input_schema"] == AuditVerdict.model_json_schema()
    assert (usage.input_tokens, usage.output_tokens) == (120, 30)
    assert counter._value.get() == before + 120


def test_structured_repairs_once_after_invalid_reply(anthropic):
    provider, install = anthropic
    bad = dict(_VALID, confidence_score=250)  # violates le=100
    fake = install(
        _anthropic_reply(_tool_use(bad)), _anthropic_reply(_tool_use(_VALID))
    )
    failures = LLM_STRUCTURED_FAILURES.labels(provider="anthropic")
    before = failures._value.get()

    verdict, usage = provider.structured("sys", "user", AuditVerdict)

    assert verdict.confidence_score == 72
    assert len(fake.calls) == 2
    assert "not valid" in fake.calls[1]["messages"][0]["content"]
    assert usage.input_tokens == 240  # both attempts are accounted for
    assert failures._value.get() == before + 1


def test_structured_raises_after_second_failure_with_usage(anthropic):
    provider, install = anthropic
    install(
        _anthropic_reply(_text("no json here")), _anthropic_reply(_text("still none"))
    )
    with pytest.raises(StructuredOutputError) as exc:
        provider.structured("sys", "user", AuditVerdict)
    assert exc.value.response.input_tokens == 240


def test_mock_key_never_calls_the_client(monkeypatch):
    monkeypatch.setattr(config, "anthropic_api_key", "mock_key")
    provider = AnthropicProvider()
    provider._client = SimpleNamespace(messages=None)  # would crash if used
    verdict, usage = provider.structured("sys", "user", AuditVerdict)
    assert verdict.critique.startswith("[MOCK AUDIT]")
    assert usage.input_tokens == 0


# ── OpenAI ───────────────────────────────────────────────────────────────────


class _FakeCompletions:
    def __init__(self, behaviours):
        self.behaviours = list(behaviours)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.behaviours.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))],
            usage=SimpleNamespace(prompt_tokens=90, completion_tokens=25),
        )


@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setattr(config, "openai_api_key", "sk-test")
    monkeypatch.setattr(config, "openai_model", "gpt-test")
    provider = OpenAIProvider()

    def install(*behaviours):
        fake = _FakeCompletions(behaviours)
        provider._client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
        return fake

    return provider, install


def test_openai_structured_sends_json_schema(openai):
    provider, install = openai
    fake = install(json.dumps(_VALID))
    verdict, usage = provider.structured("sys", "user", AuditVerdict)
    assert verdict.confidence_score == 72
    rf = fake.calls[0]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["schema"] == AuditVerdict.model_json_schema()
    assert fake.calls[0]["messages"][0] == {"role": "system", "content": "sys"}
    assert (usage.input_tokens, usage.output_tokens) == (90, 25)


def test_openai_falls_back_to_json_mode_for_compatible_servers(openai):
    provider, install = openai
    fake = install(
        RuntimeError("response_format json_schema unsupported"), json.dumps(_VALID)
    )
    verdict, _ = provider.structured("sys", "user", AuditVerdict)
    assert verdict.safe_to_automate is False
    assert fake.calls[1]["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in fake.calls[1]["messages"][1]["content"]


def test_openai_retries_with_max_completion_tokens(openai):
    provider, install = openai
    fake = install(
        RuntimeError(
            "Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens'."
        ),
        "plain answer",
    )
    assert provider.complete("sys", "user", max_tokens=64) == "plain answer"
    assert "max_tokens" not in fake.calls[1]
    assert fake.calls[1]["max_completion_tokens"] == 64


# ── JSON extraction ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw",
    [
        '{"a": 1}',
        '```json\n{"a": 1}\n```',
        'Sure! Here is the result:\n{"a": 1}\nHope that helps.',
    ],
)
def test_extract_json_tolerates_wrappers(raw):
    assert extract_json(raw) == {"a": 1}


def test_extract_json_rejects_non_json():
    with pytest.raises(ValueError):
        extract_json("no braces at all")
