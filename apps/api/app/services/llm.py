import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


# Hard 5-minute cap on every LLM HTTP call. Without an explicit read
# timeout, an Anthropic call that stalls mid-stream can hang the worker
# indefinitely — every worker slot stays occupied, the priority queue
# can't be drained, and reviews sit "queued" forever waiting for an
# ingestion task that will never finish. The split timeouts also mean a
# DNS / TCP-level stall fails fast (10s connect) instead of waiting the
# full read budget. ``write`` covers large vision-API payloads (base64
# images can be several MB).
_LLM_HTTP_TIMEOUT = httpx.Timeout(
    connect=10.0,
    read=300.0,
    write=60.0,
    pool=10.0,
)


@dataclass(frozen=True)
class LLMResult:
    content: str
    used_provider: bool
    model: str


class LLMProvider:
    @property
    def is_enabled(self) -> bool:
        return False

    @property
    def label(self) -> str:
        return "deterministic-fallback"

    def complete(self, system: str, user: str, temperature: float = 0.1) -> LLMResult:
        return LLMResult(content="", used_provider=False, model=self.label)

    def complete_json(self, system: str, user: str, temperature: float = 0.1) -> dict[str, Any]:
        result = self.complete(system, user, temperature)
        if not result.used_provider:
            return {}
        return parse_json_object(result.content)

    def complete_json_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        return {}

    def complete_text_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> str:
        return ""


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, api_key: str, base_url: str, model: str) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    @property
    def is_enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def label(self) -> str:
        return f"openai-compatible:{self.model}" if self.is_enabled else "deterministic-fallback"

    def complete(self, system: str, user: str, temperature: float = 0.1) -> LLMResult:
        if not self.is_enabled:
            return LLMResult(content="", used_provider=False, model=self.label)
        try:
            with httpx.Client(timeout=_LLM_HTTP_TIMEOUT) as client:
                response = client.post(
                    f"{self.base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "temperature": temperature,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
                response.raise_for_status()
                payload = response.json()
                content = payload["choices"][0]["message"]["content"]
                return LLMResult(content=content, used_provider=True, model=self.model)
        except Exception:
            logger.exception("LLM provider call failed; falling back to deterministic workflow")
            return LLMResult(content="", used_provider=False, model="deterministic-fallback")


class AnthropicProvider(LLMProvider):
    def __init__(self, api_key: str, base_url: str, model: str) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    @property
    def is_enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def label(self) -> str:
        return f"anthropic:{self.model}" if self.is_enabled else f"anthropic:{self.model}:missing-key"

    def complete(self, system: str, user: str, temperature: float = 0.1) -> LLMResult:
        if not self.is_enabled:
            return LLMResult(content="", used_provider=False, model=self.label)
        try:
            with httpx.Client(timeout=_LLM_HTTP_TIMEOUT) as client:
                response = client.post(
                    f"{self.base_url}/v1/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": self.model,
                        # 8192 (was 4096) — synthesis prompts now include
                        # the CITATION FIDELITY guardrail + ALLOWED
                        # CITATIONS block, so the request is bigger AND
                        # the expected JSON response (multi-paragraph
                        # requirement_summary + gap_analysis + recommendation)
                        # easily runs 2000+ output tokens. At 4096 the
                        # response was truncating mid-JSON, parse_json_object
                        # returned {}, and synthesis fell back to the
                        # deterministic "Topic spans N clauses" boilerplate.
                        "max_tokens": 8192,
                        "system": system,
                        "messages": [{"role": "user", "content": user}],
                    },
                )
                if response.status_code >= 400:
                    logger.error("Anthropic API error %s: %s", response.status_code, response.text[:1000])
                    response.raise_for_status()
                payload = response.json()
                text_blocks = [
                    block.get("text", "")
                    for block in payload.get("content", [])
                    if isinstance(block, dict) and block.get("type") == "text"
                ]
                return LLMResult(content="\n".join(text_blocks).strip(), used_provider=True, model=self.model)
        except Exception:
            logger.exception("Anthropic provider call failed; falling back to deterministic workflow")
            return LLMResult(content="", used_provider=False, model="deterministic-fallback")

    def complete_json_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        text = self._complete_text_with_images(system, user, images, temperature)
        if not text:
            return {}
        return parse_json_object(text)

    def complete_text_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> str:
        """Vision call that returns raw text (e.g. Markdown) — no JSON parse.

        Used by the vision extractor to OCR a page into clean Markdown.
        Returns empty string on failure; the caller decides whether to
        escalate to a premium model or fall back to the deterministic path.
        """
        return self._complete_text_with_images(system, user, images, temperature, max_tokens)

    def complete_with_tools(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_executor,  # callable(name, input) -> Any (JSON-serializable)
        temperature: float | None = None,
        max_iterations: int = 8,
        max_tokens: int = 4096,
    ) -> dict[str, Any]:
        """Run a Claude tool-use conversation to completion.

        ``messages`` is the existing conversation history (Anthropic
        message format). ``tools`` is the tool schema array that Claude
        sees. ``tool_executor`` is a callable the loop invokes when
        Claude requests a tool — it should return a JSON-serializable
        result that gets fed back as a ``tool_result``.

        Loops until Claude returns a ``stop_reason`` of ``end_turn`` or
        the iteration budget is exhausted (a runaway loop guard). The
        return is a dict with:
          * ``messages`` — the full message history including all the
            tool_use / tool_result pairs and the final assistant text.
            The chat endpoint persists this for the next turn.
          * ``final_text`` — the last assistant text block, ready to
            render in chat.
          * ``iterations`` — number of round-trips with Claude (useful
            for cost / debugging surfacing).
          * ``tool_calls`` — flat list of {name, input, result} for
            every tool the model invoked.
        """
        if not self.is_enabled:
            return {
                "messages": messages,
                "final_text": "(LLM provider is not configured. Add an API key to enable the assistant.)",
                "iterations": 0,
                "tool_calls": [],
            }

        history: list[dict[str, Any]] = list(messages)
        tool_calls: list[dict[str, Any]] = []
        iterations = 0
        final_text = ""

        while iterations < max_iterations:
            iterations += 1
            # Build the request body. Some newer Claude variants
            # (notably claude-opus-4-7) reject ``temperature`` outright
            # — they manage stochasticity internally and treat the param
            # as deprecated. We only include it when the caller passed
            # an explicit value, so the assistant works across model
            # generations without per-model branching.
            body: dict[str, Any] = {
                "model": self.model,
                "max_tokens": max_tokens,
                "system": system,
                "tools": tools,
                "messages": history,
            }
            if temperature is not None:
                body["temperature"] = temperature
            try:
                with httpx.Client(timeout=_LLM_HTTP_TIMEOUT) as client:
                    response = client.post(
                        f"{self.base_url}/v1/messages",
                        headers={
                            "x-api-key": self.api_key,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json=body,
                    )
                    if response.status_code >= 400:
                        logger.error(
                            "Anthropic tool-use error %s: %s",
                            response.status_code, response.text[:1200],
                        )
                        response.raise_for_status()
                    payload = response.json()
            except Exception as exc:
                logger.exception("Tool-use call failed at iteration %d", iterations)
                final_text = f"(The assistant ran into an error: {exc})"
                break

            stop_reason = payload.get("stop_reason")
            content_blocks = payload.get("content") or []
            # Persist the assistant turn — text + tool_use blocks both go
            # back into history so the next round-trip has the full
            # picture (and the persisted chat thread reflects what really
            # happened).
            history.append({"role": "assistant", "content": content_blocks})

            text_parts: list[str] = []
            tool_uses: list[dict[str, Any]] = []
            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    text_parts.append(str(block.get("text") or ""))
                elif block.get("type") == "tool_use":
                    tool_uses.append(block)

            final_text = "\n".join(t for t in text_parts if t).strip()

            if not tool_uses or stop_reason == "end_turn":
                # Model is done — either it answered or it has no more
                # tools to call.
                break

            # Execute every tool Claude requested in this turn, and feed
            # the results back as a single user-role message containing
            # one tool_result per tool_use.
            #
            # The tool_executor protocol supports two return shapes:
            #   * a string / JSON-serializable value → wrapped as a
            #     plain text tool_result (default behaviour).
            #   * a dict with the reserved key ``_tool_content`` → the
            #     value is used directly as the tool_result's content
            #     array. This lets tools return mixed text + image
            #     content blocks (used by the vision-grounded synthesis
            #     loop to feed page renders back into the model).
            tool_result_blocks: list[dict[str, Any]] = []
            for tu in tool_uses:
                tool_name = str(tu.get("name") or "")
                tool_input = tu.get("input") or {}
                tool_use_id = str(tu.get("id") or "")
                content: Any
                summary_for_log: str
                try:
                    result = tool_executor(tool_name, tool_input)
                    if (
                        isinstance(result, dict)
                        and "_tool_content" in result
                        and isinstance(result["_tool_content"], list)
                    ):
                        # Multi-modal tool result — pass content blocks
                        # through verbatim. We still record a short text
                        # summary in the audit log so the trace doesn't
                        # carry full base64 image payloads.
                        content = result["_tool_content"]
                        summary_for_log = str(
                            result.get("_log_summary")
                            or f"[{len(content)} content block(s)]"
                        )[:2000]
                    elif isinstance(result, str):
                        content = result
                        summary_for_log = result[:2000]
                    else:
                        content = json.dumps(result, default=str)[:60_000]
                        summary_for_log = content[:2000]
                    is_error = False
                except Exception as exc:
                    logger.exception("Tool %s failed", tool_name)
                    content = f"Tool {tool_name} raised: {type(exc).__name__}: {exc}"
                    summary_for_log = content
                    is_error = True
                # The frontend needs the FULL content (same string Claude
                # sees) so it can JSON.parse + dispatch to the correct
                # rich-card renderer. Truncating to 2KB invalidates the
                # JSON mid-string and forces the renderer to fall back
                # to a raw <pre> dump. Keep ``summary_for_log`` for the
                # server-side log line, but ship ``content`` to the UI.
                tool_calls.append({
                    "name": tool_name,
                    "input": tool_input,
                    "result": (
                        content
                        if isinstance(content, str)
                        else summary_for_log
                    ),
                    "log_summary": summary_for_log,
                    "error": is_error,
                })
                tool_result_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": content,
                    **({"is_error": True} if is_error else {}),
                })
            history.append({"role": "user", "content": tool_result_blocks})

        if iterations >= max_iterations and not final_text:
            final_text = (
                "(Reached the maximum number of tool-use iterations without a final answer. "
                "Try asking a more specific question.)"
            )

        return {
            "messages": history,
            "final_text": final_text,
            "iterations": iterations,
            "tool_calls": tool_calls,
        }

    def _complete_text_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float,
        max_tokens: int = 4096,
    ) -> str:
        if not self.is_enabled or not images:
            return ""
        content: list[dict[str, Any]] = [{"type": "text", "text": user}]
        for image in images:
            content.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": image["media_type"],
                        "data": image["data"],
                    },
                }
            )

        # Newer Claude variants (claude-opus-4-7, etc.) reject the
        # ``temperature`` parameter as deprecated — they manage
        # stochasticity internally. The first call optimistically
        # includes temperature; if Anthropic returns the specific
        # deprecation 400, we retry once without it. The retry path
        # is also what gets stored as the new default for this
        # process so subsequent calls skip the doomed first attempt.
        return self._call_vision_with_temperature_fallback(
            system=system,
            content=content,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    # Process-wide flag flipped to True the first time Anthropic
    # rejects ``temperature`` for the configured model. Avoids paying
    # the 400-retry tax on every subsequent vision call.
    _temperature_deprecated_for_model: bool = False

    def _call_vision_with_temperature_fallback(
        self,
        *,
        system: str,
        content: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
        }
        if not type(self)._temperature_deprecated_for_model:
            body["temperature"] = temperature

        def _post(payload: dict[str, Any]) -> "httpx.Response":
            with httpx.Client(timeout=_LLM_HTTP_TIMEOUT) as client:
                return client.post(
                    f"{self.base_url}/v1/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json=payload,
                )

        try:
            response = _post(body)
            if response.status_code == 400 and "temperature" in body:
                # Inspect the body for the specific deprecation
                # string. We retry only on that signature so we don't
                # silently strip temperature for unrelated 400s.
                error_text = response.text or ""
                if "temperature" in error_text and "deprecated" in error_text:
                    logger.info(
                        "Anthropic deprecated 'temperature' for %s — "
                        "retrying without it and remembering for "
                        "subsequent calls.",
                        self.model,
                    )
                    type(self)._temperature_deprecated_for_model = True
                    body.pop("temperature", None)
                    response = _post(body)
            if response.status_code >= 400:
                logger.error(
                    "Anthropic vision API error %s: %s",
                    response.status_code,
                    response.text[:1000],
                )
                response.raise_for_status()
            payload = response.json()
            return "\n".join(
                block.get("text", "")
                for block in payload.get("content", [])
                if isinstance(block, dict) and block.get("type") == "text"
            )
        except Exception:
            logger.exception("Anthropic vision provider call failed; falling back")
            return ""


class GeminiProvider(LLMProvider):
    """Google Gemini provider — vision-first.

    We use Gemini as a vision specialist for the KB ingestion pipeline
    (transcribing PDF pages to Markdown) where its multimodal encoder
    has historically been strongest. Tool-use / agentic synthesis stays
    on Anthropic; this provider implements the subset the vision
    extractor calls into:

      * ``complete_text_with_images`` — vision OCR returning raw text.
      * ``complete`` — pure text fallback (used by tests / dry-runs).

    JSON-with-images and tool-use are deliberately not implemented.
    Callers that need them either route to Anthropic or fall back to
    the deterministic path.

    Why raw HTTP instead of ``google-generativeai``? Two reasons:
    1. We already require ``httpx`` for the Anthropic + OpenAI calls, so
       reusing the same client keeps timeout / proxy / retry behaviour
       uniform across providers.
    2. The SDK changes shape every couple of months; the REST API is
       stable. One less moving piece.

    Auth: the canonical Gemini REST endpoint takes ``?key=<api_key>``
    as a query string. We send it as a header (``x-goog-api-key``) too
    so the URL doesn't show the key in upstream proxy logs.
    """

    def __init__(self, api_key: str, base_url: str, model: str) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model

    @property
    def is_enabled(self) -> bool:
        return bool(self.api_key)

    @property
    def label(self) -> str:
        return f"gemini:{self.model}" if self.is_enabled else f"gemini:{self.model}:missing-key"

    def _endpoint(self) -> str:
        return f"{self.base_url}/v1beta/models/{self.model}:generateContent"

    def _post(self, body: dict[str, Any]) -> "httpx.Response":
        with httpx.Client(timeout=_LLM_HTTP_TIMEOUT) as client:
            return client.post(
                self._endpoint(),
                params={"key": self.api_key},
                headers={
                    "x-goog-api-key": self.api_key,
                    "content-type": "application/json",
                },
                json=body,
            )

    def complete(self, system: str, user: str, temperature: float = 0.1) -> LLMResult:
        if not self.is_enabled:
            return LLMResult(content="", used_provider=False, model=self.label)
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": 4096,
            },
        }
        try:
            response = self._post(body)
            if response.status_code >= 400:
                logger.error(
                    "Gemini API error %s: %s",
                    response.status_code,
                    response.text[:1000],
                )
                response.raise_for_status()
            payload = response.json()
            text = _gemini_extract_text(payload)
            return LLMResult(content=text.strip(), used_provider=True, model=self.model)
        except Exception:
            logger.exception("Gemini provider call failed; falling back to deterministic workflow")
            return LLMResult(content="", used_provider=False, model="deterministic-fallback")

    def complete_text_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
        max_tokens: int = 4096,
    ) -> str:
        """Vision call returning raw text (e.g. Markdown).

        Images are passed as Anthropic-style ``{"media_type", "data"}``
        dicts so the call signature is interchangeable with
        AnthropicProvider; we translate to Gemini's ``inline_data`` shape
        internally.
        """
        if not self.is_enabled or not images:
            return ""

        parts: list[dict[str, Any]] = [{"text": user}]
        for image in images:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": image["media_type"],
                        "data": image["data"],
                    }
                }
            )

        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
            },
        }
        try:
            response = self._post(body)
            if response.status_code >= 400:
                logger.error(
                    "Gemini vision API error %s: %s",
                    response.status_code,
                    response.text[:1000],
                )
                response.raise_for_status()
            payload = response.json()
            return _gemini_extract_text(payload)
        except Exception:
            logger.exception("Gemini vision provider call failed; falling back")
            return ""

    def complete_json_with_images(
        self,
        system: str,
        user: str,
        images: list[dict[str, str]],
        temperature: float = 0.1,
    ) -> dict[str, Any]:
        text = self.complete_text_with_images(
            system=system,
            user=user,
            images=images,
            temperature=temperature,
        )
        if not text:
            return {}
        return parse_json_object(text)


