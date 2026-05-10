"""Confirm that ANTHROPIC_API_KEY and OPENAI_API_KEY in .env are valid and
that both providers are reachable. Makes two tiny API calls (≈ $0.0005 total).

Run from inside the api container:
    docker compose exec api python scripts/verify_providers.py

Or from your host if you have the Python deps installed:
    cd "apps/api" && python ../../scripts/verify_providers.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# Let the script find the app package whether you run it inside or outside
# the container.
HERE = Path(__file__).resolve().parent
for candidate in [HERE.parent / "apps" / "api", HERE.parent]:
    if (candidate / "app").exists():
        sys.path.insert(0, str(candidate))
        break

from app.core.config import settings  # noqa: E402
from app.services.embeddings import get_embedding_provider, reset_embedding_provider_cache  # noqa: E402
from app.services.llm import get_llm_provider  # noqa: E402


def check_openai_embeddings() -> tuple[bool, str]:
    reset_embedding_provider_cache()
    provider = get_embedding_provider()
    label = provider.label
    if "hashed" in label:
        return False, (
            f"EMBEDDING_PROVIDER={settings.embedding_provider} but the provider "
            f"resolved to {label}. Your OPENAI_API_KEY is probably still empty."
        )
    try:
        vec = provider.embed("seismic design requirement for nonbuilding structures")
    except Exception as exc:
        return False, f"OpenAI embeddings call failed: {exc!r}"
    if not vec:
        return False, "OpenAI embeddings returned an empty vector."
    dim = len(vec)
    expected = settings.openai_embedding_dimensions
    if dim != expected:
        return False, f"Dimension mismatch: got {dim}, expected {expected}."
    norm = sum(v * v for v in vec) ** 0.5
    return True, f"{label}  dim={dim}  L2={norm:.4f}  (expected ≈ 1.0)"


def check_anthropic_llm() -> tuple[bool, str]:
    llm = get_llm_provider()
    if not llm.is_enabled:
        return False, (
            f"LLM_PROVIDER={settings.llm_provider} but provider resolved to "
            f"{llm.label}. Your ANTHROPIC_API_KEY is probably still empty."
        )
    result = llm.complete(
        system="You return JSON only.",
        user='Reply with exactly this JSON object and nothing else: {"ok": true}',
    )
    if not result.used_provider:
        return False, f"{llm.label} call failed — see api logs for the stack trace."
    return True, f"{llm.label}  responded with: {result.content.strip()[:80]!r}"


def main() -> int:
    print("=" * 70)
    print("ConstructIQ provider health check")
    print("=" * 70)
    print(f"  LLM_PROVIDER       = {settings.llm_provider}")
    print(f"  ANTHROPIC_MODEL    = {settings.anthropic_model}")
    print(f"  ANTHROPIC_API_KEY  = {'<set>' if settings.anthropic_api_key else '<EMPTY>'}")
    print(f"  EMBEDDING_PROVIDER = {settings.embedding_provider}")
    print(f"  OPENAI_EMBED_MODEL = {settings.openai_embedding_model}")
    print(f"  OPENAI_API_KEY     = {'<set>' if settings.openai_api_key else '<EMPTY>'}")
    print()

    problems = 0

    print("[1/2] OpenAI embeddings ...")
    ok, msg = check_openai_embeddings()
    print(f"     {'PASS' if ok else 'FAIL'}  {msg}")
    problems += 0 if ok else 1

    print()
    print("[2/2] Anthropic requirement extraction ...")
    ok, msg = check_anthropic_llm()
    print(f"     {'PASS' if ok else 'FAIL'}  {msg}")
    problems += 0 if ok else 1

    print()
    if problems == 0:
        print("Both providers are live. Re-ingest any KB document to see the")
        print("upgraded output — it will now use real vectors and Claude-extracted")
        print("requirements.")
        return 0
    print(f"{problems} provider(s) not reachable. Fix the .env values and restart:")
    print("  docker compose restart api worker")
    return 1


if __name__ == "__main__":
    sys.exit(main())
