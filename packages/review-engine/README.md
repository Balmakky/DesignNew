# Review Engine Boundary

The deterministic MVP workflow lives in `apps/api/app/services/review_engine.py`.

Modules are intentionally constrained:

- classifier
- preprocessor/question generator
- applicability planner
- regulation retriever
- design evidence retriever
- issue synthesizer
- verifier

Future LLM calls should be inserted inside module boundaries and must return typed outputs.