def _gemini_extract_text(payload: dict[str, Any]) -> str:
    """Pull every text part out of Gemini's response envelope.

    Gemini returns ``candidates[0].content.parts[*].text`` — and
    occasionally finishes with a non-text safety block instead. We
    concatenate every text part defensively and let the caller decide
    whether the (possibly empty) result is good enough.
    """
    candidates = payload.get("candidates") or []
    if not candidates:
        return ""
    content = (candidates[0] or {}).get("content") or {}
    parts = content.get("parts") or []
    text_parts = [
        str(p.get("text", ""))
        for p in parts
        if isinstance(p, dict) and "text" in p
    ]
    return "\n".join(t for t in text_parts if t)


def parse_json_object(content: str) -> dict[str, Any]:
    """Extract a JSON object from a model response, robustly.

    Handles all the ways Claude / GPT can wrap a JSON answer:
      * Bare JSON.
      * Markdown fences (```json ... ``` or ``` ... ```).
      * JSON with explanatory prose before and/or after.
      * Multiple candidate brace-pairs in the response — picks the
        first complete top-level object and ignores the rest.

    Returns ``{}`` when nothing parseable is found. Logs the head of
    the offending content at WARNING so failures don't disappear into
    the deterministic-fallback path silently.
    """

    text = content.strip()
    if not text:
        return {}

    # Strip markdown code fences ("```json\n...\n```" or just "```\n...\n```").
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
        text = text.strip()

    # Fast path: response is already pure JSON.
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass

    # Slow path: brace-counting extractor that finds the first complete
    # top-level JSON object inside the response, even if it's wrapped in
    # explanatory prose ("Here is the analysis:\n{...}\nHope this helps").
    # The previous greedy regex `\{.*\}` failed when prose followed the
    # JSON because it would match through to the last `}` anywhere in
    # the string, picking up trailing junk.
    candidate = _find_first_balanced_json_object(text)
    if candidate:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    logger.warning(
        "parse_json_object: could not extract a JSON object from LLM response "
        "(len=%d). First 400 chars: %r",
        len(content),
        content[:400],
    )
    return {}


