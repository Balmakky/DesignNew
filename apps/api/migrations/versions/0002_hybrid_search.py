"""hybrid search: pgvector embeddings + tsvector lexical index

Revision ID: 0002_hybrid_search
Revises: 0001_initial_schema
Create Date: 2026-04-23

Adds a real hybrid-retrieval substrate on Postgres:
  * enables the pgvector extension
  * adds embedding vector columns on kb_chunks and kb_requirements
  * adds generated tsvector columns for BM25-style lexical search
  * creates ivfflat (cosine) and GIN indexes to back them

On SQLite this migration is a no-op. The portable code path in
app.services.retrieval still works by scoring the JSON-stored embedding
in metadata_json against a Python cosine routine.
"""

from alembic import op

revision = "0002_hybrid_search"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

# Keep in sync with settings.openai_embedding_dimensions. Vector column
# dimension is part of the schema and cannot be parameterized per row.
EMBED_DIM = 1536


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        # SQLite / other dialects: retrieval falls back to Python cosine
        # over embeddings stored in metadata_json. No schema change needed.
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        f"ALTER TABLE kb_chunks "
        f"ADD COLUMN IF NOT EXISTS embedding vector({EMBED_DIM})"
    )
    op.execute(
        f"ALTER TABLE kb_requirements "
        f"ADD COLUMN IF NOT EXISTS embedding vector({EMBED_DIM})"
    )

    # Generated tsvector columns. Using english config by default; swap to
    # 'simple' if you ingest non-English codes and want token-exact match.
    op.execute(
        "ALTER TABLE kb_chunks "
        "ADD COLUMN IF NOT EXISTS lexical_tsv tsvector "
        "GENERATED ALWAYS AS (to_tsvector('english', coalesce(text, ''))) STORED"
    )
    op.execute(
        "ALTER TABLE kb_requirements "
        "ADD COLUMN IF NOT EXISTS lexical_tsv tsvector "
        "GENERATED ALWAYS AS ("
        "to_tsvector('english', coalesce(summary, '') || ' ' || coalesce(normative_text, ''))"
        ") STORED"
    )

    # ivfflat index for cosine distance. 'lists' should scale with row count
    # (rule of thumb: sqrt(rows)); 100 is a reasonable MVP default.
    op.execute(
        "CREATE INDEX IF NOT EXISTS kb_chunks_embedding_idx "
        "ON kb_chunks USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS kb_requirements_embedding_idx "
        "ON kb_requirements USING ivfflat (embedding vector_cosine_ops) WITH (lists = 100)"
    )

    op.execute(
        "CREATE INDEX IF NOT EXISTS kb_chunks_lexical_tsv_idx "
        "ON kb_chunks USING GIN (lexical_tsv)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS kb_requirements_lexical_tsv_idx "
        "ON kb_requirements USING GIN (lexical_tsv)"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP INDEX IF EXISTS kb_requirements_lexical_tsv_idx")
    op.execute("DROP INDEX IF EXISTS kb_chunks_lexical_tsv_idx")
    op.execute("DROP INDEX IF EXISTS kb_requirements_embedding_idx")
    op.execute("DROP INDEX IF EXISTS kb_chunks_embedding_idx")
    op.execute("ALTER TABLE kb_requirements DROP COLUMN IF EXISTS lexical_tsv")
    op.execute("ALTER TABLE kb_chunks DROP COLUMN IF EXISTS lexical_tsv")
    op.execute("ALTER TABLE kb_requirements DROP COLUMN IF EXISTS embedding")
    op.execute("ALTER TABLE kb_chunks DROP COLUMN IF EXISTS embedding")
    # Leave the extension in place; other tables or apps may depend on it.
