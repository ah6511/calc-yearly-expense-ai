"""Instructor-backed LLM client factory supporting OpenAI, Claude, AWS Bedrock, and Google Gemini."""

from typing import Any, TypeVar

import anthropic
import instructor
from google import genai
from google.genai import types as genai_types
from openai import OpenAI
from pydantic import BaseModel

from expense_ai.config import Settings, get_settings
from expense_ai.llm.base import LLMClient

T = TypeVar("T", bound=BaseModel)


class InstructorLLMClient(LLMClient):
    """Structured LLM client backed by the `instructor` library."""

    def __init__(self, settings: Settings | None = None, provider: str | None = None) -> None:
        self.settings = settings or get_settings()
        self.provider = (provider or self.settings.llm_provider).lower()
        self.client = self._initialize_client()

    def _initialize_client(self) -> Any:
        match self.provider:
            case "openai":
                api_key = (
                    self.settings.openai_api_key.get_secret_value()
                    if self.settings.openai_api_key
                    else None
                )
                return instructor.from_openai(
                    OpenAI(api_key=api_key),
                    mode=instructor.Mode.JSON_SCHEMA,
                )
            case "claude":
                api_key = (
                    self.settings.claude_api_key.get_secret_value()
                    if self.settings.claude_api_key
                    else None
                )
                return instructor.from_anthropic(anthropic.Anthropic(api_key=api_key))
            case "bedrock":
                import boto3

                client_kwargs: dict[str, Any] = {
                    "service_name": "bedrock-runtime",
                    "region_name": self.settings.aws_region,
                }
                if self.settings.aws_access_key_id:
                    client_kwargs["aws_access_key_id"] = self.settings.aws_access_key_id
                if self.settings.aws_secret_access_key:
                    client_kwargs["aws_secret_access_key"] = (
                        self.settings.aws_secret_access_key.get_secret_value()
                    )
                if self.settings.aws_session_token:
                    client_kwargs["aws_session_token"] = (
                        self.settings.aws_session_token.get_secret_value()
                    )
                return instructor.from_bedrock(boto3.client(**client_kwargs))
            case "gemini":
                api_key = (
                    self.settings.gemini_api_key.get_secret_value()
                    if self.settings.gemini_api_key
                    else None
                )
                return instructor.from_genai(genai.Client(api_key=api_key))
            case _:
                raise ValueError(f"Unsupported LLM provider: {self.provider}")

    @property
    def default_model(self) -> str:
        match self.provider:
            case "openai":
                return self.settings.openai_model_id
            case "claude":
                return self.settings.claude_model_id
            case "bedrock":
                return self.settings.bedrock_model_id
            case "gemini":
                return self.settings.gemini_model_id
            case _:
                return self.settings.active_model_id

    def create_completion(
        self,
        response_model: type[T],
        messages: list[dict[str, str]],
        **kwargs: Any,
    ) -> T:
        model = str(kwargs.get("model", self.default_model))
        max_tokens = kwargs.get("max_tokens", self.settings.max_tokens)

        completion_params: dict[str, Any] = {
            "model": model,
            "max_retries": kwargs.get("max_retries", self.settings.max_retries),
            # "temperature": kwargs.get("temperature", self.settings.temperature),
            "response_model": response_model,
            "messages": messages,
        }

        reasoning_effort = kwargs.get("reasoning_effort", self.settings.openai_reasoning_effort)
        normalized_reasoning_effort = (
            reasoning_effort.strip().lower()
            if isinstance(reasoning_effort, str)
            else reasoning_effort
        )

        use_max_completion_tokens = self.provider == "openai" and (
            model.startswith(("gpt-5", "o1", "o3", "o4")) or bool(normalized_reasoning_effort)
        )
        if use_max_completion_tokens:
            completion_params["max_completion_tokens"] = max_tokens
        else:
            completion_params["max_tokens"] = max_tokens

        if self.provider == "openai" and normalized_reasoning_effort:
            completion_params["reasoning_effort"] = normalized_reasoning_effort

        claude_effort = kwargs.get("thinking_effort", self.settings.claude_thinking_effort)
        normalized_claude_effort = (
            claude_effort.strip().lower() if isinstance(claude_effort, str) else claude_effort
        )
        if self.provider == "claude" and normalized_claude_effort:
            completion_params["thinking"] = {"type": "adaptive"}
            completion_params["output_config"] = {"effort": normalized_claude_effort}
            completion_params["tool_choice"] = {"type": "auto"}

        thinking_level = kwargs.get("thinking_level", self.settings.gemini_thinking_level)
        if self.provider == "gemini" and thinking_level:
            normalized_level = (
                thinking_level.strip().upper()
                if isinstance(thinking_level, str)
                else thinking_level
            )
            if normalized_level:
                level_enum = (
                    normalized_level
                    if isinstance(normalized_level, genai_types.ThinkingLevel)
                    else genai_types.ThinkingLevel(normalized_level)
                )
                completion_params["thinking_config"] = genai_types.ThinkingConfig(
                    thinking_level=level_enum
                )

        result: T = self.client.chat.completions.create(**completion_params)
        return result


def create_llm_client(
    settings: Settings | None = None,
    provider: str | None = None,
) -> InstructorLLMClient:
    """Instantiate an InstructorLLMClient from application settings."""
    return InstructorLLMClient(settings=settings, provider=provider)
