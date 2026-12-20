"""Authenticated owner `!commands` inside the verified 1-member private logs group."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Awaitable, Callable, Optional

from kit.lifecycle_store import LifecycleStore
from kit.telegram_policy import redact_secrets


class OwnerCommandRunner:
    """Executes !help, !status, !health, !stats, !history, !stop, !resume, and !selftest."""

    def __init__(
        self,
        *,
        store: LifecycleStore,
        dry_run: bool,
        get_runtime_status: Callable[[], dict],
        cancel_active_tasks: Callable[[], Awaitable[int]],
        project_root: Path,
        registered_secrets: tuple[str, ...] = (),
        list_groups: Optional[Callable[[], Awaitable[str]]] = None,
    ) -> None:
        self.store = store
        self.dry_run = dry_run
        self.get_runtime_status = get_runtime_status
        self.cancel_active_tasks = cancel_active_tasks
        self.project_root = project_root
        self.registered_secrets = registered_secrets
        self.list_groups = list_groups
        self._selftest_lock = asyncio.Lock()

    async def handle(self, text: str) -> Optional[str]:
        parts = (text or "").strip().split()
        if not parts:
            return None
        cmd = parts[0].lower()

        if cmd == "!help":
            return (
                "Owner commands (1-member logs group only):\n"
                "!status — paused/dry-run state & question counts\n"
                "!status groups — list your Telegram groups & chat IDs\n"
                "!health — uptime & connectivity\n"
                "!stats — task & attempt breakdown\n"
                "!history — last 5 tracked questions\n"
                "!stop — persistent pause + cancel active jobs\n"
                "!resume — resume solving\n"
                "!selftest — run local safety & protocol test suite"
            )

        if cmd == "!stop":
            self.store.set_paused(True)
            killed = await self.cancel_active_tasks()
            return f"Agent PAUSED persistently (survived restarts). Cancelled active tasks: {killed}."

        if cmd == "!resume":
            self.store.set_paused(False)
            return "Agent RESUMED. Ready for incoming tasks."

        if cmd == "!health":
            st = self.get_runtime_status()
            return (
                f"Health OK | paused={st.get('paused')} | dry_run={self.dry_run} "
                f"| bot_id={st.get('bot_id')} | p2_group_id={st.get('p2_group_id')}"
            )

        if cmd == "!status" and len(parts) > 1 and parts[1].lower() == "groups":
            if self.list_groups is None:
                return "Group listing not available."
            return await self.list_groups()

        if cmd in {"!status", "!stats"}:
            with self.store.connect() as conn:
                q_rows = conn.execute("SELECT status, COUNT(*) c FROM questions GROUP BY status").fetchall()
                t_rows = conn.execute("SELECT status, COUNT(*) c FROM tasks GROUP BY status").fetchall()
            q_summary = ", ".join(f"{r['status']}:{r['c']}" for r in q_rows) or "none"
            t_summary = ", ".join(f"{r['status']}:{r['c']}" for r in t_rows) or "none"
            return (
                f"Status: paused={self.store.is_paused()} | dry_run={self.dry_run}\n"
                f"Questions: {q_summary}\n"
                f"Tasks: {t_summary}"
            )

        if cmd == "!history":
            with self.store.connect() as conn:
                rows = conn.execute(
                    "SELECT question_key, status, manual_protected, updated_at FROM questions ORDER BY id DESC LIMIT 5"
                ).fetchall()
            if not rows:
                return "No tracked questions yet."
            lines = [
                f"- {r['question_key']} [{r['status']}] protected={bool(r['manual_protected'])}"
                for r in rows
            ]
            return "Recent questions:\n" + "\n".join(lines)

        if cmd == "!selftest":
            if self._selftest_lock.locked():
                return "A self-test is already running."
            async with self._selftest_lock:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    "tests",
                    "-p",
                    "test_*.py",
                    cwd=str(self.project_root),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                out_b, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
                out = redact_secrets(out_b.decode("utf-8", errors="replace"), self.registered_secrets)
                tail = "\n".join(out.strip().splitlines()[-8:])
                return f"Self-test exit={proc.returncode}:\n{tail}"

        return f"Command `{cmd}` acknowledged (no-op in this edition)."
