"""Tests for the hybrid retrieval stack.

Covers:
  * embedding providers (determinism, L2 norm, batch parity, OpenAI fallback)
  * `get_embedding_provider` factory + cache reset
  * cosine similarity edge cases
  * reciprocal rank fusion math
  * lexical scoring (`HybridRetriever._score`)
  * Python-path end-to-end retrieval on SQLite (chunk ranking, requirement bump)
  * `_postgres_vector_available` probe returning False on SQLite
  * rerankers (passthrough, LLM disabled, LLM enabled via mocked JSON)
"""

from __future__ import annotations

import math
import os
from typing import Sequence
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.models import (
    KbChunk,
    KbDocument,
    KbDocumentVersion,
    KbFolder,
    KbRequirement,
    Organization,
    ProcessingStatus,
)
from app.schemas import SearchResult
from app.services import embeddings as embeddings_module
from app.services.embeddings import (
    HashedEmbeddingProvider,
    OpenAIEmbeddingProvider,
    cosine_similarity,
    get_embedding_provider,
    reset_embedding_provider_cache,
)
from app.services.reranker import LLMReranker, PassthroughReranker
from app.services.retrieval import (
    HybridRetriever,
    RetrievalQuery,
    _reciprocal_rank_fusion,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def embedder() -> HashedEmbeddingProvider:
    # Small dimensionality keeps tests fast; cosine math is identical.
    return HashedEmbeddingProvider(dimensions=128)


@pytest.fixture
def db_session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(bind=engine, autoflush=False, future=True)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def seeded_kb(db_session: Session, embedder: HashedEmbeddingProvider) -> dict[str, str]:
    """Seed a folder with two chunks + one requirement, with real embeddings
    persisted to `metadata_json["embedding"]` (the JSON path used on SQLite)."""
    org = Organization(name="Acme", slug="acme")
    db_session.add(org)
    db_session.flush()

    folder = KbFolder(
        organization_id=org.id,
        name="IBC 2021",
        code_family="IBC",
        version="2021",
    )
    db_session.add(folder)
    db_session.flush()

    doc = KbDocument(
        folder_id=folder.id,
        title="IBC 2021 Chapter 10 - Means of Egress",
        code_family="IBC",
        discipline_tags=["fire-life-safety"],
    )
    db_session.add(doc)
    db_session.flush()

    version = KbDocumentVersion(
        document_id=doc.id,
        version_label="v1",
        source_filename="ibc-2021-ch10.pdf",
        content_type="application/pdf",
        storage_key="s3://kb/ibc-2021-ch10.pdf",
        status=ProcessingStatus.completed,
        metadata_json={},
    )
    db_session.add(version)
    doc.current_version_id = version.id
    db_session.flush()

    chunk_a_text = (
        "Section 1006.2 Travel distance. The maximum exit access travel distance "
        "shall not exceed 250 feet in a sprinklered Group B occupancy."
    )
    chunk_b_text = (
        "Section 1905 Concrete. Minimum compressive strength for structural "
        "concrete shall be 2,500 psi at 28 days."
    )

    chunk_a_vec = embedder.embed(chunk_a_text)
    chunk_b_vec = embedder.embed(chunk_b_text)

    chunk_a = KbChunk(
        document_version_id=version.id,
        chunk_index=0,
        text=chunk_a_text,
        page_number=120,
        section_number="1006.2",
        section_title="Travel distance",
        discipline_tags=["fire-life-safety"],
        metadata_json={"embedding": chunk_a_vec, "embedding_provider": embedder.label},
    )
    chunk_b = KbChunk(
        document_version_id=version.id,
        chunk_index=1,
        text=chunk_b_text,
        page_number=420,
        section_number="1905",
        section_title="Concrete",
        discipline_tags=["structural"],
        metadata_json={"embedding": chunk_b_vec, "embedding_provider": embedder.label},
    )
    db_session.add_all([chunk_a, chunk_b])
    db_session.flush()

    req_text = (
        "Exit access travel distance in sprinklered Group B shall not exceed "
        "250 feet per IBC 1006.2.1."
    )
    req_vec = embedder.embed(req_text)
    requirement = KbRequirement(
        document_version_id=version.id,
        chunk_id=chunk_a.id,
        requirement_key="IBC-1006.2.1",
        summary="Travel distance limit for sprinklered Group B",
        normative_text=req_text,
        applicability={"_embedding": req_vec},
        discipline_tags=["fire-life-safety"],
        confidence=0.9,
    )
    db_session.add(requirement)
    db_session.commit()

    return {
        "folder_id": folder.id,
        "chunk_a_id": chunk_a.id,
        "chunk_b_id": chunk_b.id,
        "requirement_id": requirement.id,
    }


# ---------------------------------------------------------------------------
# Embedding provider
# ---------------------------------------------------------------------------


def test_hashed_embedding_is_deterministic_and_normalized(embedder: HashedEmbeddingProvider) -> None:
    v1 = embedder.embed("Exit access travel distance")
    v2 = embedder.embed("Exit access travel distance")

    assert v1 == v2
    assert len(v1) == 128
    norm = math.sqrt(sum(x * x for x in v1))
    assert norm == pytest.approx(1.0, abs=1e-6)


def test_hashed_embed_batch_matches_individual(embedder: HashedEmbeddingProvider) -> None:
    texts = ["sprinkler protection", "egress width", "concrete strength"]
    batch = embedder.embed_batch(texts)
    individual = [embedder.embed(t) for t in texts]
    assert batch == individual


def test_hashed_empty_input_is_zero_vector(embedder: HashedEmbeddingProvider) -> None:
    v = embedder.embed("")
    assert len(v) == 128
    assert all(x == 0.0 for x in v)


def test_openai_provider_falls_back_without_key() -> None:
    provider = OpenAIEmbeddingProvider(
        api_key="",
        base_url="https://api.openai.com/v1",
        model="text-embedding-3-large",
        dimensions=64,
        batch_size=8,
    )
    assert provider.is_real is False
    assert provider.label == "openai:missing-key"
    vectors = provider.embed_batch(["one", "two"])
    assert len(vectors) == 2
    assert len(vectors[0]) == 64
    # Fallback is the hashed provider, so results are deterministic.
    assert provider.embed("same") == provider.embed("same")


def test_openai_provider_falls_back_when_client_errors() -> None:
    provider = OpenAIEmbeddingProvider(
        api_key="sk-fake",
        base_url="https://api.openai.com/v1",
        model="text-embedding-3-large",
        dimensions=64,
        batch_size=8,
    )

    class _BrokenClient:
        class embeddings:  # noqa: N801 - mimicking openai client shape
            @staticmethod
            def create(*args, **kwargs):
                raise RuntimeError("network down")

    provider._client = _BrokenClient()  # type: ignore[assignment]
    vectors = provider.embed_batch(["a", "b"])
    assert len(vectors) == 2
    assert all(len(v) == 64 for v in vectors)


def test_get_embedding_provider_respects_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    # No key -> hashed
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "openai_embedding_dimensions", 256)
    reset_embedding_provider_cache()
    provider = get_embedding_provider()
    assert isinstance(provider, HashedEmbeddingProvider)
    assert provider.dimensions == 256

    # With key -> openai
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    reset_embedding_provider_cache()
    provider2 = get_embedding_provider()
    assert isinstance(provider2, OpenAIEmbeddingProvider)
    assert provider2.dimensions == 256

    reset_embedding_provider_cache()


