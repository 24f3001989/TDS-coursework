"""Runtime configuration and secret registry loaded strictly from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


def _parse_bool(val: str | None, default: bool = False) -> bool:
    if val is None or not val.strip():
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def _parse_optional_int(val: str | None) -> Optional[int]:
    s = (val or "").strip()
    if not s:
        return None
    return int(s)


def _parse_csv_lower(val: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    if val is None:
        return default
    items = tuple(part.strip().lower() for part in val.split(",") if part.strip())
    return items


@dataclass(frozen=True)
class AgentConfig:
    """Validated runtime settings for the Telethon listener and LLM solver."""

    telegram_api_id: int
    telegram_api_hash: str
    telegram_session_string: str
    tds_bot_ref: str
    tds_logs_group_id: int
    tds_p2_group_id: Optional[int]
    notify_bot_token: str
    notify_chat_id: str
    gemini_api_key: str
    gemini_model: str
    groq_api_key: str
    groq_model: str
    dry_run: bool
    port: int
    data_dir: Path
    max_task_seconds: float
    discovery_interval_seconds: float
    coalesce_window_seconds: float
    skip_titles: tuple[str, ...] = ("participation guess", "form a group", "attendance")

    @classmethod
    def from_env(cls, env_file: Optional[Path] = None) -> "AgentConfig":
        """Load configuration from environment variables (and optional .env file)."""
        if env_file and env_file.exists():
            load_dotenv(env_file, override=False)
        else:
            load_dotenv(override=False)

        api_id_raw = os.environ.get("TELEGRAM_API_ID", "").strip()
        logs_raw = os.environ.get("TDS_LOGS_GROUP_ID", "").strip()

        return cls(
            telegram_api_id=int(api_id_raw) if api_id_raw else 0,
            telegram_api_hash=os.environ.get("TELEGRAM_API_HASH", "").strip(),
            telegram_session_string=os.environ.get("TELEGRAM_SESSION_STRING", "").strip(),
            tds_bot_ref=(os.environ.get("TDS_BOT_ID", "@tdsiitmbot") or "@tdsiitmbot").strip(),
            tds_logs_group_id=int(logs_raw) if logs_raw else 0,
            tds_p2_group_id=_parse_optional_int(os.environ.get("TDS_P2_GROUP_ID")),
            notify_bot_token=os.environ.get("NOTIFY_BOT_TOKEN", "").strip(),
            notify_chat_id=os.environ.get("NOTIFY_CHAT_ID", "").strip(),
            gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
            gemini_model=os.environ.get("GEMINI_MODEL", "").strip(),
            groq_api_key=os.environ.get("GROQ_API_KEY", "").strip(),
            groq_model=(os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile") or "llama-3.3-70b-versatile").strip(),
            dry_run=_parse_bool(os.environ.get("DRY_RUN"), default=True),
            port=int(os.environ.get("PORT", "7860") or "7860"),
            data_dir=Path(os.environ.get("DATA_DIR", "./data") or "./data"),
            max_task_seconds=float(os.environ.get("MAX_TASK_SECONDS", "360") or "360"),
            discovery_interval_seconds=float(os.environ.get("DISCOVERY_INTERVAL_SECONDS", "900") or "900"),
            coalesce_window_seconds=float(os.environ.get("COALESCE_WINDOW_SECONDS", "1.5") or "1.5"),
            skip_titles=_parse_csv_lower(
                os.environ.get("SKIP_TITLES"),
                ("participation guess", "form a group", "attendance"),
            ),
        )

    def registered_secrets(self) -> tuple[str, ...]:
        """Return all sensitive non-empty secret values for outbound leak detection/redaction."""
        candidates = (
            self.telegram_api_hash,
            self.telegram_session_string,
            self.notify_bot_token,
            self.gemini_api_key,
            self.groq_api_key,
        )
        return tuple(val for val in candidates if val and len(val) >= 8)

    def validate_for_live_telegram(self) -> None:
        """Fail closed if required Telegram userbot credentials are missing."""
        missing = []
        if not self.telegram_api_id:
            missing.append("TELEGRAM_API_ID")
        if not self.telegram_api_hash:
            missing.append("TELEGRAM_API_HASH")
        if not self.telegram_session_string:
            missing.append("TELEGRAM_SESSION_STRING")
        if not self.tds_bot_ref:
            missing.append("TDS_BOT_ID")
        if not self.tds_logs_group_id:
            missing.append("TDS_LOGS_GROUP_ID")
        if not self.gemini_api_key and not self.groq_api_key:
            missing.append("GEMINI_API_KEY or GROQ_API_KEY")
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
