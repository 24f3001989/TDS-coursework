"""Unit tests for Gemini/Groq fallback, sandbox isolation, verifier, and end-to-end solver."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

KIT_ROOT = Path(__file__).resolve().parent.parent
if str(KIT_ROOT) not in sys.path:
    sys.path.insert(0, str(KIT_ROOT))

from core.config import AgentConfig  # noqa: E402
from core.llm_providers import (  # noqa: E402
    ProviderUnavailableError,
    SolverResult,
    pick_best_gemini_model,
    rank_groq_models,
)
from core.sandbox_runner import TaskSandbox, build_sanitized_env  # noqa: E402
from core.solver import P2ShareGuard, TaskSolver, requires_p2_group_submission  # noqa: E402
from core.telegram_gateway import TelegramGateway  # noqa: E402
from core.verifier import format_submission_text, verify_submission  # noqa: E402
from kit.lifecycle_store import LifecycleStore  # noqa: E402


class TestRuntimeAgent(unittest.IsolatedAsyncioTestCase):
    def test_gemini_model_discovery_skips_tts_and_picks_text_flash(self) -> None:
        models = [
            {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash-image", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
            {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3-flash-preview", "supportedGenerationMethods": ["generateContent"]},
        ]
        self.assertEqual(pick_best_gemini_model(models), "models/gemini-3-flash-preview")

    def test_sandbox_strips_secrets_and_respects_no_trailing_newline(self) -> None:
        os.environ["GEMINI_API_KEY"] = "secret_gemini_value_123456"
        os.environ["TELEGRAM_SESSION_STRING"] = "secret_session_value_abcdef"
        try:
            sb = TaskSandbox("unit1", registered_secrets=("secret_gemini_value_123456",))
            try:
                env = build_sanitized_env(sb.task_dir)
                self.assertNotIn("GEMINI_API_KEY", env)
                self.assertNotIn("TELEGRAM_SESSION_STRING", env)

                res = sb.write_file("awake.txt", "The coffee machine has gained sentience. EE8300419B82", append_newline=False)
                self.assertTrue(res["ok"])
                raw = (sb.task_dir / "awake.txt").read_bytes()
                self.assertFalse(raw.endswith(b"\n"))

                with self.assertRaises(PermissionError):
                    sb.write_file("../../escape.txt", "bad")
            finally:
                sb.cleanup()
        finally:
            os.environ.pop("GEMINI_API_KEY", None)
            os.environ.pop("TELEGRAM_SESSION_STRING", None)

    async def test_sandbox_python_and_ssrf_block(self) -> None:
        sb = TaskSandbox("unit2", registered_secrets=("supersecret_token_9999",))
        try:
            out = await sb.run_python("print('ok', 2 + 2)")
            self.assertTrue(out["ok"])
            self.assertEqual(out["stdout"].strip(), "ok 4")

            with self.assertRaises(PermissionError):
                await sb.fetch_url("http://169.254.169.254/latest/meta-data/")
        finally:
            sb.cleanup()

    def test_verifier_formats_prefix_validates_hash_and_blocks_secrets(self) -> None:
        self.assertEqual(
            format_submission_text("`a" * 1 + "`", "/answer awake-1"),
            "/answer awake-1 " + ("a" * 1),
        )
        valid_hash = "3b815f5a1234567890abcdef1234567890abcdef"
        self.assertEqual(
            format_submission_text(f"/answer awake-1 {valid_hash}", "/answer awake-1"),
            f"/answer awake-1 {valid_hash}",
        )

        prompt = "Reply with the 40-character Git blob hash."
        bad = verify_submission(question_text=prompt, raw_answer="not_a_hash", submission_prefix="/answer awake-1")
        self.assertFalse(bad.ok)
        self.assertIn("expected_40_char_hex_hash", bad.reason)

        good = verify_submission(question_text=prompt, raw_answer=valid_hash, submission_prefix="/answer awake-1")
        self.assertTrue(good.ok)
        self.assertEqual(good.formatted_message, f"/answer awake-1 {valid_hash}")

        leak = verify_submission(
            question_text="Reply with text.",
            raw_answer="sk-" + "1234567890abcdefghijklmnop",
            submission_prefix="/answer q1",
        )
        self.assertFalse(leak.ok)
        self.assertIn("security_violation", leak.reason)

    async def test_solver_falls_back_from_gemini_to_groq_on_rate_limit(self) -> None:
        solver = TaskSolver(
            gemini_key="dummy_gem_key",
            groq_key="dummy_groq_key",
            registered_secrets=("dummy_gem_key", "dummy_groq_key"),
        )
        valid_hash = "0123456789abcdef0123456789abcdef01234567"

        with (
            patch.object(
                solver.gemini,
                "run_tool_loop",
                new=AsyncMock(side_effect=ProviderUnavailableError("Gemini transient/rate-limit HTTP 429")),
            ),
            patch.object(
                solver.groq,
                "run_tool_loop",
                new=AsyncMock(
                    return_value=SolverResult(
                        answer=valid_hash,
                        reasoning="Verified via git hash-object",
                        provider="groq",
                        model="llama-3.3-70b-versatile",
                        steps=3,
                    )
                ),
            ),
        ):
            outcome = await solver.solve(
                task_id=42,
                question_text="Reply with the 40-character Git blob hash.",
                submission_prefix="/answer awake-995b75d7df",
            )

        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.provider, "groq")
        self.assertEqual(outcome.formatted_message, f"/answer awake-995b75d7df {valid_hash}")

    def test_agent_entrypoint_imports_cleanly(self) -> None:
        import agent  # noqa: F401
        from core.telegram_gateway import TelegramGateway  # noqa: F401
        from core.owner_commands import OwnerCommandRunner  # noqa: F401
        self.assertTrue(callable(agent.main))

    def test_groq_model_ranking_skips_audio_and_guard_models(self) -> None:
        models = [
            {"id": "whisper-large-v3", "active": True},
            {"id": "allam-2-7b", "active": True},
            {"id": "meta-llama/llama-guard-4-12b", "active": True},
            {"id": "llama-3.1-8b-instant", "active": True},
            {"id": "openai/gpt-oss-120b", "active": True},
        ]
        ranked = rank_groq_models(models)
        self.assertEqual(ranked[0], "openai/gpt-oss-120b")
        self.assertNotIn("whisper-large-v3", ranked)
        self.assertNotIn("allam-2-7b", ranked)
        self.assertNotIn("meta-llama/llama-guard-4-12b", ranked)

    def test_manual_game_filter_skips_human_games_but_allows_agent_relay(self) -> None:
        cfg = AgentConfig(
            telegram_api_id=1,
            telegram_api_hash="hash_12345678",
            telegram_session_string="",
            tds_bot_ref="@tdsiitmbot",
            tds_logs_group_id=-100111,
            tds_p2_group_id=-100222,
            notify_bot_token="",
            notify_chat_id="",
            gemini_api_key="gem_12345678",
            gemini_model="",
            groq_api_key="",
            groq_model="",
            dry_run=True,
            port=7860,
            data_dir=Path(tempfile.gettempdir()),
            max_task_seconds=360.0,
            discovery_interval_seconds=900.0,
            coalesce_window_seconds=1.5,
        )
        gw = TelegramGateway(cfg, LifecycleStore(Path(tempfile.gettempdir()) / "tds_test_tmp.db"), KIT_ROOT)
        self.assertTrue(gw._is_manual_only_task("Participation Guess 3", "Your insurance locks when you submit."))
        self.assertTrue(gw._is_manual_only_task("Form a Group", "Join a P2 group"))
        self.assertFalse(gw._is_manual_only_task("Agent Relay", "Share your numbered fragment with your P2 group"))
        self.assertFalse(gw._is_manual_only_task("Agent, are you awake?", "Write awake.txt"))

    async def test_solver_p2_group_send_blocked_unless_prompt_asks_for_group_share(self) -> None:
        solver = TaskSolver(gemini_key="dummy_gem_key", registered_secrets=("dummy_gem_key",))
        sent_messages: list[str] = []

        async def reader(limit: int):
            return [{"sender": "Harsh", "text": "Fragment 1: AAA", "date": "2026-12-17"}]

        async def sender(txt: str):
            sent_messages.append(txt)
            return {"ok": True}

        async def fake_loop_non_group(*, tools, execute_tool, **_kw):
            tool_names = [t.name for t in tools]
            self.assertNotIn("send_to_p2_group", tool_names)
            self.assertIn("read_p2_group", tool_names)
            return SolverResult(answer="42", reasoning="ok", provider="gemini", model="m", steps=1)

        with patch.object(solver.gemini, "run_tool_loop", new=fake_loop_non_group):
            res = await solver.solve(
                task_id=101,
                question_text="Compute 6 * 7.",
                p2_group_reader=reader,
                p2_group_sender=sender,
            )
        self.assertTrue(res.ok)
        self.assertEqual(sent_messages, [])

        async def fake_loop_group_relay(*, tools, execute_tool, **_kw):
            tool_names = [t.name for t in tools]
            self.assertIn("send_to_p2_group", tool_names)
            out = await execute_tool("send_to_p2_group", {"text": "Fragment 2: BBB"})
            self.assertTrue(out["ok"])
            # Secret leak to P2 group must be blocked
            leak_out = await execute_tool("send_to_p2_group", {"text": "key is dummy_gem_key"})
            self.assertFalse(leak_out["ok"])
            read_out = await execute_tool("read_p2_group", {"limit": 10})
            self.assertTrue(read_out["ok"])
            return SolverResult(answer="AAA-BBB-CCC", reasoning="collected", provider="gemini", model="m", steps=2)

        with patch.object(solver.gemini, "run_tool_loop", new=fake_loop_group_relay):
            res2 = await solver.solve(
                task_id=102,
                question_text="Share your numbered fragment with your P2 group, then submit 1st-2nd-3rd.",
                submission_prefix="/answer agent-relay",
                p2_group_reader=reader,
                p2_group_sender=sender,
            )
        self.assertTrue(res2.ok)
        self.assertEqual(res2.formatted_message, "/answer agent-relay AAA-BBB-CCC")
        self.assertEqual(sent_messages, ["Fragment 2: BBB"])

    async def test_solver_defers_cleanly_when_teammate_fragments_missing(self) -> None:
        solver = TaskSolver(gemini_key="dummy_gem_key", registered_secrets=("dummy_gem_key",))

        async def fake_defer(*, tools, **_kw):
            self.assertIn("defer_for_p2_group", [t.name for t in tools])
            return SolverResult(
                answer="__DEFER_P2__",
                reasoning="Waiting for Fragment 1 and 3",
                provider="gemini",
                model="m",
                steps=2,
            )

        with patch.object(solver.gemini, "run_tool_loop", new=fake_defer):
            res = await solver.solve(
                task_id=103,
                question_text="Share your fragment with your P2 group.",
                p2_group_reader=AsyncMock(return_value=[]),
            )
        self.assertFalse(res.ok)
        self.assertTrue(res.deferred)
        self.assertIn("Waiting for Fragment 1 and 3", res.reasoning)

    async def test_solver_routes_final_answer_to_p2_group_only_when_allowed(self) -> None:
        solver = TaskSolver(gemini_key="dummy_gem_key", registered_secrets=("dummy_gem_key",))

        async def fake_p2_target(*, tools, **_kw):
            return SolverResult(
                answer="FINAL-TEAM-VALUE",
                reasoning="Prompt asked to answer in P2 group",
                provider="gemini",
                model="m",
                steps=1,
                target_chat="p2_group",
            )

        with patch.object(solver.gemini, "run_tool_loop", new=fake_p2_target):
            res = await solver.solve(
                task_id=104,
                question_text="Post your team's answer in your P2 group.",
                p2_group_reader=AsyncMock(return_value=[]),
                p2_group_sender=AsyncMock(return_value={"ok": True}),
            )
            self.assertTrue(res.ok)
            self.assertEqual(res.target_chat, "p2_group")

            # Non-P2 prompt cannot route final_answer to p2_group
            res_blocked = await solver.solve(
                task_id=105,
                question_text="Compute 2 + 2.",
                p2_group_reader=AsyncMock(return_value=[]),
                p2_group_sender=AsyncMock(return_value={"ok": True}),
            )
            self.assertTrue(res_blocked.ok)
            self.assertEqual(res_blocked.target_chat, "source")

    def test_p2_share_guard_dedup_cooldown_and_mention_format(self) -> None:
        guard = P2ShareGuard(max_sends_per_task=3, cooldown_seconds=45.0)
        ok1, _ = guard.check_allowed("q1", "Fragment 2: AAA", now=100.0)
        self.assertTrue(ok1)
        guard.record_sent("q1", "Fragment 2: AAA", now=100.0)

        # Duplicate exact message blocked even after cooldown
        ok_dup, reason_dup = guard.check_allowed("q1", "  fragment 2:  AAA ", now=200.0)
        self.assertFalse(ok_dup)
        self.assertIn("duplicate", reason_dup)

        # Different format within cooldown blocked
        ok_cool, reason_cool = guard.check_allowed("q1", "my fragment 2 is AAA", now=110.0)
        self.assertFalse(ok_cool)
        self.assertIn("cooldown", reason_cool)

        # Different format after cooldown allowed
        ok2, _ = guard.check_allowed("q1", "my fragment 2 is AAA", now=160.0)
        self.assertTrue(ok2)

        # Group mention formatting (both bare answer and pre-prefixed `/answer ...`)
        self.assertEqual(
            format_submission_text("XYZ", "/answer relay-1", mention_bot="tdsiitmbot"),
            "/answer@tdsiitmbot relay-1 XYZ",
        )
        self.assertEqual(
            format_submission_text("/answer relay-1 XYZ", "/answer relay-1", mention_bot="tdsiitmbot"),
            "/answer@tdsiitmbot relay-1 XYZ",
        )

    def test_private_chat_redirect_detected_only_in_p2_group(self) -> None:
        cfg = AgentConfig(
            telegram_api_id=1,
            telegram_api_hash="hash_12345678",
            telegram_session_string="",
            tds_bot_ref="@tdsiitmbot",
            tds_logs_group_id=-100111,
            tds_p2_group_id=-100222,
            notify_bot_token="",
            notify_chat_id="",
            gemini_api_key="gem_12345678",
            gemini_model="",
            groq_api_key="",
            groq_model="",
            dry_run=True,
            port=7860,
            data_dir=Path(tempfile.gettempdir()),
            max_task_seconds=360.0,
            discovery_interval_seconds=900.0,
            coalesce_window_seconds=1.5,
        )
        gw = TelegramGateway(cfg, LifecycleStore(Path(tempfile.gettempdir()) / "tds_test_tmp2.db"), KIT_ROOT)
        prompt = "Each of the three members must open this question in a private chat with me."
        self.assertTrue(gw._is_private_chat_redirect_prompt(-100222, prompt))
        self.assertFalse(gw._is_private_chat_redirect_prompt(123456, prompt))
        self.assertTrue(gw._is_submit_in_p2_redirect("Submit in your P2 group."))
        self.assertFalse(gw._is_submit_in_p2_redirect("Write awake.txt and submit hash."))

    async def test_deterministic_p2_target_chatter_block_and_global_dedup(self) -> None:
        p2_prompt = (
            "Each of the three members... submit here.\n"
            "In your P2 group: /open@tdsiitmbot relay-a482a348a7\n"
            "/answer@tdsiitmbot relay-a482a348a7 FRAGMENTS"
        )
        self.assertTrue(requires_p2_group_submission(p2_prompt))
        self.assertFalse(requires_p2_group_submission("Submit /answer relay-1 ANSWER here."))

        guard = P2ShareGuard(max_sends_per_task=3, cooldown_seconds=0.0, global_dedup_seconds=7200.0)
        self.assertTrue(guard.check_allowed("key1", "Fragment 2: FF2E568C30F2", now=100.0)[0])
        guard.record_sent("key1", "Fragment 2: FF2E568C30F2", now=100.0)
        ok_global, reason = guard.check_allowed("key2_new_slug", "Fragment 2: FF2E568C30F2", now=200.0)
        self.assertFalse(ok_global)
        self.assertIn("global", reason)

        solver = TaskSolver(gemini_key="dummy_gem_key", registered_secrets=("dummy_gem_key",))

        async def fake_loop_chatter(*, execute_tool, **_kw):
            bad1 = await execute_tool("send_to_p2_group", {"text": "Task submitted."})
            self.assertFalse(bad1["ok"])
            bad2 = await execute_tool("send_to_p2_group", {"text": "Piyush, are you fragment 1?"})
            self.assertFalse(bad2["ok"])
            return SolverResult(
                answer="AAA-BBB-CCC",
                reasoning="ok",
                provider="gemini",
                model="m",
                steps=1,
                target_chat="source",  # even if LLM chose source, deterministic check overrides to p2_group
            )

        with patch.object(solver.gemini, "run_tool_loop", new=fake_loop_chatter):
            res = await solver.solve(
                task_id=106,
                question_text=p2_prompt,
                submission_prefix="/answer relay-a482a348a7",
                p2_group_reader=AsyncMock(return_value=[]),
                p2_group_sender=AsyncMock(return_value={"ok": True}),
            )
        self.assertTrue(res.ok)
        self.assertEqual(res.target_chat, "p2_group")

    async def test_submit_in_p2_redirect_forwards_last_dm_answer(self) -> None:
        db_path = Path(tempfile.gettempdir()) / "tds_redirect_test.db"
        if db_path.exists():
            db_path.unlink()
        store = LifecycleStore(db_path)
        store.initialize()
        store.upsert_question("slug:relay-1", 111, slug="relay-1", question_text="/answer relay-1 ANSWER")
        tid = store.enqueue_task("slug:relay-1", 111, 50, "/answer relay-1 ANSWER")
        with store.connect() as conn:
            conn.execute("UPDATE tasks SET status = 'submitted', answer = '/answer relay-1 A-B-C' WHERE id = ?", (tid,))

        cfg = AgentConfig(
            telegram_api_id=1,
            telegram_api_hash="hash_12345678",
            telegram_session_string="",
            tds_bot_ref="@tdsiitmbot",
            tds_logs_group_id=-100111,
            tds_p2_group_id=-100222,
            notify_bot_token="",
            notify_chat_id="",
            gemini_api_key="gem_12345678",
            gemini_model="",
            groq_api_key="",
            groq_model="",
            dry_run=False,
            port=7860,
            data_dir=Path(tempfile.gettempdir()),
            max_task_seconds=360.0,
            discovery_interval_seconds=900.0,
            coalesce_window_seconds=1.5,
        )
        gw = TelegramGateway(cfg, store, KIT_ROOT)
        from kit.telegram_policy import TelegramChatPolicy

        gw.bot_id = 111
        gw.bot_username = "tdsiitmbot"
        gw.policy = TelegramChatPolicy(bot_id=111, p2_group_id=-100222, logs_group_id=-100111)

        sent_calls: list[tuple[int, str]] = []

        async def fake_send(cid, txt, **_kw):
            sent_calls.append((int(cid), txt))
            return type("Sent", (), {"id": 999})()

        gw.client.send_message = fake_send
        gw._send_private_log = AsyncMock()

        fake_msg = type("Msg", (), {"id": 77, "raw_text": "Submit in your P2 group."})()
        await gw._process_bot_messages(111, [fake_msg])

        self.assertEqual(sent_calls, [(-100222, "/answer@tdsiitmbot relay-1 A-B-C")])
        if db_path.exists():
            db_path.unlink()


if __name__ == "__main__":
    unittest.main()
