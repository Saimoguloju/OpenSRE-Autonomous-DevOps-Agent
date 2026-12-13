"""OpenAI (and OpenAI-compatible) provider.

Works with the OpenAI API and any OpenAI-compatible endpoint — Azure OpenAI,
Groq, Together, OpenRouter, or a local Ollama / vLLM server — by setting
``OPENAI_BASE_URL``. The Chat Completions API is the lingua franca all of these
speak.

Structured output uses ``response_format={"type": "json_schema", ...}``.
Compatible servers that don't support it fall back to plain JSON mode with the
schema embedded in the prompt.
"""

import logging
from typing import Optional

from config import config
from llm.base import (
    LLMProvider,
    LLMResponse,
    ProviderNotInstalled,
    schema_instructions,
)

logger = logging.getLogger(__name__)


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self):
        self._client = None

    @property
    def is_mock(self) -> bool:
        return config.openai_api_key == "mock_key"

    @property
    def model(self) -> str:
        return config.openai_model

    def _get_client(self):
        if self._client is None:
            try:
                from openai import OpenAI
            except ImportError as e:  # pragma: no cover - import guard
                raise ProviderNotInstalled(
                    "openai", "openai", "pip install openai"
                ) from e
            # base_url=None lets the SDK use the default OpenAI endpoint.
            self._client = OpenAI(
                api_key=config.openai_api_key,
                base_url=config.openai_base_url or None,
            )
        return self._client

    @staticmethod
    def _create(client, kwargs: dict):
        """chat.completions.create, adapting to the token-limit parameter.

        Newer OpenAI models reject ``max_tokens`` and require
        ``max_completion_tokens``; older models and most OpenAI-compatible
        servers only accept ``max_tokens``.
        """
        try:
            return client.chat.completions.create(**kwargs)
        except Exception as e:
            if "max_completion_tokens" not in str(e) or "max_tokens" not in kwargs:
                raise
            retry = dict(kwargs)
            retry["max_completion_tokens"] = retry.pop("max_tokens")
            return client.chat.completions.create(**retry)

    def _generate(
        self,
        system: str,
        user: str,
        max_tokens: int,
        json_schema: Optional[dict] = None,
    ) -> LLMResponse:
        client = self._get_client()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        kwargs = {
            "model": config.openai_model,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": json_schema},
            }
        try:
            response = self._create(client, kwargs)
        except Exception as e:
            if json_schema is None:
                raise
            # Many OpenAI-compatible servers only support JSON mode.
            logger.info("json_schema response_format rejected (%s); using JSON mode", e)
            messages[1]["content"] = user + schema_instructions(json_schema)
            kwargs["response_format"] = {"type": "json_object"}
            response = self._create(client, kwargs)

        usage = getattr(response, "usage", None)
        return LLMResponse(
            text=response.choices[0].message.content or "",
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            model=config.openai_model,
        )