def _find_first_balanced_json_object(text: str) -> str | None:
    """Return the substring of ``text`` containing the first complete
    top-level JSON object, by scanning for balanced braces while
    respecting string-literal boundaries and escape sequences.

    None if no balanced object can be found.
    """
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _build_provider(model_override: str | None = None) -> LLMProvider:
    provider = settings.llm_provider.lower()
    if provider in {"anthropic", "claude"}:
        return AnthropicProvider(
            api_key=settings.anthropic_api_key,
            base_url=settings.anthropic_base_url,
            model=model_override or settings.anthropic_model,
        )
    if provider in {"openai", "openai-compatible", "azure-openai"}:
        return OpenAICompatibleProvider(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
            model=model_override or settings.openai_model,
        )
    return LLMProvider()


def get_llm_provider() -> LLMProvider:
    """Premium model used for user-facing analysis work (review engine, KB
    Copilot, chat, reranker). Low volume, high-reasoning."""
    return _build_provider()


def get_ingestion_llm_provider(model_override: str | None = None) -> LLMProvider:
    """Cheaper model used for bulk requirement extraction during KB ingestion.

    High volume, structured extraction — a small model is sufficient. The
    optional ``model_override`` argument lets callers pass a model resolved
    from DB at upload time (e.g. the admin's Settings-page pick), falling
    back to the env-configured default when None.
    """
    if model_override:
        return _build_provider(model_override=model_override)
    provider = settings.llm_provider.lower()
    if provider in {"anthropic", "claude"}:
        return _build_provider(model_override=settings.anthropic_ingestion_model)
    if provider in {"openai", "openai-compatible", "azure-openai"}:
        return _build_provider(model_override=settings.openai_ingestion_model)
    return _build_provider()


