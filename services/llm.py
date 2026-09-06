"""Shared LangChain LLM construction helpers."""

from __future__ import annotations

import json
from typing import Any, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from config import Settings, get_settings, secret_value

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def create_chat_model(settings: Settings | None = None) -> BaseChatModel:
    """Create the configured chat model for live agent execution."""

    resolved_settings = settings or get_settings()
    if resolved_settings.llm_provider == "openai":
        api_key = secret_value(resolved_settings.openai_api_key)
        if api_key is None:
            raise ValueError(
                "OPENAI_API_KEY is required when LLM_PROVIDER=openai and the "
                "LLM agent mock is disabled"
            )
        return ChatOpenAI(
            model=resolved_settings.openai_model,
            temperature=resolved_settings.openai_temperature,
            api_key=api_key,
        )

    if resolved_settings.llm_provider == "ollama":
        return ChatOllama(
            model=resolved_settings.ollama_model,
            base_url=str(resolved_settings.ollama_base_url).rstrip("/"),
            temperature=resolved_settings.openai_temperature,
            client_kwargs={
                "timeout": resolved_settings.ollama_request_timeout_seconds,
            },
        )

    raise ValueError(f"Unsupported LLM_PROVIDER={resolved_settings.llm_provider!r}")


def create_structured_llm(
    schema: type[SchemaT],
    settings: Settings | None = None,
) -> Any:
    """Create a configured chat model constrained to a Pydantic output schema."""

    resolved_settings = settings or get_settings()
    chat_model = create_chat_model(settings=resolved_settings)
    if resolved_settings.llm_provider == "ollama":
        return chat_model.with_structured_output(schema, method="json_mode")
    return chat_model.with_structured_output(schema)


def structured_output_instructions(schema: type[SchemaT]) -> str:
    """Return compact prompt instructions for JSON-mode local models."""

    return (
        "Return a single JSON object that validates against this Pydantic JSON "
        "schema. Do not wrap the response in Markdown and do not include any "
        "commentary outside the JSON object.\n"
        f"{json.dumps(schema.model_json_schema(), indent=2)}"
    )
