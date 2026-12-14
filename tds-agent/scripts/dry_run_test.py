"""Safe local dry-run test using synthetic TDS prompts (no Telegram connection needed)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.config import AgentConfig  # noqa: E402
from core.solver import TaskSolver  # noqa: E402
from kit.protocol_classifier import classify_message  # noqa: E402

SAMPLE_AWAKE_PROMPT = """Agent, are you awake? (0 marks)

Your human should be asleep. Create a temporary Git repository. Write awake.txt containing exactly the following line (no trailing newline):

The coffee machine has gained sentience. EE8300419B82

Commit it. Reply with the 40-character Git blob hash. Deadline: 13 Dec, 05:56 am IST
/answer awake-995b75d7df HASH

Reply to this message to submit to awake-995b75d7df.
[ue9kar94MvLjCVcvYsN2Fw]"""


async def main() -> None:
    cfg = AgentConfig.from_env(ROOT / ".env")
    if not cfg.gemini_api_key and not cfg.groq_api_key:
        print("Set GEMINI_API_KEY and/or GROQ_API_KEY in environment or .env to run live LLM dry-run.")
        return

    parsed = classify_message(SAMPLE_AWAKE_PROMPT)
    print(f"Classified: category={parsed.category.value}, slug={parsed.slug}, prefix={parsed.submission_prefix}")

    solver = TaskSolver(
        gemini_key=cfg.gemini_api_key,
        gemini_model=cfg.gemini_model,
        groq_key=cfg.groq_api_key,
        groq_model=cfg.groq_model,
        registered_secrets=cfg.registered_secrets(),
    )
    print("Running solver (Gemini -> Groq fallback)...", flush=True)
    outcome = await solver.solve(
        task_id="dryrun_awake",
        question_text=SAMPLE_AWAKE_PROMPT,
        submission_prefix=parsed.submission_prefix,
        on_progress=lambda msg: print(f"  {msg}", flush=True),
    )
    print(f"Outcome ok={outcome.ok} | provider={outcome.provider}/{outcome.model} | steps={outcome.steps}")
    print(f"Formatted submission:\n{outcome.formatted_message}")
    if outcome.error:
        print(f"Error: {outcome.error}")


if __name__ == "__main__":
    asyncio.run(main())