def get_synthesis_llm_provider() -> LLMProvider:
    """Mid-tier model for review-engine synthesis + critique.

    Synthesis is the platform's dominant LLM workload (one call per
    finding, plus vision-tool round-trips, plus critique pass) — and
    it's a structured-prose-from-supplied-evidence task, not a deep
    reasoning task. Sonnet 4.5/4.6 handles this at the same quality
    as Opus, runs 2-3× faster per call, and costs about 1/5 as much
    per token. On a 17-cluster review with vision tool-use, that's
    the difference between an 8-minute pipeline and a 3-minute one.

    Opus stays available via ``get_llm_provider()`` for the user-
    facing analysis calls (KB Copilot, chat, reranker) where the
    extra reasoning depth shows up in the answer.

    OpenAI fallback uses gpt-4.1-mini as the equivalent mid-tier
    when LLM_PROVIDER=openai. (gpt-4.1 / gpt-4o are also fine —
    flip via env if your account is provisioned for them.)
    """
    provider = settings.llm_provider.lower()
    if provider in {"anthropic", "claude"}:
        return _build_provider(model_override=settings.anthropic_synthesis_model)
    # Other providers: use the existing analysis model (which already
    # selects mid-tier for non-Anthropic stacks).
    return _build_provider()


def get_classifier_llm_provider() -> LLMProvider:
    """Fast/cheap model for high-volume classification work — sheet
    inventory, document-type detection, scope routing. These are
    bounded vision/text classification tasks where Haiku is plenty
    and ~5–10x faster than Opus per call.

    On a 30-page submission, switching from Opus to Haiku for the
    inventory pass alone saves ~30–60 seconds of wall-clock per
    review at no quality loss for the "what's on this sheet?" task.
    Reuses the vision_extractor_model_cheap setting so a single env
    var controls the cheap-vision tier across the platform.
    """
    provider = settings.llm_provider.lower()
    if provider in {"anthropic", "claude"}:
        return _build_provider(model_override=settings.vision_extractor_model_cheap)
    # Other providers: fall back to ingestion-model selection, which
    # is already the cheap-tier OpenAI choice (gpt-4.1-mini).
    return get_ingestion_llm_provider()


