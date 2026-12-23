"""User-facing messages when an LLM provider call fails."""

from __future__ import annotations

from app.providers.base import LLMError


def user_message_for_llm_error(exc: BaseException) -> str:
    msg = str(exc).strip() or "Unknown AI service error."
    lower = msg.lower()
    if any(
        token in lower
        for token in (
            "credit",
            "quota",
            "billing",
            "insufficient",
            "exceeded",
            "payment",
            "balance",
            "spend",
        )
    ):
        return (
            "The AI model could not be called (account credits, quota, or billing). "
            f"Provider message: {msg}"
        )
    if "api key" in lower or "authentication" in lower or "unauthorized" in lower:
        return f"The AI service is not configured correctly. {msg}"
    if isinstance(exc, LLMError):
        return f"The AI service call failed. {msg}"
    return f"The AI service call failed. {msg}"