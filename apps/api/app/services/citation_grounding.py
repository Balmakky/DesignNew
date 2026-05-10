"""Citation grounding verifier (Track T3).

Ensures that the concrete, *quantitative* claims the synthesizer emits in an
issue's prose fields (requirement_summary / gap_analysis / recommendation)
are actually present in the cited regulation passage and/or the paired
design evidence. The applicability predicate (T2) keeps us from evaluating
requirements that don't apply; citation grounding keeps us from *asserting
numbers that aren't in the text we cite*.

Design notes
------------
This is a deliberately conservative, **lexical** verifier. We do not try
to understand what the synthesizer meant — we extract tokens that are
unambiguously falsifiable ("2-hour", "Section 1020.1", "Type I-A",
"Group H", "44 inches") and check each against a normalized
concatenation of the regulation snippet, each design evidence snippet,
and any normative text on the cited requirement. If a concrete token
fails to match, the issue is demoted:

* ``verifier_passed`` → ``False``
* ``confidence`` capped at ``0.5``
* ``status`` → ``needs_more_info`` (unless reviewer already resolved/dismissed)
* ``clause_quote`` → best supporting sentence we could still find
* ``grounding_report`` JSON records which claims matched and which didn't

We intentionally **do not** try to catch every hallucination — semantic
paraphrase detection is out of scope for the verifier. The goal is to
catch the class of error that hurts reviewers most: fabricated specific
values that look authoritative.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable


# ---------------------------------------------------------------------------
# Claim extraction
# ---------------------------------------------------------------------------
# Each pattern below captures one *category* of falsifiable claim. The
# patterns are intentionally tight: we only flag tokens where a mismatch
# clearly indicates the synthesizer invented a number or label, not
# ordinary English words that happen to contain digits.
#
# Order matters only for readability in tests — the extractor returns a
# deduplicated list preserving first-seen order.

_MEASUREMENT = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:-\s*)?"
    r"(?:hour|hr|hrs|minute|minutes|min|"
    r"foot|feet|ft|inch|inches|in\.|"
    r"psf|psi|pcf|sq\.?\s*ft|sqft|square\s+feet|"
    r"pounds?|lbs?|kg|kilograms?|"
    r"%|percent|pct|"
    r"occupants?|stories?|story|storey|storeys|"
    r"degrees?|°)\b",
    re.IGNORECASE,
)

_CODE_SECTION = re.compile(
    r"\b(?:Section|Sec\.?|§)\s*\d+(?:\.\d+){1,4}\b",
    re.IGNORECASE,
)

# Loose numeric section references ("1020.1") without the "Section" prefix.
# Require at least one dot to avoid matching plain integers like "2024".
_BARE_SECTION = re.compile(r"\b\d{3,4}(?:\.\d+){1,3}\b")

_OCCUPANCY = re.compile(r"\bGroup\s+[A-RU](?:-\d)?\b", re.IGNORECASE)

_CONSTRUCTION = re.compile(
    r"\bType\s+(?:I{1,3}|IV|V)(?:-?[AB])?\b",
    re.IGNORECASE,
)


def extract_claims(text: str) -> list[str]:
    """Return the list of falsifiable tokens found in ``text``.

    Duplicates are collapsed (preserving first appearance) and original
    casing is preserved so that the per-claim report is legible to a human
    reviewer skimming it in a finding card.
    """

    if not text:
        return []
    seen: dict[str, None] = {}
    for pattern in (_MEASUREMENT, _CODE_SECTION, _BARE_SECTION, _OCCUPANCY, _CONSTRUCTION):
        for match in pattern.finditer(text):
            token = _collapse_whitespace(match.group(0))
            if token and token not in seen:
                seen[token] = None
    return list(seen.keys())


# ---------------------------------------------------------------------------
# Normalization + matching
# ---------------------------------------------------------------------------

_PUNCT = re.compile(r"[^\w\s.%°-]+")
_DASH_AROUND_DIGITS = re.compile(r"(\d)\s*-\s*")
_SPACES = re.compile(r"\s+")


def _collapse_whitespace(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


def _normalize(text: str) -> str:
    """Canonicalize a span so ``"2-hour"``, ``"2 hour"``, and ``"2 - hour"``
    all compare equal.

    The regex chain is intentionally narrow:
      1. strip most punctuation (keep ``.``, ``%``, ``°``, and ``-``),
      2. close whitespace around hyphens that sit between a digit and a
         letter — this is the pattern that matters for ``2-hour``,
      3. lowercase + squash remaining whitespace.
    """

    lowered = text.lower()
    cleaned = _PUNCT.sub(" ", lowered)
    cleaned = _DASH_AROUND_DIGITS.sub(r"\1-", cleaned)
    cleaned = cleaned.replace(" -", "-").replace("- ", "-")
    return _collapse_whitespace(cleaned)


def _claim_variants(claim: str) -> list[str]:
    """Return likely normalized forms of a claim.

    For measurement tokens we emit both the hyphenated form (``2-hour``)
    and the spaced form (``2 hour``) because the source text may use
    either. We also emit long-form units (``feet`` for ``ft``) to tolerate
    common shorthand differences.
    """

    base = _normalize(claim)
    variants = {base, base.replace("-", " "), base.replace(" ", "-")}

    unit_aliases = {
        "ft": "feet",
        "foot": "feet",
        "inches": "in",
        "inch": "in",
        "hr": "hour",
        "hrs": "hour",
        "min": "minute",
        "sqft": "sq ft",
        "square feet": "sq ft",
    }
    for short, long in unit_aliases.items():
        if short in base:
            variants.add(base.replace(short, long))
        if long in base:
            variants.add(base.replace(long, short))
    return [v for v in variants if v]


def _best_sentence(corpus: str, claim: str) -> str | None:
    """Return the sentence in ``corpus`` that most tightly supports ``claim``,
    or ``None`` if no sentence contains any variant of the claim.
    """

    if not corpus:
        return None
    # Simple sentence split — regulation text tends to use "." and ";".
    sentences = re.split(r"(?<=[.!?;])\s+", corpus.strip())
    variants = _claim_variants(claim)
    for sentence in sentences:
        normalized = _normalize(sentence)
        if any(v and v in normalized for v in variants):
            return _collapse_whitespace(sentence)
    return None


# ---------------------------------------------------------------------------
# Public verifier
# ---------------------------------------------------------------------------


@dataclass
class ClaimCheck:
    text: str
    grounded: bool
    quote: str | None = None


@dataclass
class GroundingResult:
    grounded: bool
    claims: list[ClaimCheck] = field(default_factory=list)
    best_quote: str | None = None

    @property
    def ungrounded(self) -> list[str]:
        return [c.text for c in self.claims if not c.grounded]

    def to_report(self) -> dict[str, Any]:
        return {
            "grounded": self.grounded,
            "best_quote": self.best_quote,
            "claims": [
                {"text": c.text, "grounded": c.grounded, "quote": c.quote}
                for c in self.claims
            ],
            "ungrounded": self.ungrounded,
        }


class CitationGroundingVerifier:
    """Checks an issue's prose against the corpus of its citations.

    The verifier's output is additive to the existing workflow. It does
    *not* delete issues — a failing grounding pass simply downgrades
    confidence and flags the issue as ``needs_more_info`` so the reviewer
    knows to read more carefully before shipping it in a report.
    """

    #: Fields on the issue whose prose we inspect for falsifiable claims.
    CLAIM_FIELDS: tuple[str, ...] = (
        "requirement_summary",
        "gap_analysis",
        "recommendation",
    )

    def verify_text(
        self,
        claim_text: str,
        supporting_texts: Iterable[str],
    ) -> GroundingResult:
        """Low-level entry point — used by tests and callers that already
        have raw prose without a ReviewIssue to mutate.
        """

        claims = extract_claims(claim_text)
        corpus_pieces = [t for t in supporting_texts if t]
        corpus = " ".join(corpus_pieces)
        normalized_corpus = _normalize(corpus)

        results: list[ClaimCheck] = []
        best_quote: str | None = None
        for claim in claims:
            matched = False
            quote: str | None = None
            for variant in _claim_variants(claim):
                if variant and variant in normalized_corpus:
                    matched = True
                    quote = _best_sentence(corpus, claim)
                    if best_quote is None and quote is not None:
                        best_quote = quote
                    break
            results.append(ClaimCheck(text=claim, grounded=matched, quote=quote))

        grounded = all(c.grounded for c in results) if results else True
        return GroundingResult(grounded=grounded, claims=results, best_quote=best_quote)

    def verify_issue(
        self,
        issue: Any,
        regulation_snippet: str,
        design_snippets: Iterable[str] = (),
        extra_texts: Iterable[str] = (),
    ) -> GroundingResult:
        """Run ``verify_text`` against the concatenation of the issue's
        claim-bearing fields, then mutate ``issue`` in place to reflect
        the grounding outcome.

        Safe to call on both transient and persisted SQLAlchemy models —
        we only touch attributes that the caller declared.
        """

        claim_text = " \n".join(
            str(getattr(issue, field, "") or "") for field in self.CLAIM_FIELDS
        )
        supports: list[str] = [regulation_snippet or ""]
        supports.extend(design_snippets)
        supports.extend(extra_texts)

        result = self.verify_text(claim_text, supports)

        # Auto-strip hallucinated section references and other ungrounded
        # claims from the prose the reviewer actually reads. Without this,
        # a finding that cites a real Section X but also fabricates a
        # nearby Section Y still shows the bogus Y to the reviewer — the
        # only signal is the small "1 claim not in citation" pill, which
        # is easy to miss in a long report. The original prose stays in
        # the grounding_report for audit; the rendered prose only shows
        # what we can defend.
        if result.ungrounded:
            self._scrub_ungrounded_claims(issue, result.ungrounded)

        # Mutate the issue. ``verifier_passed`` and ``clause_quote`` are
        # existing columns on ReviewIssue; ``grounding_report`` is the new
        # column added in migration 0004.
        setattr(issue, "verifier_passed", bool(result.grounded))

        if result.best_quote:
            setattr(issue, "clause_quote", result.best_quote[:1500])

        try:
            setattr(issue, "grounding_report", result.to_report())
        except Exception:
            # Defensive — older ReviewIssue instances (e.g. fixtures built
            # before the 0004 migration) may not have the column. Silent
            # skip is fine because the verifier's other outputs still land.
            pass

        if not result.grounded:
            # Scale confidence to the grounding ratio so reviewers can
            # distinguish "1 ungrounded out of 8 claims" from "5 of 6
            # are fabricated". Old behavior was a flat 0.5 cap on any
            # ungrounded — every finding looked equally mediocre.
            total_claims = max(1, len(result.claims))
            grounded_claims = sum(1 for c in result.claims if c.grounded)
            ratio = grounded_claims / total_claims
            current_conf = float(getattr(issue, "confidence", 0.0) or 0.0)
            if ratio >= 0.85:
                # Mostly grounded — light cap, finding still credible.
                cap = 0.75
            elif ratio >= 0.6:
                cap = 0.55
            elif ratio >= 0.35:
                cap = 0.4
            else:
                # Majority of specifics were fabricated. Hard floor —
                # the reviewer should treat this as suspect.
                cap = 0.25
                # Mark for the caller to drop entirely. Using a class
                # variable on the result so the caller can decide
                # without re-running the analysis.
                result.severely_ungrounded = True  # type: ignore[attr-defined]
            setattr(issue, "confidence", min(current_conf, cap))

            # Only touch status if it's still in an auto-set state. If a
            # reviewer already resolved/dismissed/accepted the finding we
            # leave their decision alone.
            current_status = getattr(issue, "status", None)
            current_status_value = (
                current_status.value if hasattr(current_status, "value") else current_status
            )
            if current_status_value in {"open", None, ""}:
                # Import lazily so this module stays importable without
                # the SQLAlchemy models being loaded (tests, tooling).
                from app.models import IssueStatus

                setattr(issue, "status", IssueStatus.needs_more_info)

            existing = str(getattr(issue, "reasoning_summary", "") or "").rstrip()
            ungrounded_list = ", ".join(result.ungrounded) or "(unspecified)"
            note = (
                " Citation grounding failed: the cited passage does not "
                "contain the following specifics used in this finding: "
                f"{ungrounded_list}. Re-check the citation before shipping."
            )
            combined = (existing + note).strip()
            setattr(issue, "reasoning_summary", combined[:2500])

        return result

    # ------------------------------------------------------------------
    # Auto-strip helpers — surgical removal of ungrounded claim text.
    # ------------------------------------------------------------------

    def _scrub_ungrounded_claims(
        self, issue: Any, ungrounded: list[str]
    ) -> None:
        """Remove ungrounded claim strings from each prose field.

        Each ungrounded claim is a token like "1104.4" or "Section
        1030.13.2.1" — verbatim text the model emitted that the
        regulation doesn't actually contain. We surgically remove
        those substrings (and the preposition/article they hang off,
        when obvious) and leave the rest of the sentence alone.

        Conservative: if removing the claim would leave gibberish or
        empty prose we keep the original sentence intact and rely on
        the appended "citation grounding failed" reasoning note to
        alert the reviewer. The verifier still demotes the finding's
        confidence and status either way, so the reviewer always sees
        a warning regardless of whether the strip succeeded.
        """
        if not ungrounded:
            return

        # Sort longest-first so "Section 1104.4" gets stripped before
        # "1104.4" leaves a dangling "Section " behind.
        targets = sorted({c for c in ungrounded if c}, key=len, reverse=True)

        for field in self.CLAIM_FIELDS:
            original = str(getattr(issue, field, "") or "")
            if not original:
                continue
            cleaned = original
            for token in targets:
                cleaned = self._strip_claim_substring(cleaned, token)
            cleaned = self._normalize_punctuation(cleaned)
            # Sanity check — if scrubbing left less than 50% of the
            # original or produced near-empty content, revert. Most
            # ungrounded tokens are 5-15 chars (e.g. "1104.4",
            # "4-hour"); stripping ten of them shouldn't take the
            # finding below half its original length. The 50%
            # threshold is more aggressive than the previous 30% —
            # we'd rather show a tighter finding without bogus refs
            # than a long finding peppered with hallucinated specifics.
            if (
                cleaned
                and len(cleaned) >= 0.5 * len(original)
                and len(cleaned) >= 30
            ):
                setattr(issue, field, cleaned)

    @staticmethod
    def _strip_claim_substring(text: str, token: str) -> str:
        """Remove a single claim token plus the small connector words
        immediately around it (per/under/in/of Section X). Preserves
        sentence boundaries.
        """
        # Try variants in order of decreasing specificity. We only need
        # to strip one — first hit wins. Each pattern uses lookarounds
        # to avoid eating real content.
        token_re = re.escape(token)
        patterns = [
            # "per Section 1104.4" / "under Section 1104.4"
            rf"\s*\b(?:per|under|in|of|to|see|cf\.?|cite|cited\s+in)\s+{token_re}",
            # "(Section 1104.4)" parenthetical
            rf"\s*\(\s*{token_re}\s*\)",
            # "[Section 1104.4]" bracketed
            rf"\s*\[\s*{token_re}\s*\]",
            # ", Section 1104.4," embedded
            rf",\s*{token_re}\s*,",
            # "; Section 1104.4;" embedded
            rf";\s*{token_re}\s*;",
            # bare token at any position
            rf"\b{token_re}\b",
        ]
        for pattern in patterns:
            new_text, n = re.subn(
                pattern, " ", text, count=1, flags=re.IGNORECASE
            )
            if n > 0:
                return new_text
        return text

    @staticmethod
    def _normalize_punctuation(text: str) -> str:
        """Tidy up the leftover punctuation/spaces from substring removal."""
        # Collapse runs of whitespace
        out = re.sub(r"\s+", " ", text)
        # Fix doubled punctuation like ", ," / ".." / " ;,"
        out = re.sub(r"([,.;:])\s*([,.;:])", r"\1", out)
        # Fix orphan "and ," / "or ,"
        out = re.sub(r"\b(and|or)\s*,", r"\1", out, flags=re.IGNORECASE)
        # Empty parentheses / brackets / braces left behind
        out = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", "", out)
        # "per ." or "in ." trailing prepositions
        out = re.sub(
            r"\b(per|under|in|of|to|see|cf\.?)\s*(?=[.,;:])",
            "",
            out,
            flags=re.IGNORECASE,
        )
        # Multiple spaces to single
        out = re.sub(r" +", " ", out).strip()
        # Strip leading/trailing punctuation cruft
        out = out.lstrip(",;: ")
        return out
