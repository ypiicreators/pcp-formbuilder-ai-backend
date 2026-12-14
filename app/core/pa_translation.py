"""
Fill missing Punjabi (Gurmukhi) strings on LocalizedText nodes in Form Builder JSON.

Runs after a successful proposal (generate / edit / document). Only sets `pa` when
empty or absent; never overwrites existing translations. On LLM failure, returns
the input form unchanged.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from typing import Any

from app.config import get_settings
from app.core.change_set import _loads_tolerant
from app.core.doc_trace import stage
from app.providers.base import LLMError, LLMProvider
from app.providers.factory import get_fast_provider

logger = logging.getLogger("app.core.pa_translation")

_LOCALIZED_KEYS = frozenset({"en", "pa", "hi"})
_PLACEHOLDER_EN_RE = re.compile(r"^\{[a-z][a-z0-9_]*\}$")
_HTML_RE = re.compile(r"<[^>]+>")

# Common UI copy (0 LLM tokens). Keys must match label.en exactly.
_UI_LABEL_GLOSSARY: dict[str, str] = {
    "Yes": "ਹਾਂ",
    "No": "ਨਹੀਂ",
    "YES": "ਹਾਂ",
    "NO": "ਨਹੀਂ",
    "Agree": "ਸਹਿਮਤ",
    "State": "ਰਾਜ",
    "District": "ਜ਼ਿਲ੍ਹਾ",
    "Region": "ਖੇਤਰ",
    "Urban": "ਸ਼ਹਿਰੀ",
    "Rural": "ਪੇਂਡੂ",
    "Gender": "ਲਿੰਗ",
    "Pin Code": "ਪਿੰਨ ਕੋਡ",
    "Email ID": "ਈਮੇਲ ਆਈਡੀ",
    "Mobile NO.": "ਮੋਬਾਈਲ ਨੰ.",
    "Marital Status": "ਵਿਵਾਹਿਕ ਸਥਿਤੀ",
    "Declaration": "ਘੋ਷ਣਾ",
    "Individual": "ਵਿਅਕਤੀਗਤ",
    "Trust": "ਟਰੱਸਟ",
    "Society": "ਸੋਸਾਇਟੀ",
    "Session": "ਸੈਸ਼ਨ",
    "Name": "ਨਾਮ",
    "Own": "ਆਪਣਾ",
    "Rented": "ਕਿਰਾਏ 'ਤੇ",
    "Punjabi": "ਪੰਜਾਬੀ",
    "Hindi": "ਹਿੰਦੀ",
    "English": "ਅੰਗਰੇਜ਼ੀ",
    "Trained": "ਪ੍ਰਸ਼ਿਕਸ਼ਿਤ",
    "Untrained": "ਅਪ੍ਰਸ਼ਿਕਸ਼ਿਤ",
}

_FILL_PA_ONLY_RE = re.compile(
    r"\b("
    r"add\s+punjabi|punjabi\s+labels?|fill\s+(?:empty\s+)?pa|gurmukhi|"
    r"translate\s+(?:all\s+)?labels?|locali[sz]e\s+labels?|"
    r"punjabi\s+translation"
    r")\b",
    re.IGNORECASE,
)
_STRUCTURAL_EDIT_HINT_RE = re.compile(
    r"\b("
    r"add\s+(?:a\s+)?(?:new\s+)?(?:section|field)|remove\s+|delete\s+|"
    r"rename\s+|split\s+|replace\s+field"
    r")\b",
    re.IGNORECASE,
)

_SYSTEM_PROMPT = """You translate UI strings for a Punjab government citizen portal.

