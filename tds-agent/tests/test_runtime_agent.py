"""Unit tests for Gemini/Groq fallback, sandbox isolation, verifier, and end-to-end solver."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

KIT_ROOT = Path(__file__).resolve().parent.parent
if str(KIT_ROOT) not in sys.path:
    sys.path.insert(0, str(KIT_ROOT))

from core.llm_providers import (  # noqa: E402
    ProviderUnavailableError,
    SolverResult,
    pick_best_gemini_model,
)
from core.sandbox_runner import TaskSandbox, build_sanitized_env  # noqa: E402
from core.solver import TaskSolver  # noqa: E402
from core.verifier import format_submission_text, verify_submission  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
