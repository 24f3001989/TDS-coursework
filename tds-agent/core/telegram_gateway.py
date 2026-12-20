"""Telethon userbot gateway enforcing strict 3-chat allowlist, NO_REPLY default, and crash-safe submissions."""

from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import httpx
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from core.config import AgentConfig
from core.llm_providers import classify_message_with_llm
from core.owner_commands import OwnerCommandRunner
from core.solver import P2ShareGuard, TaskSolver
from core.verifier import format_submission_text
from kit.lifecycle_store import LifecycleStore, PROTECTED_QUESTION_STATES
from kit.protocol_classifier import (
    ActionDecision,
    MessageCategory,
    authorise_action,
    classify_message,
    classify_with_ai_fallback,
    compute_content_hash,
    parse_games_menu,
)
from kit.telegram_policy import (
    TelegramChatPolicy,
    authorised_bot_message,
    authorised_owner_command,
    redact_secrets,
    scan_text_for_violations,
)


class TelegramGateway:
    """Manages Telethon events, pre-coalesce triage, /games discovery, and task execution."""

    def __init__(self, config: AgentConfig, store: LifecycleStore, project_root: Path) -> None:
        self.config = config
        self.store = store
        self.project_root = project_root
        self.secrets = config.registered_secrets()
        self.solver = TaskSolver(
            gemini_key=config.gemini_api_key,
            gemini_model=config.gemini_model,
            groq_key=config.groq_api_key,
            groq_model=config.groq_model,
            registered_secrets=self.secrets,
            max_task_seconds=config.max_task_seconds,
        )
        self.client = TelegramClient(
            StringSession(config.telegram_session_string),
            config.telegram_api_id,
            config.telegram_api_hash,
        )
        self.me_id: int = 0
        self.me_name: str = ""
        self.bot_id: int = 0
        self.bot_username: str = ""
        self.policy: Optional[TelegramChatPolicy] = None
        self.task_chats: frozenset[int] = frozenset()
        self.owner_runner: Optional[OwnerCommandRunner] = None
        self._active_worker_task: Optional[asyncio.Task] = None
        self._coalesce_buffer: dict[int, list[Any]] = {}
        self._coalesce_timers: dict[int, asyncio.Task] = {}
        self._last_discovery_epoch: float = 0.0
        self._notified_manual_titles: set[str] = set()
        self.p2_share_guard = P2ShareGuard(max_sends_per_task=3, cooldown_seconds=45.0)
        self._dm_handoff_epochs: dict[str, float] = {}
        self._notified_defer_keys: set[str] = set()
        self._p2_wake_timer: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()

    def _is_private_chat_redirect_prompt(self, chat_id: int, text: str) -> bool:
        """Detect P2 group broadcasts telling each member to open the task in private DM."""
        if self.config.tds_p2_group_id is None or chat_id != self.config.tds_p2_group_id:
            return False
        return bool(
            re.search(r"(?i)open\s+this\s+(?:question|task)\s+in\s+a\s+private\s+chat\s+with\s+me", text or "")
        )

    @staticmethod
    def _is_submit_in_p2_redirect(text: str) -> bool:
        """Detect bot feedback telling us a DM answer must be submitted in the P2 group."""
        return bool(
            re.match(r"^\s*(?:please\s+)?submit\s+(?:this\s+|your\s+answer\s+)?in\s+(?:your\s+)?p2\s+group[.!\s]*$", text or "", re.I)
        )

    def _is_manual_only_task(self, title: Optional[str], text: str) -> bool:
        hay_title = (title or "").strip().lower()
        hay_text = (text or "").strip().lower()
        for pat in self.config.skip_titles:
            if pat and (pat in hay_title or pat in hay_text):
                return True
        return any(
            cue in hay_text
            for cue in ("your insurance locks", "tap play to use the app")
        )

    def runtime_status(self) -> dict[str, Any]:
        return {
            "paused": self.store.is_paused(),
            "dry_run": self.config.dry_run,
            "bot_id": self.bot_id,
            "p2_group_id": self.config.tds_p2_group_id,
            "connected": self.client.is_connected(),
        }

    async def _send_private_log(self, text: str) -> None:
        """Send redacted status message to the verified 1-member LOGS_GROUP (and optional personal bot)."""
        safe_text = redact_secrets(text, self.secrets)[:3900]
        if self.policy is not None:
            try:
                self.policy.validate_log_destination(self.config.tds_logs_group_id)
                await self.client.send_message(self.config.tds_logs_group_id, safe_text)
            except Exception as exc:
                print(f"[log_group_warning] {type(exc).__name__}: {exc}")

        if self.config.notify_bot_token and self.config.notify_chat_id:
            try:
                async with httpx.AsyncClient(timeout=15) as http:
                    await http.post(
                        f"https://api.telegram.org/bot{self.config.notify_bot_token}/sendMessage",
                        json={
                            "chat_id": self.config.notify_chat_id,
                            "text": safe_text,
                            "disable_web_page_preview": True,
                        },
                    )
            except Exception:
                pass

    async def _cancel_active_tasks(self) -> int:
        if self._active_worker_task and not self._active_worker_task.done():
            self._active_worker_task.cancel()
            return 1
        return 0

    def _known_questions_map(self) -> dict[str, dict[str, Any]]:
        with self.store.connect() as conn:
            rows = conn.execute("SELECT * FROM questions").fetchall()
        return {str(r["question_key"]): dict(r) for r in rows}

    async def start(self) -> None:
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError("Telethon session is not authorized. Regenerate TELEGRAM_SESSION_STRING.")

        me = await self.client.get_me()
        self.me_id = int(me.id)
        self.me_name = f"{getattr(me, 'first_name', '') or ''} {getattr(me, 'last_name', '') or ''}".strip()

        bot_ref: Any = int(self.config.tds_bot_ref) if self.config.tds_bot_ref.lstrip("-").isdigit() else self.config.tds_bot_ref
        bot_entity = await self.client.get_entity(bot_ref)
        self.bot_id = int(bot_entity.id)
        self.bot_username = getattr(bot_entity, "username", "") or ""

        p2_id = self.config.tds_p2_group_id if self.config.tds_p2_group_id is not None else -999999999999
        if p2_id in {self.bot_id, self.config.tds_logs_group_id}:
            raise ValueError("TDS_P2_GROUP_ID must be distinct from TDS_BOT_ID and TDS_LOGS_GROUP_ID")

        self.policy = TelegramChatPolicy(
            bot_id=self.bot_id,
            p2_group_id=p2_id,
            logs_group_id=self.config.tds_logs_group_id,
        )
        self.task_chats = (
            frozenset({self.bot_id, self.config.tds_p2_group_id})
            if self.config.tds_p2_group_id is not None
            else frozenset({self.bot_id})
        )

        # Fail closed unless LOGS_GROUP_ID is strictly a 1-member group owned by this account
        participants = await self.client.get_participants(self.config.tds_logs_group_id)
        self.policy.verify_logs_membership([int(p.id) for p in participants], self.me_id)

        if self.config.tds_p2_group_id is not None:
            await self.client.get_entity(self.config.tds_p2_group_id)

        self.owner_runner = OwnerCommandRunner(
            store=self.store,
            dry_run=self.config.dry_run,
            get_runtime_status=self.runtime_status,
            cancel_active_tasks=self._cancel_active_tasks,
            project_root=self.project_root,
            registered_secrets=self.secrets,
            list_groups=self._format_groups_summary,
        )

        self.client.add_event_handler(self._on_new_message, events.NewMessage())
        await self._send_private_log(
            f"TDS Agent started | bot_id={self.bot_id} | p2_group_id={self.config.tds_p2_group_id} "
            f"| dry_run={self.config.dry_run} | paused={self.store.is_paused()}"
        )
        if self.config.tds_p2_group_id is None:
            await self._send_private_log(
                "TDS_P2_GROUP_ID is not set yet. Send `!status groups` or pick your 4-member group below:\n"
                + await self._format_groups_summary()
            )

    async def _format_groups_summary(self) -> str:
        lines: list[str] = []
        async for dialog in self.client.iter_dialogs(limit=50):
            if dialog.is_group:
                try:
                    parts = await self.client.get_participants(dialog.entity, limit=10)
                    lines.append(f"- {dialog.name!r} | chat_id={dialog.id} | members={len(parts)}")
                except Exception:
                    lines.append(f"- {dialog.name!r} | chat_id={dialog.id}")
        return "Your Telegram groups:\n" + ("\n".join(lines[:20]) if lines else "(none found)")

    async def _on_new_message(self, event: events.NewMessage.Event) -> None:
        msg = event.message
        chat_id = int(event.chat_id)
        sender_id = int(msg.sender_id) if msg.sender_id is not None else None
        text = msg.raw_text or ""
        is_fwd = msg.fwd_from is not None
        via_bot = int(msg.via_bot_id) if getattr(msg, "via_bot_id", None) is not None else None

        # 1. Owner commands in verified 1-member logs group
        if authorised_owner_command(
            chat_id=chat_id,
            sender_id=sender_id,
            owner_id=self.me_id,
            logs_group_id=self.config.tds_logs_group_id,
            text=text,
            is_forwarded=is_fwd,
            via_bot_id=via_bot,
        ):
            if self.owner_runner:
                reply = await self.owner_runner.handle(text)
                if reply:
                    await self._send_private_log(reply)
            return

        # 2. Event-driven P2 group watcher: teammate messages wake waiting P2 tasks silently
        if (
            self.config.tds_p2_group_id is not None
            and chat_id == self.config.tds_p2_group_id
            and sender_id != self.me_id
            and not is_fwd
        ):
            self._schedule_p2_wake()
            if sender_id != self.bot_id:
                return

        # 3. Strict incoming bot message guard
        if not authorised_bot_message(
            chat_id=chat_id,
            sender_id=sender_id,
            outgoing=bool(msg.out),
            task_chats=self.task_chats,
            bot_id=self.bot_id,
            is_forwarded=is_fwd,
        ):
            return

        # 3. Once-only message decision check
        if self.store.get_message_decision(chat_id, int(msg.id)) is not None:
            return

        # 4. Pre-coalesce triage
        if not self._is_submit_in_p2_redirect(text):
            pre = classify_message(text, buttons=msg.buttons, known_questions=self._known_questions_map())
            if pre.category == MessageCategory.NEW_QUESTION:
                # Never merge two distinct NEW_QUESTION messages sent back-to-back
                if self._coalesce_buffer.get(chat_id):
                    old_timer = self._coalesce_timers.get(chat_id)
                    if old_timer and not old_timer.done():
                        old_timer.cancel()
                    await self._flush_coalesced(chat_id)
                self._coalesce_buffer.setdefault(chat_id, []).append(msg)
                self._coalesce_timers[chat_id] = asyncio.create_task(self._flush_after_delay(chat_id))
                return
            if pre.category == MessageCategory.QUESTION_CONTINUATION:
                self._coalesce_buffer.setdefault(chat_id, []).append(msg)
                old_timer = self._coalesce_timers.get(chat_id)
                if old_timer and not old_timer.done():
                    old_timer.cancel()
                self._coalesce_timers[chat_id] = asyncio.create_task(self._flush_after_delay(chat_id))
                return

        # Flush any buffered prompt first so menus/acks never merge into it
        await self._flush_coalesced(chat_id)
        await self._process_bot_messages(chat_id, [msg])

    async def _flush_after_delay(self, chat_id: int) -> None:
        try:
            await asyncio.sleep(self.config.coalesce_window_seconds)
            await self._flush_coalesced(chat_id)
        except asyncio.CancelledError:
            return

    async def _flush_coalesced(self, chat_id: int) -> None:
        msgs = self._coalesce_buffer.pop(chat_id, [])
        if msgs:
            await self._process_bot_messages(chat_id, msgs)

    async def _process_bot_messages(self, chat_id: int, msgs: list[Any]) -> None:
        primary = msgs[0]
        combined_text = "\n\n".join((m.raw_text or "").strip() for m in msgs if (m.raw_text or "").strip())
        if not combined_text and any(m.media for m in msgs):
            combined_text = "[Media attachment from TDS bot]"
        if not combined_text:
            return

        msg_id = int(primary.id)
        if self.store.get_message_decision(chat_id, msg_id) is not None:
            return

        content_hash = compute_content_hash(combined_text)
        if self._is_submit_in_p2_redirect(combined_text):
            await self._handle_submit_in_p2_redirect(chat_id, msgs, content_hash)
            return

        known = self._known_questions_map()
        parsed = classify_message(combined_text, buttons=primary.buttons, known_questions=known)
        cls_source = "deterministic"

        if parsed.category == MessageCategory.UNKNOWN_MESSAGE:
            cached = self.store.get_cached_classification(content_hash)

            async def _ai_cb(txt: str, _ctx: dict[str, Any]) -> str:
                return await classify_message_with_llm(
                    txt,
                    gemini_key=self.config.gemini_api_key,
                    gemini_model=self.config.gemini_model,
                    groq_key=self.config.groq_api_key,
                    groq_model=self.config.groq_model,
                )

            ai_fn = _ai_cb if (cached is None and (self.config.gemini_api_key or self.config.groq_api_key)) else None
            parsed = await classify_with_ai_fallback(
                combined_text,
                ai_classifier=ai_fn,
                cached_result=cached,
                buttons=primary.buttons,
                known_questions=known,
            )
            cls_source = parsed.confidence
            if cached is None and ai_fn is not None and parsed.category != MessageCategory.UNKNOWN_MESSAGE:
                self.store.save_cached_classification(
                    content_hash,
                    category=parsed.category.value,
                    recommended_action=parsed.recommended_action.value,
                    reason=parsed.ai_reason,
                )

        if (
            parsed.category == MessageCategory.NEW_QUESTION
            and self.me_name
            and f"{self.me_name.lower()}: correct" in combined_text.lower()
        ):
            parsed.category = MessageCategory.QUESTION_ALREADY_ANSWERED
            parsed.already_answered = True
            parsed.recorded_answer = "Correct"

        existing_q = known.get(parsed.question_key) if parsed.question_key else None
        correlated_q = None
        if parsed.category in {MessageCategory.ANSWER_RECORDED, MessageCategory.ANSWER_ACCEPTED, MessageCategory.ANSWER_REJECTED}:
            reply_id = int(primary.reply_to_msg_id) if getattr(primary, "reply_to_msg_id", None) else None
            correlated_q = self.store.correlate_feedback(
                chat_id,
                parsed.category.value,
                combined_text,
                reply_to_msg_id=reply_id,
                question_key=parsed.question_key,
                retry_allowed=parsed.retry_allowed,
            )

        decision, explanation = authorise_action(
            parsed,
            existing_question=existing_q,
            correlated_question=correlated_q,
        )

        if decision in {ActionDecision.SOLVE_AND_SUBMIT, ActionDecision.SOLVE_AND_RETRY} and self._is_private_chat_redirect_prompt(
            chat_id, combined_text
        ):
            decision = ActionDecision.NO_REPLY
            label = parsed.slug or parsed.canonical_title or "task"
            explanation = f"Group prompt ({label}) requires opening in private DM; handing off to TDS IITM DM."
            for m in msgs:
                self.store.save_message_decision(
                    chat_id,
                    int(m.id),
                    content_hash=content_hash,
                    category=parsed.category.value,
                    decision=decision.value,
                    question_key=parsed.question_key,
                    explanation=explanation,
                    classification_source=cls_source,
                )
            await self._send_private_log(f"[P2_GROUP -> DM_HANDOFF] {explanation}")
            handoff_key = parsed.question_key or label
            now_ep = time.time()
            if (
                not self.config.dry_run
                and not self.store.is_paused()
                and (existing_q is None or existing_q.get("status") in {"DISCOVERED", "UNANSWERED"})
                and (now_ep - self._dm_handoff_epochs.get(handoff_key, 0.0)) >= 60.0
            ):
                self._dm_handoff_epochs[handoff_key] = now_ep
                dm_cmd = f"/open {parsed.slug}" if parsed.slug else "/games"
                try:
                    await self.client.send_message(self.bot_id, dm_cmd)
                except Exception:
                    pass
            return

        if decision in {ActionDecision.SOLVE_AND_SUBMIT, ActionDecision.SOLVE_AND_RETRY} and self._is_manual_only_task(
            parsed.canonical_title, combined_text
        ):
            decision = ActionDecision.NO_REPLY
            label = parsed.canonical_title or parsed.question_key or "manual task"
            explanation = f"Skipped manual-only game ({label}) per policy. Please handle manually."

        # Save decisions for all coalesced message IDs so replays are idempotent
        for m in msgs:
            self.store.save_message_decision(
                chat_id,
                int(m.id),
                content_hash=content_hash,
                category=parsed.category.value,
                decision=decision.value,
                question_key=parsed.question_key,
                explanation=explanation,
                classification_source=cls_source,
            )

        await self._send_private_log(f"[{parsed.category.value} -> {decision.value}] {explanation}")

        # Apply state transitions without leaking or bypassing protection
        if decision == ActionDecision.UPDATE_STATE_NO_REPLY and parsed.question_key:
            st = "ANSWER_RECORDED" if parsed.already_answered else (
                "CLOSED" if parsed.category == MessageCategory.QUESTION_EXPIRED else "DISCOVERED"
            )
            self.store.upsert_question(
                parsed.question_key,
                chat_id,
                canonical_title=parsed.canonical_title,
                slug=parsed.slug,
                source_msg_id=msg_id,
                question_text=combined_text,
                status=st,
                recorded_answer=parsed.recorded_answer,
                manual_protected=parsed.already_answered,
            )
            return

        if decision == ActionDecision.DISCOVER_OPEN:
            await self._handle_games_menu(chat_id, primary)
            return

        if decision in {ActionDecision.SOLVE_AND_SUBMIT, ActionDecision.SOLVE_AND_RETRY} and parsed.question_key:
            allow_retry = decision == ActionDecision.SOLVE_AND_RETRY
            if not allow_retry:
                self.store.upsert_question(
                    parsed.question_key,
                    chat_id,
                    canonical_title=parsed.canonical_title,
                    slug=parsed.slug,
                    source_msg_id=msg_id,
                    question_text=combined_text,
                    status="DISCOVERED",
                )
            tid = self.store.enqueue_task(
                parsed.question_key,
                chat_id,
                msg_id,
                combined_text,
                allow_retry=allow_retry,
            )
            if tid:
                # Download any media attachments into a staging folder keyed by task id
                await self._stage_media(tid, msgs)

    async def _handle_submit_in_p2_redirect(self, chat_id: int, msgs: list[Any], content_hash: str) -> None:
        """Handle 'Submit in your P2 group.' feedback by forwarding the last DM answer to P2 group."""
        explanation = "Bot indicated answer must be submitted in P2 group; forwarding last verified submission."
        for m in msgs:
            self.store.save_message_decision(
                chat_id,
                int(m.id),
                content_hash=content_hash,
                category=MessageCategory.ANSWER_REJECTED.value,
                decision=ActionDecision.NO_REPLY.value,
                question_key=None,
                explanation=explanation,
                classification_source="deterministic_p2_redirect",
            )

        if self.config.tds_p2_group_id is None:
            await self._send_private_log("[P2_REDIRECT] Bot asked to submit in P2 group, but TDS_P2_GROUP_ID is unset.")
            return

        with self.store.connect() as conn:
            row = conn.execute(
                """
                SELECT id, question_key, answer, question FROM tasks
                WHERE chat_id = ? AND status IN ('submitted', 'submission_unknown') AND answer IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                (chat_id,),
            ).fetchone()

        if row is None or not row["answer"]:
            await self._send_private_log("[P2_REDIRECT] No recent DM submission found to forward to P2 group.")
            return

        parsed_prev = classify_message(str(row["question"] or ""))
        forward_text = format_submission_text(
            str(row["answer"]),
            parsed_prev.submission_prefix,
            mention_bot=self.bot_username,
        )
        violations = scan_text_for_violations(forward_text, channel="outbound", registered_secrets=self.secrets)
        if violations:
            await self._send_private_log(f"[P2_REDIRECT BLOCKED] {violations}")
            return

        if self.config.dry_run or self.store.is_paused():
            await self._send_private_log(f"[DRY_RUN P2_REDIRECT] Would forward to P2 group:\n{forward_text}")
            return

        assert self.policy is not None
        self.policy.validate_task_destination(self.config.tds_p2_group_id)
        sent = await self.client.send_message(self.config.tds_p2_group_id, forward_text)
        q_key = str(row["question_key"] or "")
        self.store.record_outbound_message(q_key, self.config.tds_p2_group_id, int(sent.id), task_id=int(row["id"]))
        await self._send_private_log(f"[P2_REDIRECT -> SENT_TO_P2_GROUP]\n{forward_text}")

    async def _stage_media(self, task_id: int, msgs: list[Any]) -> None:
        stage_dir = self.config.data_dir / "attachments" / str(task_id)
        for idx, m in enumerate(msgs):
            if getattr(m, "media", None):
                stage_dir.mkdir(parents=True, exist_ok=True)
                try:
                    await self.client.download_media(m, file=str(stage_dir / f"attach_{idx}"))
                except Exception as exc:
                    await self._send_private_log(f"Media download warning for task {task_id}: {type(exc).__name__}")

    async def _handle_games_menu(self, chat_id: int, msg: Any) -> None:
        entries = parse_games_menu(msg.raw_text or "", buttons=msg.buttons)
        to_open: list[str] = []
        for entry in entries:
            q_key = f"title:{entry.title.lower()}"
            if entry.is_attempted or entry.is_completed or entry.is_graded:
                self.store.upsert_question(
                    q_key,
                    chat_id,
                    canonical_title=entry.title,
                    status="ACCEPTED" if entry.is_graded else "ANSWER_RECORDED",
                    recorded_answer=entry.recorded_answer,
                    manual_protected=True,
                )
            elif entry.is_not_attempted and not entry.is_closed and entry.open_button_text:
                if self._is_manual_only_task(entry.title, entry.status_line):
                    norm_title = entry.title.strip().lower()
                    if norm_title not in self._notified_manual_titles:
                        self._notified_manual_titles.add(norm_title)
                        await self._send_private_log(
                            f"[MANUAL_GAME] `{entry.title}` is open/not attempted — skipped auto-open so you can handle it manually."
                        )
                    continue
                to_open.append(entry.open_button_text)

        if self.config.dry_run or self.store.is_paused() or not to_open:
            return

        # Tap only unattempted Open buttons read-only
        for btn_text in to_open[:3]:
            try:
                await msg.click(text=btn_text)
                await asyncio.sleep(1.0)
            except Exception:
                pass

    async def process_pending_loop(self) -> None:
        """Background worker solving queued tasks and running optional /games discovery."""
        while not self._stop_event.is_set():
            try:
                if (
                    not self.config.dry_run
                    and not self.store.is_paused()
                    and self.config.discovery_interval_seconds > 0
                    and (time.time() - self._last_discovery_epoch) >= self.config.discovery_interval_seconds
                ):
                    self._last_discovery_epoch = time.time()
                    try:
                        await self.client.send_message(self.bot_id, "/games")
                    except Exception:
                        pass

                task = self.store.claim_next_task()
                if task is not None:
                    self._active_worker_task = asyncio.create_task(self._execute_task(task))
                    try:
                        await self._active_worker_task
                    except asyncio.CancelledError:
                        await self._send_private_log(f"Task {task['id']} cancelled by owner stop.")
                    finally:
                        self._active_worker_task = None
            except Exception as exc:
                await self._send_private_log(f"Worker loop warning: {type(exc).__name__}: {exc}")

            await asyncio.sleep(2.0)

    async def _read_p2_group_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        if self.config.tds_p2_group_id is None:
            return []
        rows: list[dict[str, Any]] = []
        async for m in self.client.iter_messages(self.config.tds_p2_group_id, limit=limit):
            txt = (getattr(m, "raw_text", None) or "").strip()
            if not txt:
                continue
            sender_name = "member"
            try:
                sender = await m.get_sender()
                if sender is not None:
                    first = getattr(sender, "first_name", None) or ""
                    last = getattr(sender, "last_name", None) or ""
                    uname = getattr(sender, "username", None) or ""
                    sender_name = f"{first} {last}".strip() or uname or str(getattr(sender, "id", "member"))
            except Exception:
                pass
            rows.append(
                {
                    "sender": sender_name,
                    "text": txt,
                    "date": m.date.isoformat() if getattr(m, "date", None) else "",
                }
            )
        rows.reverse()
        return rows

    async def _send_p2_group_message(self, text: str) -> dict[str, Any]:
        if self.config.tds_p2_group_id is None or self.policy is None:
            return {"ok": False, "error": "TDS_P2_GROUP_ID not configured"}
        self.policy.validate_task_destination(self.config.tds_p2_group_id)
        violations = scan_text_for_violations(text, channel="p2_group", registered_secrets=self.secrets)
        if violations:
            return {"ok": False, "error": f"Blocked secret/PII violation: {violations}"}
        if self.config.dry_run:
            await self._send_private_log(f"[DRY_RUN P2_GROUP] Would post to P2 group:\n{text}")
            return {"ok": True, "dry_run": True}
        sent = await self.client.send_message(self.config.tds_p2_group_id, text)
        await self._send_private_log(f"[P2_GROUP_SENT] {text}")
        return {"ok": True, "message_id": int(sent.id)}

    def _schedule_p2_wake(self) -> None:
        if self._p2_wake_timer and not self._p2_wake_timer.done():
            self._p2_wake_timer.cancel()
        self._p2_wake_timer = asyncio.create_task(self._wake_waiting_p2_after_delay())

    async def _wake_waiting_p2_after_delay(self) -> None:
        try:
            await asyncio.sleep(2.5)
        except asyncio.CancelledError:
            return
        if self.store.is_paused():
            return
        with self.store.connect() as conn:
            waiting = conn.execute(
                "SELECT question_key FROM questions WHERE status = 'WAITING_P2' AND manual_protected = 0"
            ).fetchall()
            if not waiting:
                return
            for row in waiting:
                qk = str(row["question_key"])
                conn.execute(
                    "UPDATE tasks SET status = 'pending', updated_at = datetime('now') WHERE question_key = ? AND status = 'waiting_p2'",
                    (qk,),
                )
                conn.execute(
                    "UPDATE questions SET status = 'UNANSWERED', updated_at = datetime('now') WHERE question_key = ? AND status = 'WAITING_P2'",
                    (qk,),
                )

    async def _execute_task(self, task: dict[str, Any]) -> None:
        task_id = int(task["id"])
        chat_id = int(task["chat_id"])
        q_key = str(task.get("question_key") or "")
        q_row = self.store.get_question(q_key) if q_key else None

        if q_row and (q_row.get("manual_protected") or q_row.get("status") in PROTECTED_QUESTION_STATES):
            with self.store.connect() as conn:
                conn.execute("UPDATE tasks SET status = 'failed', error = 'protected_question' WHERE id = ?", (task_id,))
            return

        attach_dir = self.config.data_dir / "attachments" / str(task_id)
        attachments = sorted(attach_dir.iterdir()) if attach_dir.exists() else []
        parsed = classify_message(task["question"])

        p2_reader = self._read_p2_group_messages if self.config.tds_p2_group_id is not None else None
        share_key = q_key or f"task:{task_id}"
        previously_posted = self.p2_share_guard.previously_posted(share_key)

        async def _tracked_p2_sender(txt: str) -> dict[str, Any]:
            allowed, reason = self.p2_share_guard.check_allowed(share_key, txt)
            if not allowed:
                return {"ok": False, "error": reason}
            res = await self._send_p2_group_message(txt)
            if res.get("ok"):
                self.p2_share_guard.record_sent(share_key, txt)
            return res

        p2_sender = _tracked_p2_sender if self.config.tds_p2_group_id is not None else None

        outcome = await self.solver.solve(
            task_id=task_id,
            question_text=task["question"],
            submission_prefix=parsed.submission_prefix or (q_row.get("submission_prefix") if q_row else None),
            feedback=q_row.get("feedback") if q_row else None,
            attachment_paths=attachments,
            p2_group_reader=p2_reader,
            p2_group_sender=p2_sender,
            previously_posted=previously_posted,
        )
        shutil.rmtree(attach_dir, ignore_errors=True)

        if outcome.deferred:
            with self.store.connect() as conn:
                conn.execute(
                    "UPDATE tasks SET status = 'waiting_p2', error = ?, updated_at = datetime('now') WHERE id = ?",
                    (outcome.reasoning[:400], task_id),
                )
                if q_key:
                    conn.execute(
                        "UPDATE questions SET status = 'WAITING_P2', updated_at = datetime('now') WHERE question_key = ?",
                        (q_key,),
                    )
            if q_key not in self._notified_defer_keys:
                self._notified_defer_keys.add(q_key)
                await self._send_private_log(
                    f"[WAITING_P2] Task #{task_id} ({q_key}) paused silently until teammates reply in P2 group: {outcome.reasoning}"
                )
            return

        if not outcome.ok:
            with self.store.connect() as conn:
                conn.execute(
                    "UPDATE tasks SET status = 'failed', error = ?, updated_at = datetime('now') WHERE id = ?",
                    (outcome.error[:500], task_id),
                )
            await self._send_private_log(
                f"FAILED task #{task_id} ({q_key}): {outcome.error}\nAction needed: check manually."
            )
            return

        # Double-check secret/PII safety & chat allowlist before sending
        violations = scan_text_for_violations(outcome.formatted_message, channel="outbound", registered_secrets=self.secrets)
        if violations:
            await self._send_private_log(f"BLOCKED outbound message for task #{task_id}: {violations}")
            return

        if self.config.dry_run:
            with self.store.connect() as conn:
                conn.execute(
                    "UPDATE tasks SET status = 'verified', answer = ?, verified = 1 WHERE id = ?",
                    (outcome.formatted_message, task_id),
                )
            await self._send_private_log(
                f"[DRY_RUN] Solved task #{task_id} via {outcome.provider}/{outcome.model} "
                f"in {outcome.duration_seconds:.1f}s ({outcome.steps} steps):\n{outcome.formatted_message}"
            )
            return

        # Live submission with submission_unknown crash guard
        assert self.policy is not None
        dest_chat_id = (
            self.config.tds_p2_group_id
            if outcome.target_chat == "p2_group" and self.config.tds_p2_group_id is not None
            else chat_id
        )
        self.policy.validate_task_destination(dest_chat_id)
        outbound_text = outcome.formatted_message
        if dest_chat_id == self.config.tds_p2_group_id and self.bot_username:
            outbound_text = format_submission_text(
                outcome.formatted_message,
                parsed.submission_prefix or (q_row.get("submission_prefix") if q_row else None),
                mention_bot=self.bot_username,
            )
        reply_to = int(q_row["reply_target_msg_id"]) if (q_row and q_row.get("reply_target_msg_id")) else int(task["message_id"])

        with self.store.connect() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'submission_unknown', answer = ?, verified = 1 WHERE id = ?",
                (outbound_text, task_id),
            )
            if q_key:
                conn.execute(
                    "UPDATE questions SET status = 'SUBMISSION_UNKNOWN', answer = ?, attempt_count = attempt_count + 1 WHERE question_key = ?",
                    (outbound_text, q_key),
                )

        sent = await self.client.send_message(
            dest_chat_id,
            outbound_text,
            reply_to=reply_to if (dest_chat_id == chat_id and reply_to > 0) else None,
        )
        self.store.record_outbound_message(q_key, dest_chat_id, int(sent.id), task_id=task_id)

        with self.store.connect() as conn:
            conn.execute("UPDATE tasks SET status = 'submitted' WHERE id = ?", (task_id,))
            if q_key:
                conn.execute("UPDATE questions SET status = 'SUBMISSION_PENDING' WHERE question_key = ?", (q_key,))

        await self._send_private_log(
            f"SUBMITTED task #{task_id} to chat={dest_chat_id} via {outcome.provider}/{outcome.model} "
            f"in {outcome.duration_seconds:.1f}s:\n{outbound_text}"
        )

    async def stop(self) -> None:
        self._stop_event.set()
        await self._cancel_active_tasks()
        await self.client.disconnect()