Rules:
- Output formal Punjabi in Gurmukhi script only (ਪੰਜਾਬੀ). Never use Shahmukhi or Latin for Punjabi.
- Preserve meaning of the English source; keep government/form tone.
- Keep acronyms and codes as appropriate (PAN, STD, PDF, YES/NO values in labels).
- Session years like 2023-24 may stay as-is or use a natural Punjabi form.
- Return ONLY valid JSON: an object {\"translations\": {\"<exact English input>\": \"<Gurmukhi>\", ...}}
- Every input string must appear as a key in translations exactly once.
"""


class _CacheEntry:
    __slots__ = ("pa", "fetched_at")

    def __init__(self, pa: str, fetched_at: float) -> None:
        self.pa = pa
        self.fetched_at = fetched_at


_cache: dict[str, _CacheEntry] = {}


def clear_pa_translation_cache() -> None:
    """Test helper / admin hook."""
    _cache.clear()


def instruction_is_pa_fill_only(instruction: str | None) -> bool:
    """True when the admin only asked to add/fill Gurmukhi labels (no structural edit)."""
    text = (instruction or "").strip()
    if not text or not _FILL_PA_ONLY_RE.search(text):
        return False
    if _STRUCTURAL_EDIT_HINT_RE.search(text):
        return False
    return True


def glossary_hits(strings: set[str]) -> dict[str, str]:
    return {s: _UI_LABEL_GLOSSARY[s] for s in strings if s in _UI_LABEL_GLOSSARY}


def _is_localized_text(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    keys = set(value.keys())
    if not keys <= _LOCALIZED_KEYS:
        return False
    en = value.get("en")
    return isinstance(en, str) and bool(en.strip())


def _pa_missing(value: dict[str, Any]) -> bool:
    pa = value.get("pa")
    if pa is None:
        return True
    if not isinstance(pa, str):
        return True
    return not pa.strip()


def _should_translate_en(en: str, *, parent_key: str | None) -> bool:
    text = en.strip()
    if not text:
        return False
    if parent_key == "htmlContent" and _HTML_RE.search(text):
        return False
    if _PLACEHOLDER_EN_RE.match(text):
        return False
    return True


def collect_missing_pa_strings(
    form: Any,
    *,
    parent_key: str | None = None,
) -> set[str]:
    """Unique English strings needing `pa` on LocalizedText nodes."""
    needed: set[str] = set()
    if isinstance(form, dict):
        if _is_localized_text(form) and _pa_missing(form):
            en = str(form["en"]).strip()
            if _should_translate_en(en, parent_key=parent_key):
                needed.add(en)
        for k, v in form.items():
            needed |= collect_missing_pa_strings(v, parent_key=k)
    elif isinstance(form, list):
        for item in form:
            needed |= collect_missing_pa_strings(item, parent_key=parent_key)
    return needed


def apply_pa_translations(form: Any, translations: dict[str, str]) -> int:
    """In-place fill of empty/missing `pa`. Returns count of nodes updated."""
    updated = 0
    if isinstance(form, dict):
        if _is_localized_text(form) and _pa_missing(form):
            en = str(form["en"]).strip()
            pa = translations.get(en)
            if isinstance(pa, str) and pa.strip():
                form["pa"] = pa.strip()
                updated += 1
        for v in form.values():
            updated += apply_pa_translations(v, translations)
    elif isinstance(form, list):
        for item in form:
            updated += apply_pa_translations(item, translations)
    return updated


def _cache_get(en: str, ttl: float) -> str | None:
    entry = _cache.get(en)
    if entry is None:
        return None
    if ttl > 0 and (time.monotonic() - entry.fetched_at) >= ttl:
        _cache.pop(en, None)
        return None
    return entry.pa


def _cache_put(en: str, pa: str) -> None:
    if en and pa.strip():
        _cache[en] = _CacheEntry(pa.strip(), time.monotonic())


async def _translate_batch(
    strings: list[str],
    provider: LLMProvider,
    *,
    max_tokens: int,
) -> dict[str, str]:
    user_prompt = json.dumps({"strings": strings}, ensure_ascii=False)
    raw = await provider.generate(
        _SYSTEM_PROMPT,
        user_prompt,
        max_tokens=max_tokens,
    )
    obj, err = _loads_tolerant(raw)
    if err:
        raise LLMError(f"PA translation response was not JSON: {err}")
    if not isinstance(obj, dict):
        raise LLMError("PA translation response must be a JSON object")
    trans = obj.get("translations")
    if not isinstance(trans, dict):
        raise LLMError("PA translation response missing 'translations' object")
    out: dict[str, str] = {}
    for k, v in trans.items():
        if isinstance(k, str) and isinstance(v, str) and k in strings:
            out[k] = v.strip()
    return out


async def fill_missing_pa_translations(
    form: dict[str, Any] | None,
    provider: LLMProvider | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """
    Return a form with empty/missing `pa` filled from Claude (Gurmukhi).

    On any failure, returns the original form reference unchanged (no partial apply).
    """
    warnings: list[str] = []
    if not form or not isinstance(form, dict):
        return form or {}, warnings

    settings = get_settings()
    if not settings.auto_fill_pa_translations:
        return form, warnings

    if settings.llm_provider.lower().strip() != "anthropic":
        return form, warnings

    needed = collect_missing_pa_strings(form)
    if not needed:
        return form, warnings

    ttl = max(0.0, float(settings.pa_translation_cache_ttl_seconds))
    translations: dict[str, str] = dict(glossary_hits(needed))
    pending: list[str] = []
    for s in sorted(needed):
        if s in translations:
            continue
        hit = _cache_get(s, ttl) if ttl > 0 else None
        if hit:
            translations[s] = hit
        else:
            pending.append(s)

    if not pending and translations:
        work = copy.deepcopy(form)
        n = apply_pa_translations(work, translations)
        if n:
            warnings.append(
                f"Filled {n} Punjabi (Gurmukhi) label(s) from cache for empty pa fields."
            )
        return work, warnings

    if not pending:
        return form, warnings

    if provider is None:
        try:
            provider = get_fast_provider()
        except LLMError:
            return form, warnings

    batch_size = max(1, int(settings.pa_translation_batch_size))
    parallel = max(1, int(settings.pa_translation_parallel_batches))
    glossary_count = len(translations)
    work = copy.deepcopy(form)

    with stage(
        logger,
        "pa_translation",
        unique=len(needed),
        pending=len(pending),
        cached=max(0, len(needed) - len(pending) - glossary_count),
        glossary=glossary_count,
    ) as st:
        try:
            chunks = [
                pending[i : i + batch_size] for i in range(0, len(pending), batch_size)
            ]
            sem = asyncio.Semaphore(parallel)

            async def _one(chunk: list[str]) -> dict[str, str]:
                async with sem:
                    return await _translate_batch(
                        chunk,
                        provider,
                        max_tokens=settings.pa_translation_max_tokens,
                    )

            if chunks:
                results = await asyncio.gather(
                    *[_one(chunk) for chunk in chunks],
                    return_exceptions=True,
                )
                failed = 0
                for batch_map in results:
                    if isinstance(batch_map, BaseException):
                        failed += 1
                        logger.warning(
                            "pa_translation: batch failed: %s", batch_map
                        )
                        continue
                    for en, pa in batch_map.items():
                        translations[en] = pa
                        if ttl > 0:
                            _cache_put(en, pa)
                if failed and failed == len(chunks):
                    raise LLMError("all PA translation batches failed")

            n = apply_pa_translations(work, translations)
            st["updated"] = n
            st["batches"] = len(chunks)
            st["parallel"] = parallel
            if n:
                warnings.append(
                    f"Auto-translated {n} empty Punjabi (pa) field(s) to Gurmukhi; "
                    "please review in Form Builder."
                )
            return work, warnings
        except LLMError as exc:
            logger.warning("pa_translation: skipped after LLM error: %s", exc)
            warnings.append(
                "Punjabi auto-translation was skipped (translation service error). "
                "English labels are unchanged."
            )
            return form, warnings
        except Exception:
            logger.exception("pa_translation: unexpected failure")
            warnings.append(
                "Punjabi auto-translation was skipped (unexpected error). "
                "English labels are unchanged."
            )
            return form, warnings


async def try_apply_pa_labels_edit(
    form: dict[str, Any],
    instruction: str | None,
    fast_provider: LLMProvider | None,
) -> tuple[dict[str, Any], list[str]] | None:
    """
    Fast path: only Gurmukhi label fill, no change-set LLM.

    Returns None when the instruction is not PA-fill-only.
    """
    if not instruction_is_pa_fill_only(instruction):
        return None
    if not collect_missing_pa_strings(form):
        return form, ["All visible labels already have Punjabi (pa) text."]
    return await fill_missing_pa_translations(form, fast_provider)