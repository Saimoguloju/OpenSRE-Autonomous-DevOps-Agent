"""Provider-agnostic LLM interface used by the OpenSRE agent.

Every provider implements one primitive, ``_generate()``, which returns text
plus token usage and can be asked to emit JSON matching a schema. On top of it
the base class provides:

  • ``complete()``   — plain text (post-mortems)
  • ``generate()``   — text + usage, timed and recorded in Prometheus
  • ``structured()`` — a validated Pydantic object, with one automatic repair
                        retry when the model returns invalid JSON

Add a new provider by subclassing :class:`LLMProvider`, implementing
``_generate`` and registering it in ``llm/__init__.py``.
"""

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Tuple, Type, TypeVar

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MOCK_TEXT = (
    "[MOCK] Offline response — no LLM provider was called "
    "(the API key is set to the mock_key sentinel)."
)


@dataclass
class LLMResponse:
    """Text returned by a provider plus accounting data."""

    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    provider: str = ""
    model: str = ""

    def __add__(self, other: "LLMResponse") -> "LLMResponse":
        return LLMResponse(
            text=other.text,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            latency_s=self.latency_s + other.latency_s,
            provider=other.provider or self.provider,
            model=other.model or self.model,
        )


class StructuredOutputError(RuntimeError):
    """The model did not return valid output for the requested schema."""

    def __init__(self, message: str, response: Optional[LLMResponse] = None):
        super().__init__(message)
        self.response = response


def extract_json(text: str) -> dict:
    """Parse the first JSON object in ``text`` (tolerates code fences/prose)."""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start : end + 1])


class LLMProvider(ABC):
    """Minimal chat-completion interface with structured-output support."""

    #: short identifier, e.g. "anthropic", "openai", "google"
    name: str = "base"

    @property
    def is_mock(self) -> bool:
        """True when configured with the ``mock_key`` sentinel (offline tests)."""
        return False

    @property
    def model(self) -> str:
        """The concrete model id this provider will call."""
        return ""

    @abstractmethod
    def _generate(
        self,
        system: str,
        user: str,
        max_tokens: int,
        json_schema: Optional[dict] = None,
    ) -> LLMResponse:
        """Call the vendor API. When ``json_schema`` is given, the returned
        ``text`` must be a JSON document intended to match it (use the vendor's
        native structured-output feature where available)."""
        ...

    # ── Public API ───────────────────────────────────────────────────────────

    def generate(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        json_schema: Optional[dict] = None,
    ) -> LLMResponse:
        """Call the model, timing it and recording token usage."""
        if self.is_mock:
            return LLMResponse(text=MOCK_TEXT, provider=self.name, model="mock")
        start = time.perf_counter()
        response = self._generate(system, user, max_tokens, json_schema)
        response.latency_s = time.perf_counter() - start
        response.provider = response.provider or self.name
        response.model = response.model or self.model
        _record_usage(response)
        return response

    def complete(self, system: str, user: str, max_tokens: int = 1024) -> str:
        """Return the model's plain-text response."""
        return self.generate(system, user, max_tokens).text

    def structured(
        self,
        system: str,
        user: str,
        output_model: Type[T],
        max_tokens: int = 1024,
    ) -> Tuple[T, LLMResponse]:
        """Return a validated ``output_model`` instance and the usage totals.

        If the first reply doesn't validate, the validation error is sent back
        to the model once ("repair" turn) before giving up.
        """
        if self.is_mock:
            mock = getattr(output_model, "mock", None)
            if mock is None:
                raise StructuredOutputError(
                    f"{output_model.__name__} has no mock() for offline mode"
                )
            return mock(user), LLMResponse(text="", provider=self.name, model="mock")

        schema = output_model.model_json_schema()
        prompt = user
        total = LLMResponse(text="")
        last_error = ""
        for attempt in range(2):
            response = self.generate(system, prompt, max_tokens, json_schema=schema)
            total = total + response
            try:
                return output_model.model_validate(extract_json(response.text)), total
            except (ValueError, ValidationError) as e:
                last_error = str(e)[:1000]
                _record_structured_failure(self.name)
                logger.warning(
                    "Structured output from %s failed validation (attempt %d): %s",
                    self.name,
                    attempt + 1,
                    last_error,
                )
                prompt = (
                    f"{user}\n\nYour previous reply was not valid for the required "
                    f"JSON schema. Error:\n{last_error}\n\nReply again with ONLY a "
                    "JSON object that matches the schema exactly."
                )
        raise StructuredOutputError(
            f"{self.name} returned invalid structured output: {last_error}", total
        )


class ProviderNotInstalled(RuntimeError):
    """Raised when a provider's optional SDK dependency is missing."""

    def __init__(self, provider: str, package: str, install: str):
        super().__init__(
            f"The '{provider}' LLM provider requires the '{package}' package, "
            f"which is not installed. Install it with: {install}"
        )


def schema_instructions(json_schema: dict) -> str:
    """Prompt suffix for providers without native schema enforcement."""
    return (
        "\n\nRespond with ONLY a JSON object (no prose, no code fences) that "
        "validates against this JSON Schema:\n" + json.dumps(json_schema)
    )


def _record_usage(response: LLMResponse) -> None:
    try:
        from agent.metrics import LLM_LATENCY, LLM_TOKENS

        labels = {"provider": response.provider, "model": response.model}
        LLM_TOKENS.labels(direction="input", **labels).inc(response.input_tokens)
        LLM_TOKENS.labels(direction="output", **labels).inc(response.output_tokens)
        LLM_LATENCY.labels(**labels).observe(response.latency_s)
    except Exception:  # pragma: no cover - metrics are best-effort
        pass


def _record_structured_failure(provider: str) -> None:
    try:
        from agent.metrics import LLM_STRUCTURED_FAILURES

        LLM_STRUCTURED_FAILURES.labels(provider=provider).inc()
    except Exception:  # pragma: no cover
        pass
