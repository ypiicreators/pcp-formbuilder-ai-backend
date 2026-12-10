from app.config import Settings
from app.usage.context import build_run_document, infer_path, record_llm_usage, start_run
from app.usage.pricing import estimate_usd, model_tier


def test_model_tier():
    assert model_tier("claude-haiku-4-5") == "haiku"
    assert model_tier("claude-sonnet-5") == "sonnet"


def test_estimate_usd_haiku_and_sonnet():
    s = Settings(
        usage_haiku_input_usd_per_mtok=1.0,
        usage_haiku_output_usd_per_mtok=5.0,
        usage_sonnet_input_usd_per_mtok=3.0,
        usage_sonnet_output_usd_per_mtok=15.0,
        usage_haiku_cache_read_usd_per_mtok=0.1,
        usage_sonnet_cache_read_usd_per_mtok=0.3,
    )
    haiku = estimate_usd(
        model="claude-haiku-4-5",
        input_tokens=1_000_000,
        output_tokens=0,
        settings=s,
    )
    sonnet = estimate_usd(
        model="claude-sonnet-5",
        input_tokens=1_000_000,
        output_tokens=0,
        settings=s,
    )
    assert haiku == 1.0
    assert sonnet == 3.0
    cached = estimate_usd(
        model="claude-haiku-4-5",
        input_tokens=0,
        cache_read_tokens=1_000_000,
        settings=s,
    )
    assert cached == 0.1


def test_infer_path():
    assert infer_path("document", [{"stage": "screenshot_spec"}]) == "screenshot"
    assert infer_path("document", [{"stage": "llm.generate"}]) == "table"
    assert infer_path("document", []) == "document_no_llm"
    assert infer_path("edit", []) == "fast_path"
    assert infer_path("edit", [{"stage": "llm.generate"}]) == "chat"
    assert infer_path("generate", []) == "kb"
    assert infer_path("generate", [{"stage": "llm.generate"}]) == "chat"


def test_build_run_document_aggregates_calls():
    start_run(api="/form-ai/assist-document", kind="document", prompt="build this", file_name="x.docx")
    record_llm_usage(
        model="claude-haiku-4-5",
        input_tokens=1000,
        output_tokens=100,
        latency_ms=12,
    )
    record_llm_usage(
        model="claude-sonnet-5",
        input_tokens=500,
        output_tokens=200,
        latency_ms=40,
        streamed=True,
    )
    doc = build_run_document("done")
    assert doc is not None
    assert doc["callCount"] == 2
    assert doc["haikuInputTokens"] == 1000
    assert doc["sonnetOutputTokens"] == 200
    assert doc["totalInputTokens"] == 1500
    assert doc["estimatedUsd"] > 0
    assert doc["fileName"] == "x.docx"
    assert doc["outcome"] == "done"