# ---------------------------------------------------------------------------
# Cosine similarity
# ---------------------------------------------------------------------------


def test_cosine_similarity_is_symmetric_and_bounded() -> None:
    a = [1.0, 0.0, 0.0]
    b = [0.0, 1.0, 0.0]
    assert cosine_similarity(a, a) == pytest.approx(1.0)
    assert cosine_similarity(a, b) == pytest.approx(0.0)
    assert cosine_similarity(a, b) == pytest.approx(cosine_similarity(b, a))


def test_cosine_similarity_handles_empty_and_mismatched() -> None:
    assert cosine_similarity([], [1.0]) == 0.0
    assert cosine_similarity([1.0, 2.0], [1.0]) == 0.0
    assert cosine_similarity([], []) == 0.0


# ---------------------------------------------------------------------------
# Reciprocal Rank Fusion
# ---------------------------------------------------------------------------


def test_reciprocal_rank_fusion_math() -> None:
    # Classic RRF: 1 / (k + rank), with 1-indexed ranks.
    lexical = ["a", "b", "c"]
    vector = ["c", "a", "d"]
    scores = _reciprocal_rank_fusion([lexical, vector], k=60)

    # a: 1/(60+1) + 1/(60+2)
    expected_a = 1 / 61 + 1 / 62
    # b: only in lexical at rank 1 (0-indexed) -> 1/(60+2)
    expected_b = 1 / 62
    # c: rank 2 lexical + rank 0 vector
    expected_c = 1 / 63 + 1 / 61
    # d: rank 2 vector only
    expected_d = 1 / 63

    assert scores["a"] == pytest.approx(expected_a)
    assert scores["b"] == pytest.approx(expected_b)
    assert scores["c"] == pytest.approx(expected_c)
    assert scores["d"] == pytest.approx(expected_d)
    # 'a' and 'c' both appear in both rankings; their scores should beat singletons.
    assert scores["a"] > scores["b"]
    assert scores["c"] > scores["d"]


