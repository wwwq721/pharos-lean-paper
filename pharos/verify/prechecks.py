"""Reject empty or insubstantial inputs before launching the verifier.

These checks cannot accept a proof. Mathematical judgments belong to the
verifier contract in ``agents/contracts/verifier.md``.
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

MIN_STATEMENT_CHARS = 10
MIN_PROOF_CHARS = 30
MIN_PROOF_WORDS = 5

# Unspaced Chinese mathematical prose carries several words in one regex word.
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ee5f\U00030000-\U000323af]")
_CJK_PLACEHOLDERS = re.compile(
    r"(?:显然(?:成立|可知|可得)?|显而易见|结论显然|命题成立|证明(?:略去|从略|省略|待补充|略)"
    r"|证略|略|待证明|待补充|待填写|同上|得证|证毕|留给读者(?:证明)?|占位(?:符|文本)?"
    r"|(?:定理|命题|陈述|结论)(?:待补充|待填写|占位(?:符)?))+"
)

_VACUOUS_PROOF_MARKERS = (
    "todo", "fixme", "tbd", "to be done", "see above", "see below", "obvious",
    "obviously true", "trivial", "trivially true", "left as exercise",
    "left to the reader", "exercise for the reader", "by inspection",
    "by definition", "clear", "clearly", "qed",
)


def _strip_markdown_noise(text: str) -> str:
    """Remove code fences / inline code / quote & hr / header markers and collapse
    whitespace, so markdown wrappers can't make a vacuous proof look substantive."""
    no_fences = re.sub(r"```[\s\S]*?```", "", text)
    no_inline_code = re.sub(r"`[^`\n]*`", "", no_fences)
    no_quotes = re.sub(r"^\s*>\s?", "", no_inline_code, flags=re.MULTILINE)
    no_hr = re.sub(r"^\s*[-*_]{3,}\s*$", "", no_quotes, flags=re.MULTILINE)
    no_headers = re.sub(r"^\s*#+\s*", "", no_hr, flags=re.MULTILINE)
    return re.sub(r"\s+", " ", no_headers).strip()


def is_vacuous_proof(proof: str) -> Tuple[bool, str]:
    """Return whether a proof is too short or reduces to a vacuous marker, and why."""
    cleaned = _strip_markdown_noise(proof)
    han_count = len(_HAN.findall(cleaned))
    # A short Chinese argument can state a full inference in ten characters.
    minimum_chars = 10 if han_count >= MIN_PROOF_WORDS else MIN_PROOF_CHARS
    if len(cleaned) < minimum_chars:
        return True, (
            f"proof has only {len(cleaned)} substantive characters after stripping "
            f"markdown noise (minimum {minimum_chars}). A vacuous or near-empty "
            "proof cannot be passed by the verifier."
        )
    word_count = han_count + len(re.findall(r"\b\w+\b", _HAN.sub(" ", cleaned)))
    if word_count < MIN_PROOF_WORDS:
        return True, f"proof has only {word_count} substantive words (minimum {MIN_PROOF_WORDS})."
    stripped_lowered = re.sub(r"[^\w\s]", "", cleaned.lower()).strip()
    if han_count and _CJK_PLACEHOLDERS.fullmatch(re.sub(r"[\W_]+", "", cleaned)):
        return True, "proof contains only a placeholder and supplies no written argument."
    for marker in _VACUOUS_PROOF_MARKERS:
        if stripped_lowered == marker:
            return True, (
                f'proof body reduces to the vacuous marker "{marker}" after '
                "stripping punctuation and markdown noise."
            )
    return False, ""


def is_vacuous_statement(statement: str) -> Tuple[bool, str]:
    """Reject a near-empty statement or a bare placeholder before independent review."""
    cleaned = _strip_markdown_noise(statement)
    han_count = len(_HAN.findall(cleaned))
    if han_count and _CJK_PLACEHOLDERS.fullmatch(re.sub(r"[\W_]+", "", cleaned)):
        return True, "statement contains only a placeholder and supplies no claim."
    if len(cleaned) < MIN_STATEMENT_CHARS and han_count < 4:
        return True, (
            f"statement has only {len(cleaned)} substantive characters after stripping markdown noise. "
            f"Provide at least {MIN_STATEMENT_CHARS} characters or four Chinese characters."
        )
    return False, ""


def run_prechecks(statement: str, proof: str) -> Optional[Tuple[int, str]]:
    """Run the vacuousness pre-checks. Returns ``(http_status, detail)`` for the
    first rejection, or ``None`` if both pass."""
    vac, reason = is_vacuous_statement(statement)
    if vac:
        return 400, f"vacuous statement: {reason}"
    vac, reason = is_vacuous_proof(proof)
    if vac:
        return 400, f"vacuous proof: {reason}"
    return None
