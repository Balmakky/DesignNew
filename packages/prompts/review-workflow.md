# Review Workflow Prompt Contract

LLM-backed modules must return structured JSON matching the API schemas. They should:

- cite regulation chunks by document title, version, section, page, and chunk id
- cite design evidence by file, page/sheet, snippet, and coordinates when available
- prefer `needs_more_info` over unsupported pass/fail conclusions
- keep reasoning summaries concise and auditable
- never use regulation text from outside the selected code pack