def test_rrf_empty_rankings() -> None:
    assert _reciprocal_rank_fusion([], k=60) == {}
    assert _reciprocal_rank_fusion([[], []], k=60) == {}


# ---------------------------------------------------------------------------
# Lexical scoring
# ---------------------------------------------------------------------------


def test_lexical_score_prefers_matching_terms() -> None:
    retriever = HybridRetriever(embedder=HashedEmbeddingProvider(dimensions=64))

    matched = retriever._score(
        "The building shall provide sprinkler protection and egress.",
        ["sprinkler", "egress"],
    )
    missed = retriever._score("Concrete strength and reinforcement schedule.", ["sprinkler", "egress"])

    assert matched > missed
    assert missed == 0


def test_lexical_score_handles_empty_inputs() -> None:
    retriever = HybridRetriever(embedder=HashedEmbeddingProvider(dimensions=64))
    assert retriever._score("", ["anything"]) == 0
    assert retriever._score("some text here", []) == 0


# ---------------------------------------------------------------------------
# Python-path retrieval end-to-end
# ---------------------------------------------------------------------------


def test_python_path_ranks_relevant_chunk_first(
    db_session: Session,
    embedder: HashedEmbeddingProvider,
    seeded_kb: dict[str, str],
) -> None:
    retriever = HybridRetriever(embedder=embedder, reranker=PassthroughReranker())
    results = retriever.search_kb(
        db_session,
        RetrievalQuery(
            query="sprinkler travel distance Group B",
            folder_ids=[seeded_kb["folder_id"]],
            discipline_tags=["fire-life-safety"],
            limit=5,
            include_requirements=True,
        ),
    )

    assert results, "expected at least one hit"
    # The fire-life-safety chunk should outrank the concrete chunk.
    chunk_results = [r for r in results if r.source_type == "kb_chunk"]
    assert chunk_results
    assert chunk_results[0].source_id == seeded_kb["chunk_a_id"]
    # Concrete chunk is either filtered out or ranked below.
    concrete_chunks = [r for r in chunk_results if r.source_id == seeded_kb["chunk_b_id"]]
    if concrete_chunks:
        assert concrete_chunks[0].score < chunk_results[0].score


def test_requirement_gets_a_small_bump_over_raw_chunk(
    db_session: Session,
    embedder: HashedEmbeddingProvider,
    seeded_kb: dict[str, str],
) -> None:
    retriever = HybridRetriever(embedder=embedder, reranker=PassthroughReranker())
    results = retriever.search_kb(
        db_session,
        RetrievalQuery(
            query="exit access travel distance sprinkler",
            folder_ids=[seeded_kb["folder_id"]],
            limit=5,
            include_requirements=True,
        ),
    )

    reqs = [r for r in results if r.source_type == "kb_requirement"]
    chunks = [r for r in results if r.source_type == "kb_chunk"]
    assert reqs, "requirement should be retrieved"
    assert chunks, "chunk should also be retrieved"
    # The extracted requirement represents a stronger signal than the raw chunk
    # and should rank at least as high.
    assert reqs[0].score >= chunks[0].score


