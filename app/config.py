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
    max_repair_attempts: int = 2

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
    # Optional faster/cheaper model for slim edits & spec extraction; falls back
    # to anthropic_model when empty.
    anthropic_fast_model: str = ""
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
    doc_spec_enrich_max_tokens: int = 24000
    # Repair only patches an already-large JSON; keep this below enrich.
    doc_spec_repair_max_tokens: int = 8000
    # Spec extract returns a compact field list. Retry uses the higher cap if
    # the first call is truncated.
    doc_spec_extract_max_tokens: int = 12000
    doc_spec_extract_retry_max_tokens: int = 16000
    # Haiku screenshot transcript (option lists). Batches stay within Claude's
    # per-request image cap.
    doc_screenshot_transcribe_max_tokens: int = 8000
    doc_screenshot_batch_size: int = 20

    # Streamed enrich keeps bytes flowing, so the provider's per-read timeout cannot
    # fire on a long output. A failed streamed attempt goes straight to the section
    # path (no second full call).
    doc_spec_enrich_use_stream: bool = True

    # How many spec sections are generated at the same time in the section-by-section
    # fallback (sections are independent; merged back in document order).
    doc_spec_section_concurrency: int = 4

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
