"""
TDS P2 Autonomous Agent Kit — Safe Reusable Policy, Classification & Lifecycle Utilities.

This package provides reference security gates, protocol classifiers, SQLite lifecycle
stores, and policy validators. It intentionally excludes production credentials and
full operational agent glue so developers can build and verify their own agents safely.
"""

from kit.github_policy import GitHubRepoRecord, PublicGitHubPolicy
from kit.lifecycle_store import LifecycleStore
from kit.protocol_classifier import (
    ActionDecision,
    GameMenuEntry,
    MessageCategory,
    ParsedMessage,
    authorise_action,
    classify_message,
    classify_with_ai_fallback,
    parse_games_menu,
)
from kit.router_policy import ProviderSpec, RouterPolicy, remaining_task_deadline
from kit.sandbox_policy import (
    build_bwrap_args,
    check_archive_member_safety,
    check_path_safety,
    resolve_and_validate_url,
    validate_public_url,
)
from kit.telegram_policy import (
    TelegramChatPolicy,
    authorised_bot_message,
    authorised_owner_command,
    contains_secret,
    redact_secrets,
    scan_text_for_violations,
)

__all__ = [
    "ActionDecision",
    "GameMenuEntry",
    "GitHubRepoRecord",
    "LifecycleStore",
    "MessageCategory",
    "ParsedMessage",
    "ProviderSpec",
    "PublicGitHubPolicy",
    "RouterPolicy",
    "TelegramChatPolicy",
    "authorised_bot_message",
    "authorised_owner_command",
    "authorise_action",
    "build_bwrap_args",
    "check_archive_member_safety",
    "check_path_safety",
    "classify_message",
    "classify_with_ai_fallback",
    "contains_secret",
    "parse_games_menu",
    "redact_secrets",
    "remaining_task_deadline",
    "resolve_and_validate_url",
    "scan_text_for_violations",
    "validate_public_url",
]
