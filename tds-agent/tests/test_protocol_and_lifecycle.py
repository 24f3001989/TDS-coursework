"""
Standalone executable conversation lifecycle, silent NO_REPLY policy,
proactive `/games` discovery, recorded-answer protection, feedback correlation,
and SQLite migration/recovery tests using synthetic fixtures.
"""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from kit.lifecycle_store import LifecycleStore
from kit.protocol_classifier import (
    ActionDecision,
    MessageCategory,
    authorise_action,
    classify_message,
    classify_with_ai_fallback,
    compute_content_hash,
    parse_games_menu,
)


BOT_ID = 1000000001
TASK_GROUP_ID = -1000000000002

SYNTHETIC_MENU_TEXT = (
    "TDS Sample Term Project 2\n\n"
    "Total marks earned: 1\n\n"
    "Sample A · 0 marks\n"
    "Completed · Submissions are closed.\n\n"
    "Synthetic Guess · 1 mark\n"
    "Attempted · Your current guess is 420\n\n"
    "Sample Open Task · 2 marks\n"
    "Not attempted · Open to view instructions.\n\n"
    "We will add new questions to Project 2 over time."
)

SYNTHETIC_MENU_BUTTONS = [
    ["View Sample A result"],
    ["Open Synthetic Guess"],
    ["Open Sample Open Task"],
    ["Refresh games"],
]

SYNTHETIC_OPENED_ANSWERED = (
    "Synthetic Guess · 1 mark\n\n"
    "Submit a whole number estimate.\n\n"
    "Attempted · Your current guess is 420\n"
    "0 changes left today.\n\n"
    "Reply to this message to submit to synthetic-guess. [sg1]"
)

SYNTHETIC_OPENED_UNANSWERED = (
    "Sample Open Task · 2 marks\n\n"
    "Compute the sample deterministic checksum of string 'kit-test'.\n"
    "/answer sample-open-task VALUE\n\n"
    "Reply to this message to submit to sample-open-task. [sot1]"
)


class TestProtocolAndLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = LifecycleStore(Path(self.tmpdir.name) / "kit_lifecycle.db")
        self.store.initialize()

    async def asyncTearDown(self):
        self.tmpdir.cleanup()

    def test_16_category_deterministic_classification(self):
        self.assertEqual(classify_message("Good morning everyone!").category, MessageCategory.INFORMATIONAL_MESSAGE)
        self.assertEqual(classify_message("Open a question from Games before sending an answer.").category, MessageCategory.ERROR_MESSAGE)
        self.assertEqual(classify_message("Correct! Full marks awarded.").category, MessageCategory.ANSWER_ACCEPTED)
        self.assertEqual(classify_message("Answer recorded: 420.").category, MessageCategory.ANSWER_RECORDED)
        self.assertEqual(classify_message("Incorrect answer. Try again.").category, MessageCategory.ANSWER_REJECTED)
        self.assertEqual(classify_message("Reminder: Please review the deadline notice.").category, MessageCategory.QUESTION_REMINDER)
        self.assertEqual(classify_message("Deadline checkpoint: 100 submissions received.").category, MessageCategory.DEADLINE_UPDATE)
        self.assertEqual(classify_message(SYNTHETIC_MENU_TEXT, buttons=SYNTHETIC_MENU_BUTTONS).category, MessageCategory.QUESTION_LIST)
        self.assertEqual(classify_message(SYNTHETIC_OPENED_ANSWERED).category, MessageCategory.QUESTION_ALREADY_ANSWERED)
        self.assertEqual(classify_message(SYNTHETIC_OPENED_UNANSWERED).category, MessageCategory.NEW_QUESTION)
        self.assertEqual(classify_message("xyzzy unstructured ping 999").category, MessageCategory.UNKNOWN_MESSAGE)

    def test_games_menu_parsing_and_open_target_filtering(self):
        entries = parse_games_menu(SYNTHETIC_MENU_TEXT, SYNTHETIC_MENU_BUTTONS)
        by_title = {e.title: e for e in entries}
        self.assertTrue(by_title["Sample A"].is_completed)
        self.assertTrue(by_title["Synthetic Guess"].is_attempted)
        self.assertEqual(by_title["Synthetic Guess"].recorded_answer, "420")
        self.assertTrue(by_title["Sample Open Task"].is_not_attempted)
        self.assertEqual(by_title["Sample Open Task"].open_button_text, "Open Sample Open Task")

    def test_recorded_and_manual_answer_protection(self):
        st = self.store.upsert_question(
            "slug:synthetic-guess",
            BOT_ID,
            canonical_title="Synthetic Guess",
            slug="synthetic-guess",
            status="ANSWER_RECORDED",
            recorded_answer="420",
            manual_protected=True,
        )
        self.assertEqual(st, "ANSWER_RECORDED")
        # Attempting to overwrite or enqueue protected question must fail closed
        st2 = self.store.upsert_question(
            "slug:synthetic-guess",
            BOT_ID,
            status="UNANSWERED",
        )
        self.assertEqual(st2, "ANSWER_RECORDED")
        self.assertIsNone(self.store.enqueue_task("slug:synthetic-guess", BOT_ID, 2001, "Re-solve"))

    def test_duplicate_question_different_message_id_deduplicated(self):
        parsed1 = classify_message(SYNTHETIC_OPENED_UNANSWERED)
        self.assertEqual(parsed1.category, MessageCategory.NEW_QUESTION)
        self.store.upsert_question(parsed1.question_key, BOT_ID, canonical_title=parsed1.canonical_title, status="UNANSWERED", question_text=SYNTHETIC_OPENED_UNANSWERED)
        tid = self.store.enqueue_task(parsed1.question_key, BOT_ID, 3001, SYNTHETIC_OPENED_UNANSWERED)
        self.assertIsNotNone(tid)

        # Second arrival with different msg_id recognizes tracked question
        known = {parsed1.question_key: self.store.get_question(parsed1.question_key)}
        parsed2 = classify_message(SYNTHETIC_OPENED_UNANSWERED, known_questions=known)
        self.assertEqual(parsed2.category, MessageCategory.QUESTION_REMINDER)
        self.assertIsNone(self.store.enqueue_task(parsed1.question_key, BOT_ID, 3999, SYNTHETIC_OPENED_UNANSWERED))

    def test_correlated_rejection_vs_ambiguous_feedback(self):
        # Unambiguous correlated rejection -> RETRY_PENDING
        self.store.upsert_question("slug:sample-open-task", BOT_ID, status="SUBMISSION_PENDING")
        rej = classify_message("Incorrect format. Try again.")
        updated = self.store.correlate_feedback(BOT_ID, rej.category.value, rej.raw_text, retry_allowed=rej.retry_allowed)
        self.assertEqual(updated["status"], "RETRY_PENDING")
        dec, exp = authorise_action(rej, correlated_question=updated)
        self.assertEqual(dec, ActionDecision.SOLVE_AND_RETRY)
        self.assertIn("revise", exp.lower())

        # Ambiguous simultaneous submissions -> None + NO_REPLY
        self.store.upsert_question("slug:q-a", TASK_GROUP_ID, status="SUBMISSION_PENDING")
        self.store.upsert_question("slug:q-b", TASK_GROUP_ID, status="SUBMISSION_PENDING")
        amb = classify_message("Wrong answer. Try again.")
        self.assertIsNone(self.store.correlate_feedback(TASK_GROUP_ID, amb.category.value, amb.raw_text, retry_allowed=True))
        amb_dec, amb_exp = authorise_action(amb, correlated_question=None)
        self.assertEqual(amb_dec, ActionDecision.NO_REPLY)
        self.assertIn("not overwrite", amb_exp.lower())

    async def test_silent_no_reply_gate_overrides_ai_and_caches_classification(self):
        calls = 0

        async def rogue_ai(text, ctx):
            nonlocal calls
            calls += 1
            # AI attempts to recommend SOLVE_AND_SUBMIT on ambiguous/informational notice
            return json.dumps({
                "category": "UNKNOWN_MESSAGE",
                "recommended_action": "SOLVE_AND_SUBMIT",
                "reason": "AI wanted to reply",
            })

        msg_text = "Unstructured system beacon telemetry ping"
        ch = compute_content_hash(msg_text)
        p1 = await classify_with_ai_fallback(msg_text, ai_classifier=rogue_ai, cached_result=self.store.get_cached_classification(ch))
        dec1, exp1 = authorise_action(p1)
        self.assertEqual(dec1, ActionDecision.NO_REPLY)
        self.assertIn("unclear", exp1.lower())
        self.store.save_cached_classification(ch, category=p1.category.value, recommended_action=p1.recommended_action.value, reason=p1.ai_reason)
        self.assertTrue(self.store.save_message_decision(BOT_ID, 4001, content_hash=ch, category=p1.category.value, decision=dec1.value, explanation=exp1))

        # Replay of same msg_id skips inference & duplicate persistence
        self.assertIsNotNone(self.store.get_message_decision(BOT_ID, 4001))
        self.assertFalse(self.store.save_message_decision(BOT_ID, 4001, content_hash=ch, category=p1.category.value, decision=dec1.value, explanation=exp1))

        # Different msg_id with identical body reuses classification_cache -> AI still called only once
        p2 = await classify_with_ai_fallback(msg_text, ai_classifier=rogue_ai, cached_result=self.store.get_cached_classification(ch))
        self.assertEqual(p2.confidence, "cached_ai")
        self.assertEqual(calls, 1)

    def test_submission_unknown_reconciliation_and_non_question_migration(self):
        self.store.upsert_question("slug:q-uncertain", BOT_ID, status="UNANSWERED")
        tid = self.store.enqueue_task("slug:q-uncertain", BOT_ID, 5001, SYNTHETIC_OPENED_UNANSWERED)
        with self.store.connect() as conn:
            conn.execute("UPDATE tasks SET status = 'submission_unknown', verified = 1 WHERE id = ?", (tid,))
            conn.execute("UPDATE questions SET status = 'SUBMISSION_UNKNOWN', active_task_id = ? WHERE question_key = 'slug:q-uncertain'", (tid,))

        # Reconcile via observed `/games` confirmation
        st = self.store.upsert_question("slug:q-uncertain", BOT_ID, status="ANSWER_RECORDED", recorded_answer="abc123")
        self.assertEqual(st, "ANSWER_RECORDED")
        with self.store.connect() as conn:
            trow = conn.execute("SELECT status FROM tasks WHERE id = ?", (tid,)).fetchone()
            self.assertEqual(trow["status"], "submitted")

        # Legacy pending non-question cleanup
        with self.store.connect() as conn:
            conn.execute(
                "INSERT INTO tasks (chat_id, message_id, question, status, created_at, updated_at) VALUES (?, ?, ?, 'pending', 'now', 'now')",
                (BOT_ID, 5002, "Open a question from Games before sending an answer."),
            )
        closed = self.store.migrate_non_question_pending()
        self.assertEqual(len(closed), 1)

    def test_opened_prompt_containing_feedback_words_still_classified_as_question(self):
        tricky_q = (
            "Edge Validator · 2 marks\n\n"
            "If an input checksum is incorrect, return 0 and try again cleanly.\n"
            "/answer edge-validator VALUE\n\n"
            "Reply to this message to submit to edge-validator. [ev1]"
        )
        parsed = classify_message(tricky_q)
        self.assertEqual(parsed.category, MessageCategory.NEW_QUESTION)
        self.assertEqual(parsed.question_key, "slug:edge-validator")

    def test_pause_gate_and_crash_recovery(self):
        self.store.upsert_question("slug:p1", BOT_ID, status="UNANSWERED")
        tid = self.store.enqueue_task("slug:p1", BOT_ID, 6001, SYNTHETIC_OPENED_UNANSWERED)
        self.store.set_paused(True)
        self.assertIsNone(self.store.claim_next_task())
        self.store.set_paused(False)
        claimed = self.store.claim_next_task()
        self.assertEqual(claimed["id"], tid)
        self.assertEqual(claimed["status"], "processing")
        t_rec, _ = self.store.recover_interrupted()
        self.assertEqual(t_rec, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
