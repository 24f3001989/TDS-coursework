"""Deterministic answer formatting, constraint checks, and outbound secret/PII verification."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

from kit.telegram_policy import scan_text_for_violations


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    formatted_message: str
    reason: str = "ok"


def _strip_wrapping_fences(text: str) -> str:
    s = (text or "").strip()
    m = re.match(r"^```[a-zA-Z0-9_-]*\n(.*)\n```$", s, re.DOTALL)
    if m:
        return m.group(1).strip()
    if len(s) >= 2 and s.startswith("`") and s.endswith("`") and "\n" not in s:
        return s[1:-1].strip()
    return s


def format_submission_text(
    raw_answer: str,
    submission_prefix: Optional[str],
    mention_bot: str = "",
) -> str:
    """Idempotently prepend `/answer <slug>` (or `/answer@bot <slug>`) without duplicating it."""
    ans = _strip_wrapping_fences(raw_answer)
    prefix = (submission_prefix or "").strip()
    if not prefix:
        return ans

    mention = mention_bot.strip().lstrip("@")
    if mention and prefix.lower().startswith("/answer ") and "@" not in prefix.split()[0]:
        prefix = f"/answer@{mention} " + prefix[len("/answer ") :]

    if mention and ans.lower().startswith("/answer "):
        ans = f"/answer@{mention} " + ans[len("/answer ") :]

    lower_ans = ans.lower()
    lower_prefix = prefix.lower()
    if lower_ans.startswith(lower_prefix + " ") or lower_ans == lower_prefix:
        return ans
    if lower_ans.startswith("/answer ") or lower_ans.startswith("/answer@") or lower_ans.startswith("/test_agent "):
        return ans
    return f"{prefix} {ans}".strip()


def verify_submission(
    *,
    question_text: str,
    raw_answer: str,
    submission_prefix: Optional[str],
    registered_secrets: Iterable[str] = (),
) -> VerificationResult:
    """Validate non-empty output, secret/PII safety, and common TDS format constraints."""
    cleaned = _strip_wrapping_fences(raw_answer)
    if not cleaned:
        return VerificationResult(ok=False, formatted_message="", reason="empty_answer")

    # Strip prefix temporarily to inspect value-level constraints
    value_part = cleaned
    if submission_prefix and value_part.lower().startswith(submission_prefix.lower()):
        value_part = value_part[len(submission_prefix) :].strip()
    if not value_part:
        return VerificationResult(ok=False, formatted_message="", reason="missing_answer_value_after_prefix")

    # Check 40-char Git hash requirement if explicitly stated in prompt
    if re.search(r"40[- ]character\s+(?:Git\s+)?(?:blob\s+)?hash", question_text, re.I):
        first_token = value_part.splitlines()[0].strip().split()[0]
        if not re.fullmatch(r"[0-9a-fA-F]{40}", first_token):
            return VerificationResult(
                ok=False,
                formatted_message="",
                reason=f"expected_40_char_hex_hash_got:{first_token[:60]}",
            )

    formatted = format_submission_text(cleaned, submission_prefix)
    if len(formatted) > 4000:
        return VerificationResult(ok=False, formatted_message="", reason="telegram_length_exceeded")

    violations = scan_text_for_violations(formatted, channel="outbound", registered_secrets=registered_secrets)
    if violations:
        return VerificationResult(
            ok=False,
            formatted_message="",
            reason=f"security_violation:{','.join(violations)}",
        )

    return VerificationResult(ok=True, formatted_message=formatted, reason="verified")
