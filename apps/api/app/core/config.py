from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./constructiq.db"
    redis_url: str = "redis://localhost:6379/0"
    object_storage_root: Path = Field(default=Path("../../storage"))
    dev_auth_email: str = "admin@local.dev"
    dev_auth_name: str = "Local Admin"
    llm_provider: str = "stub"
    anthropic_api_key: str = ""
    anthropic_base_url: str = "https://api.anthropic.com"
    # "Analysis" model — used by KB Copilot, chat, reranker, the
    # platform-level assistant. These are low-volume, user-facing
    # calls where the answer quality matters. Bumped to Sonnet 4.6
    # alongside synthesis + ingestion — Anthropic released 4.6 with
    # measurable accuracy gains on grounded-citation tasks, which is
    # exactly what the platform's hot path leans on.
    anthropic_model: str = "claude-sonnet-4-6"
    # "Synthesis" model — used by the review engine for per-finding
    # synthesis, vision-grounded tool-use loops, and self-critique.
    # High-volume per review (one call per finding plus tool round-
    # trips). Sonnet 4.6 is the right tier for this: instruction-
    # following + citation discipline at a fraction of Opus latency.
    anthropic_synthesis_model: str = "claude-sonnet-4-6"
    # "Ingestion" model — used for bulk requirement extraction when
    # loading the KB corpus. Was Haiku 4.5; bumped to Sonnet 4.6 for
    # accuracy on the structural-extraction task that gates the
    # quality of every downstream finding. Per-document cost goes up
    # ~3-4× compared to Haiku, but ingestion is a one-time cost per
    # KB document and accuracy here pays compounding dividends.
    anthropic_ingestion_model: str = "claude-sonnet-4-6"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4.1-mini"
    openai_ingestion_model: str = "gpt-4.1-mini"
    # Google Gemini — used for vision OCR of PDF pages during KB
    # ingestion. Gemini's vision encoder is currently the strongest
    # for technical / multi-column / bilingual code documents in the
    # benchmarks we care about; we keep Anthropic for synthesis where
    # citation discipline matters more than raw vision throughput.
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    # Number of chunks to extract requirements from in a single LLM call during
    # ingestion. Batching amortizes the system prompt + HTTP overhead.
    # Number of chunks per LLM call during requirement extraction.
    # 10 fits comfortably in the prompt (10 × ~3500 chars ≈ 35K
    # chars ≈ 9K tokens) for Sonnet/Haiku. Reduce only if you start
    # seeing JSON parse failures from oversized responses.
    ingestion_batch_size: int = 10
    # Number of batches in flight concurrently during requirement
    # extraction (Tier 2 parallelism). At 6, we run 6 LLM calls at
    # once and keep the pool full. With Anthropic Tier 3 (2K RPM,
    # 800K input tokens/min), 6 leaves ~12× headroom on requests
    # and ~60% headroom on input tokens. Drop to 2-3 if you're on
    # the free trial.
    ingestion_concurrency: int = 6

    # Vision-routed PDF extraction. When enabled the extractor renders each PDF
    # page as an image and asks a VLM to transcribe it to clean Markdown,
    # preserving tables, equations, and bilingual text in a way the text-layer
    # extractors (pypdf, pymupdf+tables) can't. Pages with low quality scores
    # auto-escalate from the cheap model (Haiku) to a premium model (Sonnet),
    # falling back to PyMuPDF only when both LLM tiers fail.
    vision_extractor_enabled: bool = True
    # Vision-extractor models — routed to Google Gemini. Gemini's
    # multimodal encoder beats the Anthropic vision tier on technical
    # building-code PDFs (multi-column, bilingual, dense tables) in
    # our pre-rollout A/B. Cheap path is Flash 2.5; premium escalation
    # is Pro 2.5. Falls back to PyMuPDF text extraction if both LLM
    # tiers fail (existing behaviour, unchanged).
    vision_extractor_model_cheap: str = "gemini-2.5-flash"
    vision_extractor_model_premium: str = "gemini-2.5-pro"
    # Conservative — pages that aren't unambiguously clean escalate to Sonnet.
    # Tune lower to save cost (more pages stay on Haiku); higher → more Sonnet.
    vision_extractor_quality_threshold: float = 0.8
    # Hard cap on pages per document for the vision pipeline to keep cost
    # bounded on accidentally-huge uploads. PDFs over this go through the
    # PyMuPDF deterministic path instead.
    vision_extractor_max_pages: int = 200
    # Per-document page-level concurrency. Each cited page is an HTTP
    # call to the Anthropic vision endpoint; running 4 in parallel
    # gives ~4× speedup per document until rate limits start biting.
    # Reduce to 1 if you hit "rate limit exceeded" errors during bulk
    # ingestion; raise to 8 if you have headroom and want faster runs.
    vision_extractor_page_concurrency: int = 4
    # Vision-grounded synthesis (review-stage). When enabled, each
    # finding-synthesis call is run as an agentic tool-use loop with a
    # `view_design_sheet` tool the model invokes to render and inspect
    # the actual design sheets before writing the finding. Catches the
    # class of compliance issue that's drawn rather than written —
    # egress widths, accessibility clearances, fire separation
    # distances, smoke compartment sizes, etc.
    #
    # Cost note: each tool call adds one image to the prompt. Bounded
    # per finding by `vision_synthesis_max_pages_per_finding` and per
    # review by `vision_synthesis_max_pages_per_review`.
    vision_synthesis_enabled: bool = True
    # Pages per finding lowered from 4 → 3. Most useful findings reference
    # the same sheet 1-2 times (e.g. floor plan + door schedule). 4 was
    # generous; 3 trims wasted tool calls without losing coverage.
    vision_synthesis_max_pages_per_finding: int = 3
    vision_synthesis_max_pages_per_review: int = 40
    # Tool-use iteration cap lowered from 6 → 3. Each iteration is one
    # full LLM round-trip through Anthropic (typically 5-15 sec for
    # Opus). The model would routinely use 4-5 iterations exploring
    # adjacent sheets when 1-2 already gave it the answer. 3 still
    # allows: render → look → render second sheet → write finding.
    # Saves ~20-40 sec per finding × 10-20 findings = several minutes
    # off review wall-clock.
    vision_synthesis_max_iterations: int = 3
    # Self-critique pass — runs after every synthesized finding to
    # play designer's lawyer (looks for missed exceptions, alternate
    # compliance paths, mis-applied clauses). Adds one extra LLM call
    # per finding (~$0.02) but materially cuts the false-positive
    # rate that erodes reviewer trust over time. Off-switchable for
    # cost-sensitive deployments.
    critique_enabled: bool = True
    # Hybrid retrieval / embedding stack. Setting embedding_provider=hashed keeps
    # the deterministic no-network path used by tests and offline dev.
    embedding_provider: str = "hashed"
    openai_embedding_model: str = "text-embedding-3-large"
    openai_embedding_dimensions: int = 1536
    embedding_batch_size: int = 64
    retriever_rrf_k: int = 60
    retriever_lexical_weight: float = 1.0
    retriever_vector_weight: float = 1.0
    retriever_candidate_limit: int = 40
    reranker_enabled: bool = False
    reranker_top_k: int = 12
    appryse_license_key: str = ""

    # ---- Object storage --------------------------------------------------
    # "local" = LocalObjectStorage (./storage volume); used in dev.
    # "s3"    = S3ObjectStorage; used in cloud. S3-compatible, so the same
    #           adapter targets Cloudflare R2, AWS S3, OCI Object Storage,
    #           etc. by just pointing at the right endpoint URL.
    storage_backend: str = "local"
    s3_endpoint_url: str = ""    # e.g. https://<acct>.r2.cloudflarestorage.com
    s3_region: str = "auto"      # R2 ignores; S3 uses; "auto" is fine for both
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket: str = ""
    # Some hosts (R2 in particular) sign URLs slightly differently. Keep the
    # default (path-style addressing) — works for R2, MinIO, OCI; AWS S3 also
    # accepts it.
    s3_addressing_style: str = "path"

    # ---- Auth (real, not the dev stub) -----------------------------------
    # Secret used to sign session cookies. Must be a long random string in
    # production. Setting this to anything other than the default flips the
    # auth layer from dev-stub mode to real-session mode.
    auth_secret: str = ""
    # Session lifetime in days. Cookies refresh on every authed request.
    auth_session_days: int = 30
    # Cookie name. Keep this stable across deploys so sessions survive.
    auth_cookie_name: str = "wh_session"
    # When False, the cookie's Secure flag is dropped so localhost dev over
    # http works. Production deploys MUST set this to True.
    auth_cookie_secure: bool = False

    # ---- Transactional email (Resend) ------------------------------------
    # Resend.com — simplest transactional email provider for new platforms.
    # Set RESEND_API_KEY in production. When empty, the EmailService runs
    # in "log only" mode (writes the rendered email to the API logs)
    # so dev contributors don't need an API key. Sufficient for local
    # signup / invite testing.
    resend_api_key: str = ""
    email_from_address: str = "WhiteHelmet AI <noreply@whitehelmet.ai>"
    email_reply_to: str = ""

    # ---- Public URL of the web app (for email links) --------------------
    # Used to build email-embedded links — invite, verify, reset. MUST be
    # set in production to the public domain (e.g. https://app.whitehelmet.ai).
    # Defaults to localhost so dev signup links work without config.
    public_app_url: str = "http://localhost:3000"

    # ---- Sentry (errors) -------------------------------------------------
    sentry_dsn: str = ""
    sentry_environment: str = "development"
    sentry_traces_sample_rate: float = 0.05


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
