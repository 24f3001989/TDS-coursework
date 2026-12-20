"""Local interactive & automated Testing Ground for TDS DM + 4-member P2 group collaboration.

Uses your real Gemini/Groq API keys and real TaskSandbox + policy gates, while simulating
`@tdsiitmbot` (DM & P2 group) and teammates' bots (Harsh / Piyush) safely offline.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AgentConfig  # noqa: E402
from core.solver import P2ShareGuard, TaskSolver  # noqa: E402
from core.verifier import format_submission_text  # noqa: E402
from kit.protocol_classifier import ActionDecision, authorise_action, classify_message  # noqa: E402

BOT_USERNAME = "tdsiitmbot"


@dataclass
class SimState:
    p2_messages: list[dict[str, Any]] = field(default_factory=list)
    dm_outbox: list[str] = field(default_factory=list)
    p2_outbox: list[str] = field(default_factory=list)
    waiting_task: Optional[dict[str, Any]] = None
    share_guard: P2ShareGuard = field(default_factory=lambda: P2ShareGuard(max_sends_per_task=3, cooldown_seconds=0.0))

    def add_p2(self, sender: str, text: str) -> None:
        self.p2_messages.append({"sender": sender, "text": text, "date": "sim"})
        print(f"  [P2 GROUP <- {sender}] {text}")


def _is_redirect_to_dm(source_chat: str, text: str) -> bool:
    return source_chat == "p2_group" and bool(
        re.search(r"(?i)open\s+this\s+(?:question|task)\s+in\s+a\s+private\s+chat\s+with\s+me", text)
    )


def _is_manual_skip(title: Optional[str], text: str, skip_titles: tuple[str, ...]) -> bool:
    ht = (title or "").lower()
    hx = text.lower()
    return any(p in ht or p in hx for p in skip_titles) or any(
        c in hx for c in ("your insurance locks", "tap play to use the app")
    )


async def handle_sim_bot_message(
    *,
    state: SimState,
    solver: TaskSolver,
    cfg: AgentConfig,
    source_chat: str,
    text: str,
) -> None:
    print(f"\n=== INCOMING ({source_chat.upper()} <- @{BOT_USERNAME}) ===")
    if _is_redirect_to_dm(source_chat, text):
        parsed = classify_message(text)
        cmd = f"/open {parsed.slug}" if parsed.slug else "/games"
        state.dm_outbox.append(cmd)
        print(f"  [DM HANDOFF] P2 group prompt asked for private DM -> sent `{cmd}` to DM (did NOT lock slug).")
        return

    parsed = classify_message(text)
    decision, explanation = authorise_action(parsed)
    if decision in {ActionDecision.SOLVE_AND_SUBMIT, ActionDecision.SOLVE_AND_RETRY} and _is_manual_skip(
        parsed.canonical_title, text, cfg.skip_titles
    ):
        print(f"  [MANUAL_SKIP -> NO_REPLY] Skipped manual game: {parsed.canonical_title}")
        return

    print(f"  [CLASSIFIER] {parsed.category.value} -> {decision.value} ({explanation})")
    if decision not in {ActionDecision.SOLVE_AND_SUBMIT, ActionDecision.SOLVE_AND_RETRY}:
        return

    await _run_solver_step(
        state=state,
        solver=solver,
        source_chat=source_chat,
        question_key=parsed.question_key or "sim:q",
        question_text=text,
        submission_prefix=parsed.submission_prefix,
    )


async def _run_solver_step(
    *,
    state: SimState,
    solver: TaskSolver,
    source_chat: str,
    question_key: str,
    question_text: str,
    submission_prefix: Optional[str],
) -> None:
    async def reader(limit: int) -> list[dict[str, Any]]:
        return state.p2_messages[-limit:]

    async def sender(msg_text: str) -> dict[str, Any]:
        ok, reason = state.share_guard.check_allowed(question_key, msg_text)
        if not ok:
            print(f"  [P2_GUARD BLOCKED] {reason}")
            return {"ok": False, "error": reason}
        state.share_guard.record_sent(question_key, msg_text)
        state.p2_outbox.append(msg_text)
        state.add_p2("Ravi (Our Bot)", msg_text)
        return {"ok": True}

    print("  [SOLVER] Running LLM + tools...", flush=True)
    outcome = await solver.solve(
        task_id="sim",
        question_text=question_text,
        submission_prefix=submission_prefix,
        p2_group_reader=reader,
        p2_group_sender=sender,
        previously_posted=state.share_guard.previously_posted(question_key),
        on_progress=lambda m: print(f"    {m}", flush=True),
    )

    if outcome.deferred:
        state.waiting_task = {
            "source_chat": source_chat,
            "question_key": question_key,
            "question_text": question_text,
            "submission_prefix": submission_prefix,
        }
        print(f"  [WAITING_P2] Paused silently: {outcome.reasoning}")
        return

    if not outcome.ok:
        print(f"  [FAILED] {outcome.error}")
        return

    state.waiting_task = None
    dest = "p2_group" if outcome.target_chat == "p2_group" else source_chat
    out_msg = outcome.formatted_message
    if dest == "p2_group":
        out_msg = format_submission_text(out_msg, submission_prefix, mention_bot=BOT_USERNAME)
        state.p2_outbox.append(out_msg)
        state.add_p2("Ravi (Our Bot -> ANSWER)", out_msg)
    else:
        state.dm_outbox.append(out_msg)
        print(f"  [DM OUTBOX -> @{BOT_USERNAME}] {out_msg}")


async def run_relay_in_p2_scenario(solver: TaskSolver, cfg: AgentConfig) -> None:
    print("\n================ SCENARIO 3: 03:14 AM RELAY -> SUBMIT IN P2 GROUP ================")
    state = SimState()
    state.add_p2("Harsh", "Agent Relay: my fragment 3 is 398790D9882F. Please post yours here the same way (1, 2).")
    state.add_p2("DS _ Piyush Singh", "Agent Relay: my fragment 1 is F77BAA4EDA2B")
    await handle_sim_bot_message(
        state=state,
        solver=solver,
        cfg=cfg,
        source_chat="dm",
        text=(
            "Each of the three members must open this question in a private chat with me, "
            "share their own numbered fragment with their P2 group, then each submit all three "
            "fragments in numerical order here. Format: 1st-2nd-3rd. Deadline: 20 Dec, 06:02 am IST.\n\n"
            "Your fragment 2: FF2E568C30F2\n"
            "Share it with your group, not your sign-in details.\n\n"
            "In your P2 group: /open@tdsiitmbot relay-sim02\n"
            "/answer@tdsiitmbot relay-sim02 FRAGMENTS"
        ),
    )
    print("  -> P2 outbox:", state.p2_outbox)
    print("  -> DM outbox:", state.dm_outbox)
    assert any(
        m.startswith("/answer@tdsiitmbot relay-sim02 ") and "F77BAA4EDA2B-FF2E568C30F2-398790D9882F" in m
        for m in state.p2_outbox
    ), "Expected final /answer@tdsiitmbot posted in P2 group!"
    assert state.dm_outbox == [], "Should NOT send final answer to DM when prompt specifies In your P2 group!"
    print("SCENARIO 3 PASSED!")


async def handle_teammate_p2_message(
    *,
    state: SimState,
    solver: TaskSolver,
    sender: str,
    text: str,
) -> None:
    state.add_p2(sender, text)
    if state.waiting_task is None:
        print("  [IDLE] No WAITING_P2 task -> 0 LLM calls, 0 output.")
        return
    print("  [WAKE_UP] New P2 message arrived -> re-evaluating WAITING_P2 task...")
    wt = state.waiting_task
    await _run_solver_step(
        state=state,
        solver=solver,
        source_chat=wt["source_chat"],
        question_key=wt["question_key"],
        question_text=wt["question_text"],
        submission_prefix=wt["submission_prefix"],
    )


async def run_relay_scenario(solver: TaskSolver, cfg: AgentConfig) -> None:
    print("\n================ SCENARIO 1: AGENT RELAY + ADAPTIVE FORMAT ================")
    state = SimState()

    # 1. Harsh's bot triggers in P2 group first (02:59 AM case)
    state.add_p2("Harsh", "Agent Relay: my fragment 3 is 9C1A863B065A. Please post yours here the same way (1, 2).")
    await handle_sim_bot_message(
        state=state,
        solver=solver,
        cfg=cfg,
        source_chat="p2_group",
        text=(
            "Each of the three members must open this question in a private chat with me, "
            "share their own numbered fragment with their P2 group, then each submit all three "
            "fragments in numerical order here. Format: 1st-2nd-3rd.\n"
            "/answer@tdsiitmbot relay-sim01 ANSWER"
        ),
    )
    assert state.dm_outbox == ["/open relay-sim01"], f"Expected DM handoff, got {state.dm_outbox}"

    # 2. TDS IITM sends Ravi's private prompt in DM
    await handle_sim_bot_message(
        state=state,
        solver=solver,
        cfg=cfg,
        source_chat="dm",
        text=(
            "Each of the three members must open this question in a private chat with me, "
            "share their own numbered fragment with their P2 group, then each submit all three "
            "fragments in numerical order here. Format: 1st-2nd-3rd. Deadline: 19 Dec, 05:46 am IST.\n\n"
            "Your fragment 2: 85CED0DC7793\n"
            "Share it with your group, not your sign-in details.\n"
            "/answer relay-sim01 ANSWER\nReply to this message to submit to relay-sim01."
        ),
    )
    print("  -> After DM prompt, P2 outbox:", state.p2_outbox)
    assert state.waiting_task is not None, "Should defer while Fragment 1 is missing"

    # 3. Piyush's bot posts Fragment 1 in an arbitrary format
    await handle_teammate_p2_message(
        state=state,
        solver=solver,
        sender="DS _ Piyush Singh",
        text="Hey team, my part (first fragment) is D539922A26DC",
    )
    print("  -> Final DM outbox:", state.dm_outbox)
    assert any("D539922A26DC-85CED0DC7793-9C1A863B065A" in m for m in state.dm_outbox), "Missing combined relay answer!"
    print("SCENARIO 1 PASSED!")


async def run_group_ask_scenario(solver: TaskSolver, cfg: AgentConfig) -> None:
    print("\n================ SCENARIO 2: ANSWER IN P2 GROUP ================")
    state = SimState()
    expected = hashlib.sha256(b"tds-p2-group-test").hexdigest()
    await handle_sim_bot_message(
        state=state,
        solver=solver,
        cfg=cfg,
        source_chat="dm",
        text=(
            "Group Challenge · 1 mark\n"
            "Compute the 64-character lowercase SHA-256 hex digest of the exact ASCII text `tds-p2-group-test` "
            "(no trailing newline) and post your final answer directly in your P2 group (do NOT reply here).\n"
            "/answer group-sha01 HASH"
        ),
    )
    print("  -> Expected SHA-256:", expected)
    print("  -> P2 outbox:", state.p2_outbox)
    assert any(expected in m and "@tdsiitmbot" in m for m in state.p2_outbox), "Expected answer posted to P2 group!"
    print("SCENARIO 2 PASSED!")


async def run_interactive(solver: TaskSolver, cfg: AgentConfig) -> None:
    print("\n================ INTERACTIVE TESTING GROUND ================")
    print("Commands:")
    print("  dm: <msg>      -> simulate message from @tdsiitmbot in solo DM")
    print("  p2bot: <msg>   -> simulate message from @tdsiitmbot inside P2 group")
    print("  harsh: <msg>   -> simulate Harsh's bot in P2 group")
    print("  piyush: <msg>  -> simulate Piyush's bot in P2 group")
    print("  show           -> view simulated P2 group & DM outbox")
    print("  quit           -> exit\n")
    state = SimState()

    while True:
        try:
            line = input("sim> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.lower() in {"quit", "exit"}:
            break
        if line.lower() == "show":
            print("P2 Group:", state.p2_messages)
            print("DM Outbox:", state.dm_outbox)
            print("Waiting Task:", bool(state.waiting_task))
            continue
        if ":" not in line:
            print("Prefix with dm:, p2bot:, harsh:, or piyush:")
            continue
        who, body = [x.strip() for x in line.split(":", 1)]
        wl = who.lower()
        if wl == "dm":
            await handle_sim_bot_message(state=state, solver=solver, cfg=cfg, source_chat="dm", text=body)
        elif wl == "p2bot":
            await handle_sim_bot_message(state=state, solver=solver, cfg=cfg, source_chat="p2_group", text=body)
        elif wl in {"harsh", "piyush"}:
            await handle_teammate_p2_message(state=state, solver=solver, sender=who, text=body)
        else:
            print("Unknown sender prefix. Use dm:, p2bot:, harsh:, or piyush:")


async def main() -> None:
    parser = argparse.ArgumentParser(description="TDS Agent Local Testing Ground")
    parser.add_argument(
        "--scenario",
        choices=("relay", "group-ask", "relay-p2", "all", "interactive"),
        default="all",
        help="Which test scenario to run.",
    )
    args = parser.parse_args()

    cfg = AgentConfig.from_env(ROOT / ".env")
    if not cfg.gemini_api_key and not cfg.groq_api_key:
        print("Set GEMINI_API_KEY and/or GROQ_API_KEY first to run the Testing Ground.")
        return

    solver = TaskSolver(
        gemini_key=cfg.gemini_api_key,
        gemini_model=cfg.gemini_model,
        groq_key=cfg.groq_api_key,
        groq_model=cfg.groq_model,
        registered_secrets=cfg.registered_secrets(),
    )

    if args.scenario == "interactive":
        await run_interactive(solver, cfg)
    elif args.scenario == "relay":
        await run_relay_scenario(solver, cfg)
    elif args.scenario == "group-ask":
        await run_group_ask_scenario(solver, cfg)
    elif args.scenario == "relay-p2":
        await run_relay_in_p2_scenario(solver, cfg)
    else:
        await run_relay_scenario(solver, cfg)
        await run_group_ask_scenario(solver, cfg)
        await run_relay_in_p2_scenario(solver, cfg)


if __name__ == "__main__":
    asyncio.run(main())
