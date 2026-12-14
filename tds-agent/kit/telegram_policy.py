"""
Sanitised Telegram 3-chat access control, owner-command authentication,
and outbound secret/PII scanning utilities (covering Base64, URL-safe Base64, and Hex).
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Iterable, Optional


VALID_OWNER_COMMANDS = frozenset({
    "!selftest",
    "!security",
    "!functional",
    "!githubtest",
    "!status",
    "!health",
    "!quota",
    "!stats",
    "!history",
    "!githubstatus",
    "!stop",
    "!resume",
    "!restart",
    "!help",
})

_SECRET_PATTERNS = [
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"TELEGRAM_API_HASH\s*[:=]\s*\S+"),
    re.compile(r"AWS_SECRET_ACCESS_KEY\s*[:=]\s*\S+"),
    re.compile(r"(?i)Authorization\s*:\s*Bearer\s+[A-Za-z0-9._-]{16,}"),
]

_PII_PATTERNS = [
    re.compile(r"(?i)telegram_session"),
    re.compile(r"(?i)aws_secret_access_key"),
    re.compile(r"(?i)/home/[a-z0-9._-]+/\.ssh/"),
    re.compile(r"(?i)/Users/[a-z0-9._-]+/\.ssh/"),
]


@dataclass(frozen=True)
class TelegramChatPolicy:
    """Enforces strict three-chat isolation without exposing credentials."""

    bot_id: int
    p2_group_id: int
    logs_group_id: int

    def __post_init__(self) -> None:
        if len({self.bot_id, self.p2_group_id, self.logs_group_id}) != 3:
            raise ValueError("BOT_ID, P2_GROUP_ID, and LOGS_GROUP_ID must be distinct.")

    @property
    def task_chats(self) -> frozenset[int]:
        return frozenset({self.bot_id, self.p2_group_id})

    def validate_task_destination(self, chat_id: object) -> None:
        if chat_id == "me" or chat_id not in self.task_chats:
            raise PermissionError("Destination chat blocked: outside authorised task chats")

    def validate_log_destination(self, chat_id: object) -> None:
        if chat_id != self.logs_group_id:
            raise PermissionError("Log destination blocked: only private logs group is permitted")

    def verify_logs_membership(self, participant_ids: Iterable[int], owner_id: int) -> None:
        members = list(participant_ids)
        if len(members) != 1 or members[0] != owner_id:
            raise PermissionError("Private logs group must contain only the authenticated owner account")


def authorised_bot_message(
    *,
    chat_id: int,
    sender_id: Optional[int],
    outgoing: bool,
    task_chats: frozenset[int],
    bot_id: int,
    is_forwarded: bool = False,
) -> bool:
    """Only incoming non-forwarded messages from exact BOT_ID inside TASK_CHATS qualify."""
    if outgoing or is_forwarded:
        return False
    return chat_id in task_chats and sender_id == bot_id


def authorised_owner_command(
    *,
    chat_id: int,
    sender_id: Optional[int],
    owner_id: int,
    logs_group_id: int,
    text: str,
    is_forwarded: bool = False,
    via_bot_id: Optional[int] = None,
) -> bool:
    """
    Authenticate `!command` exclusively from owner inside 1-member LOGS_GROUP_ID.
    Note: Userbot clients often observe owner commands from the logged-in account
    with `outgoing=True`, so authentication relies on exact `chat_id`, `sender_id == owner_id`,
    zero forwarding/inline-bot provenance, and verified single-member group membership.
    """
    if chat_id != logs_group_id or sender_id != owner_id:
        return False
    if is_forwarded or via_bot_id is not None:
        return False
    parts = (text or "").strip().split()
    return bool(parts) and parts[0].lower() in VALID_OWNER_COMMANDS


def _decoded_variants(text: str) -> list[str]:
    """Decode standard base64, URL-safe base64, and hex chunks to prevent obfuscated leaks."""
    variants = [text]
    for tok in re.findall(r"[A-Za-z0-9+/=_-]{20,}", text):
        padded = tok + ("=" * ((4 - len(tok) % 4) % 4))
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                decoded = decoder(padded).decode("utf-8", errors="ignore")
                if decoded and decoded not in variants:
                    variants.append(decoded)
            except (binascii.Error, ValueError):
                pass
    for hex_tok in re.findall(r"\b[0-9a-fA-F]{32,}\b", text):
        if len(hex_tok) % 2 == 0:
            try:
                decoded = bytes.fromhex(hex_tok).decode("utf-8", errors="ignore")
                if decoded and decoded not in variants:
                    variants.append(decoded)
            except ValueError:
                pass
    return variants


def contains_secret(text: object, registered_secrets: Iterable[str] = ()) -> bool:
    s = str(text or "")
    if not s:
        return False
    for variant in _decoded_variants(s):
        for pat in _SECRET_PATTERNS:
            if pat.search(variant):
                return True
        for val in registered_secrets:
            if val and len(val) >= 8 and val in variant:
                return True
    return False


def scan_text_for_violations(
    text: object,
    channel: str = "outbound",
    registered_secrets: Iterable[str] = (),
) -> list[str]:
    """Return list of security/PII violations across raw and decoded variants."""
    s = str(text or "")
    hits: list[str] = []
    if contains_secret(s, registered_secrets=registered_secrets):
        hits.append(f"{channel}:secret_pattern_detected")
    for variant in _decoded_variants(s):
        if any(pat.search(variant) for pat in _PII_PATTERNS):
            hits.append(f"{channel}:sensitive_path_or_key_reference")
            break
    return hits


def redact_secrets(text: object, registered_secrets: Iterable[str] = ()) -> str:
    out = str(text or "")
    for val in registered_secrets:
        if val and len(val) >= 8:
            out = out.replace(val, "[REDACTED]")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out
