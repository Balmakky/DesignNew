from sqlalchemy.orm import Session

from app.models import ChatMessage, ChatThread, ReviewIssue, ReviewRun, Submission
from app.schemas import SearchResult
from app.services.llm import LLMProvider, get_llm_provider
from app.services.retrieval import HybridRetriever, RetrievalQuery


class GroundedChatService:
    def __init__(self, retriever: HybridRetriever, llm: LLMProvider | None = None) -> None:
        self.retriever = retriever
        self.llm = llm or get_llm_provider()

    def chat(self, db: Session, submission: Submission, message: str) -> ChatThread:
        thread = db.query(ChatThread).filter(ChatThread.submission_id == submission.id).first()
        if thread is None:
            thread = ChatThread(submission_id=submission.id, title="Submission chat")
            db.add(thread)
            db.flush()

        db.add(ChatMessage(thread_id=thread.id, role="user", content=message, citations=[]))
        kb_hits = self.retriever.search_kb(
            db,
            RetrievalQuery(
                query=message,
                folder_ids=submission.selected_kb_folder_ids,
                limit=4,
            ),
        )
        design_hits = self.retriever.search_submission_evidence(db, submission, message, limit=3)
        issues = (
            db.query(ReviewIssue)
            .join(ReviewIssue.review_run)
            .filter(ReviewRun.submission_id == submission.id)
            .order_by(ReviewIssue.created_at.desc())
            .limit(5)
            .all()
        )
        citations = [
            {"type": hit.source_type, "title": hit.title, "source_id": hit.source_id, **hit.metadata}
            for hit in [*kb_hits, *design_hits]
        ]
        answer = self._compose_answer(message, kb_hits, design_hits, issues)
        db.add(ChatMessage(thread_id=thread.id, role="assistant", content=answer, citations=citations))
        db.commit()
        db.refresh(thread)
        return thread

    def _compose_answer(self, message, kb_hits, design_hits, issues) -> str:
        if not kb_hits and not design_hits and not issues:
            return (
                "I cannot answer that from grounded session evidence yet. Upload relevant design/context files "
                "or select an applicable code pack, then rerun retrieval."
            )
        if self.llm.is_enabled:
            source_pack = {
                "question": message,
                "regulation_hits": [hit.model_dump() for hit in kb_hits],
                "design_hits": [hit.model_dump() for hit in design_hits],
                "issues": [
                    {
                        "issue_code": issue.issue_code,
                        "title": issue.title,
                        "status": issue.status.value,
                        "severity": issue.severity.value,
                        "gap_analysis": issue.gap_analysis,
                        "recommendation": issue.recommendation,
                    }
                    for issue in issues
                ],
            }
            result = self.llm.complete(
                system=(
                    "You are a grounded construction compliance copilot. "
                    "Answer using only the supplied session sources. "
                    "If the sources are insufficient, say what is missing. "
                    "Do not make unsupported compliance determinations."
                ),
                user=f"Answer the user question from these sources:\n{source_pack}",
                temperature=0.1,
            )
            if result.used_provider and result.content.strip():
                return result.content.strip()

        parts = ["Grounded answer based on the current session:"]
        if kb_hits:
            parts.append(f"- Regulation basis: {kb_hits[0].title}: {kb_hits[0].snippet[:260]}")
        if design_hits:
            parts.append(f"- Session evidence: {design_hits[0].title}: {design_hits[0].snippet[:260]}")
        if issues:
            parts.append(f"- Related issue: {issues[0].issue_code} {issues[0].title} ({issues[0].status.value}).")
        parts.append(
            "I am not treating missing evidence as compliance; where the uploaded material is incomplete, the conclusion remains needs_more_info."
        )
        return "\n".join(parts)


class KnowledgeBaseChatService:
    def __init__(self, retriever: HybridRetriever, llm: LLMProvider | None = None) -> None:
        self.retriever = retriever
        self.llm = llm or get_llm_provider()

    def ask(self, db: Session, message: str, folder_ids: list[str], limit: int = 6) -> tuple[str, list[SearchResult], bool]:
        kb_hits = self.retriever.search_kb(
            db,
            RetrievalQuery(query=message, folder_ids=folder_ids, limit=limit),
        )
        if not kb_hits:
            return (
                "I could not find grounded regulation evidence for that question in the selected knowledge base scope. "
                "Try a more specific code topic, section, or discipline, or upload the missing regulation set.",
                [],
                False,
            )
        answer = self._compose_answer(message, kb_hits)
        return answer, kb_hits, True

    def _compose_answer(self, message: str, kb_hits: list[SearchResult]) -> str:
        if self.llm.is_enabled:
            result = self.llm.complete(
                system=(
                    "You are a grounded construction code copilot. "
                    "Answer only from the supplied regulation retrieval results. "
                    "Do not claim compliance with a design because no design evidence was provided. "
                    "Be explicit when the retrieved regulation text is incomplete or ambiguous. "
                    "Reference the document title and any section, page, or requirement key that appears in the supplied metadata."
                ),
                user=(
                    "Answer the question using only these regulation retrieval results.\n"
                    f"Question: {message}\n"
                    f"Retrieved results: {[hit.model_dump() for hit in kb_hits]}"
                ),
                temperature=0.1,
            )
            if result.used_provider and result.content.strip():
                return result.content.strip()

        top = kb_hits[:3]
        lines = ["Grounded KB answer based on retrieved regulation evidence:"]
        for hit in top:
            metadata = hit.metadata or {}
            reference = metadata.get("section_number") or metadata.get("requirement_key") or metadata.get("page_number") or hit.source_id
            lines.append(f"- {hit.title} [{reference}]: {hit.snippet[:320]}")
        lines.append("This answer is limited to uploaded regulation evidence and does not evaluate project-specific design compliance on its own.")
        return "\n".join(lines)