def test_python_path_empty_query_returns_nothing(
    db_session: Session,
    embedder: HashedEmbeddingProvider,
    seeded_kb: dict[str, str],
) -> None:
    retriever = HybridRetriever(embedder=embedder, reranker=PassthroughReranker())
    results = retriever.search_kb(
        db_session,
        RetrievalQuery(query="   ", folder_ids=[seeded_kb["folder_id"]], limit=5),
    )
    assert results == []


def test_folder_filter_excludes_other_folders(
    db_session: Session,
    embedder: HashedEmbeddingProvider,
    seeded_kb: dict[str, str],
) -> None:
    retriever = HybridRetriever(embedder=embedder, reranker=PassthroughReranker())
    results = retriever.search_kb(
        db_session,
        RetrievalQuery(
            query="sprinkler travel distance",
            folder_ids=["nonexistent-folder-id"],
            limit=5,
        ),
    )
    assert results == []


# ---------------------------------------------------------------------------
# Postgres probe
# ---------------------------------------------------------------------------


def test_postgres_probe_returns_false_on_sqlite(
    db_session: Session, embedder: HashedEmbeddingProvider
) -> None:
    retriever = HybridRetriever(embedder=embedder)
    assert retriever._postgres_vector_available(db_session) is False


# ---------------------------------------------------------------------------
# Rerankers
# ---------------------------------------------------------------------------


def _fake_result(source_id: str, score: float, title: str = "doc") -> SearchResult:
    return SearchResult(
        source_type="kb_chunk",
        source_id=source_id,
        title=title,
        score=score,
        snippet=f"snippet for {source_id}",
        metadata={},
    )


def test_passthrough_reranker_preserves_order() -> None:
    candidates = [_fake_result("a", 0.9), _fake_result("b", 0.5), _fake_result("c", 0.1)]
    out = PassthroughReranker().rerank("q", candidates, top_k=2)
    assert [r.source_id for r in out] == ["a", "b"]


def test_llm_reranker_falls_back_when_llm_disabled() -> None:
    class _DisabledLLM:
        label = "stub"
        is_enabled = False

        def complete_json(self, **kwargs):  # pragma: no cover - shouldn't be called
            raise AssertionError("LLM should not be invoked when disabled")

    reranker = LLMReranker(llm=_DisabledLLM())
    candidates = [_fake_result("a", 0.9), _fake_result("b", 0.5)]
    out = reranker.rerank("q", candidates, top_k=2)
    assert [r.source_id for r in out] == ["a", "b"]


def test_llm_reranker_reorders_with_llm_scores() -> None:
    class _FakeLLM:
        label = "fake"
        is_enabled = True

        def complete_json(self, **kwargs):
            # Index 1 ("b") wins with score 0.95; index 0 ("a") gets 0.1.
            return {"scores": [{"index": 0, "score": 0.1}, {"index": 1, "score": 0.95}]}

    reranker = LLMReranker(llm=_FakeLLM())
    candidates = [_fake_result("a", 0.9), _fake_result("b", 0.5)]
    out = reranker.rerank("q", candidates, top_k=2)
    # Even though "a" had the higher hybrid score, LLM reranking lifts "b".
    assert [r.source_id for r in out] == ["b", "a"]


def test_llm_reranker_falls_back_on_malformed_payload() -> None:
    class _GarbageLLM:
        label = "fake"
        is_enabled = True

        def complete_json(self, **kwargs):
            return {"not_scores": "oops"}

    reranker = LLMReranker(llm=_GarbageLLM())
    candidates = [_fake_result("a", 0.9), _fake_result("b", 0.5)]
    out = reranker.rerank("q", candidates, top_k=2)
    assert [r.source_id for r in out] == ["a", "b"]


def test_llm_reranker_ignores_out_of_range_indices() -> None:
    class _WildLLM:
        label = "fake"
        is_enabled = True

        def complete_json(self, **kwargs):
            return {
                "scores": [
                    {"index": 99, "score": 0.99},  # out of range, ignored
                    {"index": 1, "score": 0.9},  # picks "b"
                ]
            }

    reranker = LLMReranker(llm=_WildLLM())
    candidates = [_fake_result("a", 0.8), _fake_result("b", 0.1)]
    out = reranker.rerank("q", candidates, top_k=2)
    assert out[0].source_id == "b"
