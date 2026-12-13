"""Anthropic Claude provider (the OpenSRE default).

Structured output uses forced tool use: the schema is supplied as a tool's
``input_schema`` and ``tool_choice`` forces Claude to call it, so the reply is
always a JSON object shaped by the schema.
"""

import json
import logging
from typing import Optional

from config import config
from llm.base import LLMProvider, LLMResponse, ProviderNotInstalled

logger = logging.getLogger(__name__)

_TOOL_NAME = "submit_result"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self):
        self._client = None

    @property
    def is_mock(self) -> bool:
        return config.anthropic_api_key == "mock_key"

    @property
    def model(self) -> str:
        return config.model

    def _get_client(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - import guard
                raise ProviderNotInstalled(
                    "anthropic", "anthropic", "pip install anthropic"
                ) from e
            self._client = anthropic.Anthropic(api_key=config.anthropic_api_key)
        return self._client

    def _generate(
        self,
        system: str,
        user: str,
        max_tokens: int,
        json_schema: Optional[dict] = None,
    ) -> LLMResponse:
        kwargs = {
            "model": config.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if json_schema is not None:
            kwargs["tools"] = [
                {
                    "name": _TOOL_NAME,
                    "description": "Submit the final result in the required format.",
                    "input_schema": json_schema,
                }
            ]
            kwargs["tool_choice"] = {"type": "tool", "name": _TOOL_NAME}

        response = self._get_client().messages.create(**kwargs)

        text = ""
        for block in response.content:
            if getattr(block, "type", "") == "tool_use":
                text = json.dumps(block.input)
                break
            if getattr(block, "type", "") == "text":
                text += block.text

        usage = getattr(response, "usage", None)
        return LLMResponse(
            text=text,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            model=config.model,
        )