# ---------------------------------------------------------------------------
# Model catalog for the Settings > Ingestion model picker.
#
# Hard-coded on purpose: the UI needs labels, descriptions, and cost
# rankings that Anthropic's API won't give us, and we don't want "any
# string at all" being pasted into the picker.
# ---------------------------------------------------------------------------


# Key matches app_settings.key.
INGESTION_MODEL_SETTING_KEY = "ingestion_anthropic_model"


INGESTION_MODEL_CATALOG: list[dict[str, str | int]] = [
    {
        "id": "claude-haiku-4-5-20251001",
        "label": "Claude Haiku 4.5",
        "description": (
            "Fastest, cheapest. Plenty for structured requirement extraction "
            "from regulation chunks. Recommended default for bulk ingestion."
        ),
        "tier": "fast",
        "cost_rank": 1,
    },
    {
        "id": "claude-sonnet-4-6",
        "label": "Claude Sonnet 4.6",
        "description": (
            "Balanced tier. Better handling of dense or ambiguous clauses "
            "with tables, exceptions, and cross-references. ~3-4× Haiku cost."
        ),
        "tier": "balanced",
        "cost_rank": 2,
    },
    {
        "id": "claude-opus-4-7",
        "label": "Claude Opus 4.7",
        "description": (
            "Top-tier reasoning. Overkill for most ingestion work but useful "
            "if you want the absolute highest extraction quality and don't "
            "mind ~20× Haiku cost per call."
        ),
        "tier": "premium",
        "cost_rank": 3,
    },
]


def is_valid_ingestion_model_id(model_id: str) -> bool:
    return any(opt["id"] == model_id for opt in INGESTION_MODEL_CATALOG)


def resolve_ingestion_model(db: Any, organization_id: str) -> tuple[str, bool]:
    """Return ``(model_id, is_override)`` for the caller's organization.

    Checks ``app_settings`` first for an admin-picked override and falls
    back to the env-configured default otherwise. Kept in this module so
    that both the ingestion pipeline and the Settings API hit the same
    resolution logic.
    """
    # Local import avoids a circular import (models imports nothing from
    # llm, but llm's test harness imports models indirectly).
    from sqlalchemy import select

    from app.models import AppSetting

    row = db.scalar(
        select(AppSetting).where(
            AppSetting.organization_id == organization_id,
            AppSetting.key == INGESTION_MODEL_SETTING_KEY,
        )
    )
    if row and row.value and is_valid_ingestion_model_id(row.value):
        return row.value, True
    return settings.anthropic_ingestion_model, False
