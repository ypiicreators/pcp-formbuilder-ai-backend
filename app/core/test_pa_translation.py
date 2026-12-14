"""Tests for Gurmukhi auto-fill on empty LocalizedText.pa fields."""

from __future__ import annotations

import asyncio

import pytest

from app.core import pa_translation
from app.core.pa_translation import (
    apply_pa_translations,
    collect_missing_pa_strings,
    fill_missing_pa_translations,
    instruction_is_pa_fill_only,
)
from app.providers.base import LLMError, LLMProvider


class _FakeProvider(LLMProvider):
    name = "fake"
    calls = 0

    def __init__(self, response: str | None = None, exc: Exception | None = None) -> None:
        self._response = response
        self._exc = exc

    async def generate(self, system_prompt: str, user_prompt: str, attachments=None, *, max_tokens=None) -> str:
        self.calls += 1
        if self._exc:
            raise self._exc
        return self._response or "{}"


@pytest.fixture(autouse=True)
def _clear_cache():
    pa_translation.clear_pa_translation_cache()
    yield
    pa_translation.clear_pa_translation_cache()


def test_collect_unique_and_skips_datasource():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "Profile Section", "pa": ""},
                "fields": [
                    {
                        "id": "state",
                        "label": {"en": "State", "pa": ""},
                        "datasource": {"url": "api/x", "payload": {"ParentId": "state"}},
                    },
                    {
                        "id": "gender",
                        "label": {"en": "Gender", "pa": "ਲਿੰਗ"},
                    },
                ],
            }
        ]
    }
    needed = collect_missing_pa_strings(form)
    assert needed == {"Profile Section", "State"}


def test_apply_does_not_overwrite_existing_pa():
    form = {
        "sections": [
            {
                "title": {"en": "T", "pa": "existing"},
                "fields": [{"label": {"en": "Name", "pa": ""}}],
            }
        ]
    }
    n = apply_pa_translations(form, {"Name": "ਨਾਮ", "T": "should not apply"})
    assert n == 1
    assert form["sections"][0]["title"]["pa"] == "existing"
    assert form["sections"][0]["fields"][0]["label"]["pa"] == "ਨਾਮ"


def test_placeholder_and_missing_pa_key():
    form = {
        "sections": [
            {
                "fields": [
                    {
                        "label": {"en": "Email"},
                        "placeholder": {"en": "Enter email", "pa": ""},
                    }
                ]
            }
        ]
    }
    needed = collect_missing_pa_strings(form)
    assert needed == {"Email", "Enter email"}


def test_no_llm_when_nothing_missing(monkeypatch):
    monkeypatch.setattr(
        "app.core.pa_translation.get_settings",
        lambda: type(
            "S",
            (),
            {
                "auto_fill_pa_translations": True,
                "llm_provider": "anthropic",
                "pa_translation_cache_ttl_seconds": 0,
                "pa_translation_batch_size": 80,
                "pa_translation_max_tokens": 1000,
                "pa_translation_parallel_batches": 4,
            },
        )(),
    )
    form = {
        "sections": [
            {
                "title": {"en": "Done", "pa": "ਹੋ ਗਿਆ"},
                "fields": [],
            }
        ]
    }
    provider = _FakeProvider(response='{"translations":{}}')
    out, warnings = asyncio.run(fill_missing_pa_translations(form, provider))
    assert provider.calls == 0
    assert out is form
    assert not warnings


def test_fill_calls_haiku_and_writes_gurmukhi(monkeypatch):
    settings = type(
        "S",
        (),
        {
            "auto_fill_pa_translations": True,
            "llm_provider": "anthropic",
            "pa_translation_cache_ttl_seconds": 3600,
            "pa_translation_batch_size": 80,
            "pa_translation_max_tokens": 2000,
            "pa_translation_parallel_batches": 4,
        },
    )()
    monkeypatch.setattr("app.core.pa_translation.get_settings", lambda: settings)

    form = {
        "sections": [
            {
                "title": {"en": "Profile Section", "pa": ""},
                "fields": [
                    {"label": {"en": "State", "pa": ""}},
                    {"label": {"en": "State", "pa": ""}},
                ],
            }
        ]
    }
    raw = '{"translations": {"Profile Section": "ਪ੍ਰੋਫਾਈਲ ਅਨੁਭਾਗ"}}'
    provider = _FakeProvider(response=raw)
    out, warnings = asyncio.run(fill_missing_pa_translations(form, provider))
    assert provider.calls == 1
    assert out is not form
    assert out["sections"][0]["title"]["pa"] == "ਪ੍ਰੋਫਾਈਲ ਅਨੁਭਾਗ"
    assert out["sections"][0]["fields"][0]["label"]["pa"] == "ਰਾਜ"
    assert out["sections"][0]["fields"][1]["label"]["pa"] == "ਰਾਜ"
    assert form["sections"][0]["title"]["pa"] == ""
    assert warnings
    assert provider.calls == 1

    provider2 = _FakeProvider(response='{"translations":{"State":"X"}}')
    out2, _ = asyncio.run(
        fill_missing_pa_translations(
            {"sections": [{"fields": [{"label": {"en": "State", "pa": ""}}]}]},
            provider2,
        )
    )
    assert provider2.calls == 0
    assert out2["sections"][0]["fields"][0]["label"]["pa"] == "ਰਾਜ"


def test_llm_error_returns_original(monkeypatch):
    monkeypatch.setattr(
        "app.core.pa_translation.get_settings",
        lambda: type(
            "S",
            (),
            {
                "auto_fill_pa_translations": True,
                "llm_provider": "anthropic",
                "pa_translation_cache_ttl_seconds": 0,
                "pa_translation_batch_size": 80,
                "pa_translation_max_tokens": 1000,
                "pa_translation_parallel_batches": 4,
            },
        )(),
    )
    form = {"sections": [{"title": {"en": "T", "pa": ""}, "fields": []}]}
    provider = _FakeProvider(exc=LLMError("down"))
    out, warnings = asyncio.run(fill_missing_pa_translations(form, provider))
    assert out is form
    assert out["sections"][0]["title"]["pa"] == ""
    assert any("skipped" in w.lower() for w in warnings)


def test_instruction_is_pa_fill_only():
    assert instruction_is_pa_fill_only("add punjabi labels to this form")
    assert instruction_is_pa_fill_only("Fill empty pa for all labels")
    assert not instruction_is_pa_fill_only("add a new section for payment")
    assert not instruction_is_pa_fill_only("add punjabi and add a new field for GST")
    assert not instruction_is_pa_fill_only("rename the email field")


def test_glossary_skips_llm_for_known_labels(monkeypatch):
    monkeypatch.setattr(
        "app.core.pa_translation.get_settings",
        lambda: type(
            "S",
            (),
            {
                "auto_fill_pa_translations": True,
                "llm_provider": "anthropic",
                "pa_translation_cache_ttl_seconds": 0,
                "pa_translation_batch_size": 80,
                "pa_translation_max_tokens": 1000,
                "pa_translation_parallel_batches": 4,
            },
        )(),
    )
    form = {
        "sections": [{"fields": [{"label": {"en": "Gender", "pa": ""}}]}]
    }
    provider = _FakeProvider(response='{"translations":{}}')
    out, _ = asyncio.run(fill_missing_pa_translations(form, provider))
    assert provider.calls == 0
    assert out["sections"][0]["fields"][0]["label"]["pa"] == "ਲਿੰਗ"