"""Google Gemini provider (via the google-genai SDK).

Structured output uses JSON response mode with the schema embedded in the
prompt; the base class validates the result and retries once on failure.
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


class GoogleProvider(LLMProvider):
    name = "google"

    def __init__(self):
        self._client = None

    @property
    def is_mock(self) -> bool:
        return config.google_api_key == "mock_key"

    @property
    def model(self) -> str:
        return config.google_model

    def _get_client(self):
        if self._client is None:
            try:
                from google import genai
            except ImportError as e:  # pragma: no cover - import guard
                raise ProviderNotInstalled(
                    "google", "google-genai", "pip install google-genai"
                ) from e
            self._client = genai.Client(api_key=config.google_api_key)
        return self._client

    def _generate(
        self,
        system: str,
        user: str,
        max_tokens: int,
        json_schema: Optional[dict] = None,
    ) -> LLMResponse:
        client = self._get_client()
        from google.genai import types

        gen_config = {"system_instruction": system, "max_output_tokens": max_tokens}
        contents = user
        if json_schema is not None:
            gen_config["response_mime_type"] = "application/json"
            contents = user + schema_instructions(json_schema)

        response = client.models.generate_content(
            model=config.google_model,
            contents=contents,
            config=types.GenerateContentConfig(**gen_config),
        )
        usage = getattr(response, "usage_metadata", None)
        return LLMResponse(
            text=response.text or "",
            input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage, "candidates_token_count", 0) or 0,
            model=config.google_model,
        )
