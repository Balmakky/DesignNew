# Retrieval Package Boundary

The MVP implementation lives in `apps/api/app/services/retrieval.py`.

Production retrieval should keep the same contract while adding:

- Postgres full-text indexes
- pgvector embeddings
- query expansion over extracted requirement objects
- section/cross-reference graph enrichment
- tenant-aware access filters

