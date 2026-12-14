"""
Quota-aware dual-provider routing specification (GPT primary, Gemini fallback),
90% quota fail-closed evaluator, and single shared 6-minute task deadline helper.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional


DEFAULT_QUOTA_THRESHOLD_PCT = 90.0
DEFAULT_TASK_DEADLINE_SECONDS = 360.0
GPT_EFFORTS = ("medium", "high", "high")
GEMINI_EFFORTS = ("high", "high", "high")


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    model: str
    efforts: tuple[str, ...]
    quota_threshold_pct: float = DEFAULT_QUOTA_THRESHOLD_PCT


def remaining_task_deadline(
    *,
    created_epoch: float,
    now_epoch: Optional[float] = None,
    official_deadline_seconds: Optional[float] = None,
    max_task_seconds: float = DEFAULT_TASK_DEADLINE_SECONDS,
) -> float:
    """Compute remaining seconds across queue wait, all attempts, tools, and verification."""
    cur = time.time() if now_epoch is None else now_epoch
    queue_elapsed = max(0.0, cur - created_epoch)
    cap = float(max_task_seconds)
    if official_deadline_seconds is not None:
        cap = min(cap, float(official_deadline_seconds))
    return cap - queue_elapsed


class RouterPolicy:
    """Determines eligible providers and effort sequence while failing closed on missing quota."""

    def __init__(self, quota_threshold_pct: float = DEFAULT_QUOTA_THRESHOLD_PCT) -> None:
        self.quota_threshold_pct = float(quota_threshold_pct)
        self.providers = (
            ProviderSpec(name="openai", model="gpt-6.2-sol", efforts=GPT_EFFORTS, quota_threshold_pct=self.quota_threshold_pct),
            ProviderSpec(name="google", model="gemini-4-hydrogen-high", efforts=GEMINI_EFFORTS, quota_threshold_pct=self.quota_threshold_pct),
        )

    def is_quota_eligible(self, quota_info: Optional[dict[str, Any]]) -> tuple[bool, str]:
        if not quota_info or not quota_info.get("available"):
            return False, "quota_unavailable_fail_closed"
        five_h = quota_info.get("five_hour_used_pct")
        weekly = quota_info.get("weekly_used_pct")
        if five_h is None and weekly is None:
            return False, "quota_metrics_missing_fail_closed"
        if five_h is not None and float(five_h) >= self.quota_threshold_pct:
            return False, f"five_hour_quota_exceeded:{five_h}%"
        if weekly is not None and float(weekly) >= self.quota_threshold_pct:
            return False, f"weekly_quota_exceeded:{weekly}%"
        return True, "eligible"

    def effort_for_attempt(self, provider_name: str, attempt: int) -> str:
        for spec in self.providers:
            if spec.name == provider_name:
                idx = min(max(attempt - 1, 0), len(spec.efforts) - 1)
                return spec.efforts[idx]
        raise ValueError(f"Unknown or unsupported provider: {provider_name}")
