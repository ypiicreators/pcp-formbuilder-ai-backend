"""
Application configuration for the PCP AI Form Builder backend.

All settings are read from environment variables (or a local .env file) via
pydantic-settings. This keeps secrets (LLM API keys) out of the codebase.

The active LLM provider is selected by `LLM_PROVIDER`; each provider's own
settings are namespaced and only read by that provider's adapter.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Environment-driven application settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- App ---------------------------------------------------------------
    app_name: str = "PCP AI Form Builder"
    app_version: str = "0.1.0"
    debug: bool = False
    # Explicit console log level (DEBUG/INFO/WARNING/ERROR). Empty = INFO when DEBUG=true,
    # else WARNING. Set LOG_LEVEL=INFO to get document-flow timings without DEBUG.
    log_level: str = ""

    # --- LLM provider selection -------------------------------------------
    # azure_openai | openai | anthropic | bedrock | ollama | ...
    llm_provider: str = "anthropic"

    # Bounded repair loop: max number of repair attempts before bailing out.
    # 1 = one fix pass after a failed validate; more attempts multiply Sonnet cost.
    max_repair_attempts: int = 1

    # When True, generate-mode rejects vague prompts (no fields/service named)
    # and asks the admin for detail instead of inventing a default form.
    strict_generate_prompt: bool = True

    # --- Azure OpenAI provider settings (read only by that adapter) --------
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-08-01-preview"

    # --- Anthropic (Claude) provider settings (read only by that adapter) --
    # Drop these into .env when credentials are available; no code change needed.
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5"
    # Faster/cheaper model for slim edits & spec extraction. Empty = use
    # anthropic_model (Sonnet) for every call.
    anthropic_fast_model: str = "claude-haiku-4-5"
    anthropic_api_version: str = "2023-06-01"
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_max_tokens: int = 8000
    # Cheap vision model that transcribes screenshots inside a .docx. Empty disables
    # screenshot reading (captions/tables only). Sonnet never sees the images.
    anthropic_vision_model: str = "claude-haiku-4-5"
    anthropic_vision_timeout_seconds: float = 180.0

    # --- Performance & token optimization -----------------------------------
    # Strict zero-LLM fast path for unambiguous single-field trivial edits
    # (pure rename label, toggle required/optional, remove isolated field).
    edit_deterministic_fast_path: bool = True

    # --- MongoDB (KB store) -------------------------------------------------
    # Empty MONGO_URI = Mongo disabled; the app still runs, KB features stay off.
    mongo_uri: str = ""
    mongo_db: str = "pcp_form_ai"
    mongo_server_selection_timeout_ms: int = 5000
    # When true, the first KB API call seeds starter entries if no release exists.
    kb_seed_on_empty: bool = True
    # In-memory TTL (seconds) for the live KB release snapshot (invalidated immediately
    # on publish/rollback). Set to 0 to disable caching.
    kb_cache_ttl_seconds: float = 30.0
    # Hard budget on KB text injected into any single LLM prompt (protects latency
    # and token usage as the KB grows to hundreds/thousands of entries).
    kb_prompt_max_chars: int = 8000
    kb_prompt_max_entries: int = 12

    # Higher cap for one-shot spec enrich (skeleton + dependencies) only.
    doc_spec_enrich_max_tokens: int = 16000
    # Repair only patches an already-large JSON; keep this below enrich.
    doc_spec_repair_max_tokens: int = 8000
    # Spec extract returns a compact field list. Retry uses the higher cap if
    # the first call is truncated.
    doc_spec_extract_max_tokens: int = 12000
    doc_spec_extract_retry_max_tokens: int = 16000
    # Haiku screenshot transcript / spec. Batches stay within Claude's
    # per-request image cap.
    doc_screenshot_transcribe_max_tokens: int = 8000
    doc_screenshot_batch_size: int = 20
    # Downscale screenshots before Haiku (vision tokens scale with pixels).
    doc_screenshot_max_edge_px: int = 1280
    doc_screenshot_jpeg_quality: int = 70
    # Skip logos/icons when at least one larger screenshot remains.
    doc_screenshot_min_edge_px: int = 80
    doc_screenshot_min_bytes: int = 2000
    # Run vision batches at the same time (same tokens, less wall time).
    doc_screenshot_parallel_batches: bool = True
    # Haiku returns a compact field spec from images (skips a second extract).
    doc_screenshot_direct_spec: bool = True

    # Streamed enrich keeps bytes flowing, so the provider's per-read timeout cannot
    # fire on a long output. A failed streamed attempt is not retried as a second
    # full enrich (each attempt can run for minutes).
    doc_spec_enrich_use_stream: bool = True

    # When false (default), a failed enrich/repair returns errors instead of
    # N Sonnet calls (one per section). Set true only to restore the old fallback.
    doc_spec_section_fallback: bool = False

    # When false (default), extra add/remove/rename in the upload prompt is not
    # a second LLM call. Address/beneficiary still come from KB bundles; other
    # extras should be a follow-up edit. Set true to restore same-request delta.
    doc_spec_llm_delta_on_upload: bool = False

    # After generate/edit/document, fill empty label.pa / title.pa / etc. via Haiku (Gurmukhi).
    auto_fill_pa_translations: bool = True
    # When false, chat edits skip post-pass PA fill unless the prompt asks for Punjabi labels.
    auto_fill_pa_on_edit: bool = False
    pa_translation_cache_ttl_seconds: float = 86400.0
    pa_translation_batch_size: int = 80
    pa_translation_max_tokens: int = 8192
    pa_translation_parallel_batches: int = 4

    # How many spec sections are generated at the same time in the section-by-section
    # fallback (only used when doc_spec_section_fallback is true).
    doc_spec_section_concurrency: int = 4

    # --- Usage / estimated cost (USD per 1M tokens) ------------------------
    # Override when Anthropic list prices change. Cache-read is typically ~0.1x input.
    usage_haiku_input_usd_per_mtok: float = 1.0
    usage_haiku_output_usd_per_mtok: float = 5.0
    usage_haiku_cache_read_usd_per_mtok: float = 0.1
    usage_haiku_cache_write_usd_per_mtok: float = 1.25
    usage_sonnet_input_usd_per_mtok: float = 3.0
    usage_sonnet_output_usd_per_mtok: float = 15.0
    usage_sonnet_cache_read_usd_per_mtok: float = 0.3
    usage_sonnet_cache_write_usd_per_mtok: float = 3.75

    # --- CORS --------------------------------------------------------------
    # Comma-separated list of allowed origins (mirrors the extractor service).
    # Origins must NOT include a trailing slash — browsers send Origin without one.
    cors_allow_origins: str = (
        "http://localhost:3000,"
        "http://localhost:5173,"
        "https://digi.punjab.gov.in,"
        "https://citizenserv.e-connectsolutions.com,"
        "https://pcppreprod.e-connectsolutions.com,"
        "https://pcp-dev.e-connectsolutions.com"
    )

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse the comma-separated CORS origins into a list.

        Trailing slashes are stripped so a misconfigured env value like
        ``https://example.com/`` still matches the browser Origin header.
        """
        return [
            o.strip().rstrip("/")
            for o in self.cors_allow_origins.split(",")
            if o.strip()
        ]


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (read once per process)."""
    return Settings()
