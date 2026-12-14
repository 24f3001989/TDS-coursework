"""
Standalone executable tests for public-only GitHub isolation rules,
dual-provider quota-aware routing (90% threshold, effort schedule, shared 360s deadline),
and repository secret hygiene scanner verification.
"""

import time
import unittest
from pathlib import Path

from kit.github_policy import GitHubRepoRecord, PublicGitHubPolicy
from kit.router_policy import RouterPolicy, remaining_task_deadline
from scripts.audit_repo_secrets import scan_directory


KIT_ROOT = Path(__file__).resolve().parent.parent


class TestGitHubAndRoutingPolicies(unittest.TestCase):
    def test_public_only_repo_creation_and_existing_repo_isolation(self):
        gh = PublicGitHubPolicy()
        # Private creation blocked
        with self.assertRaises(PermissionError):
            gh.validate_creation(name="tds-p2-secret", private=True, task_id=1)

        # Public task-specific repo allowed and registered
        gh.validate_creation(name="tds-p2-sample-task", private=False, task_id=1)
        gh.register(
            GitHubRepoRecord(
                repo_id=900001,
                owner="example-user",
                name="tds-p2-sample-task",
                task_id=1,
                visibility="public",
                url="https://github.com/example-user/tds-p2-sample-task",
            )
        )

        # Duplicate creation for same task blocked
        with self.assertRaises(PermissionError):
            gh.validate_creation(name="tds-p2-sample-task-2", private=False, task_id=1)

        # Registered task push passes
        rec = gh.validate_write(
            repo_id=900001,
            owner="example-user",
            name="tds-p2-sample-task",
            visibility="public",
            current_task_id=1,
            files=["README.md", "solve.py"],
        )
        self.assertEqual(rec.repo_id, 900001)

        # Unregistered existing personal repository blocked permanently
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=12345, owner="example-user", name="personal-portfolio", visibility="public", current_task_id=1)

        # Rename / transfer / visibility flip / cross-task write / workflows / force-push blocked
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="renamed-repo", visibility="public", current_task_id=1)
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="private", current_task_id=1)
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=2)
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, files=[".github/workflows/ci.yml"])
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, git_args=["--force"])
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, git_args=["+main:main"])
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, files=[".git/hooks/pre-push"])
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, files=["../outside.py"])
        with self.assertRaises(PermissionError):
            gh.validate_write(repo_id=900001, owner="example-user", name="tds-p2-sample-task", visibility="public", current_task_id=1, operation="delete_repo")

    def test_dual_provider_routing_quotas_efforts_and_deadline(self):
        rp = RouterPolicy(quota_threshold_pct=90.0)
        self.assertEqual([p.name for p in rp.providers], ["openai", "google"])
        self.assertEqual(rp.effort_for_attempt("openai", 1), "medium")
        self.assertEqual(rp.effort_for_attempt("openai", 2), "high")
        self.assertEqual(rp.effort_for_attempt("openai", 3), "high")
        self.assertEqual(rp.effort_for_attempt("google", 1), "high")

        self.assertTrue(rp.is_quota_eligible({"available": True, "five_hour_used_pct": 12.0, "weekly_used_pct": 5.0})[0])
        self.assertFalse(rp.is_quota_eligible({"available": True, "five_hour_used_pct": 90.0, "weekly_used_pct": 5.0})[0])
        self.assertFalse(rp.is_quota_eligible({"available": True, "five_hour_used_pct": 10.0, "weekly_used_pct": 91.0})[0])
        self.assertFalse(rp.is_quota_eligible({"available": True})[0])  # fail closed on missing metrics
        self.assertFalse(rp.is_quota_eligible(None)[0])

        base = time.time()
        self.assertAlmostEqual(remaining_task_deadline(created_epoch=base, now_epoch=base + 45.0), 315.0, places=3)
        self.assertAlmostEqual(remaining_task_deadline(created_epoch=base, now_epoch=base + 30.0, official_deadline_seconds=120.0), 90.0, places=3)

    def test_public_kit_workspace_contains_no_secrets_or_symlinks(self):
        self.assertEqual(scan_directory(KIT_ROOT), [])

    def test_secret_scanner_catches_fake_comment_trick_with_encoded_token(self):
        import base64, tempfile
        token = "github_pat_" + ("Z" * 24)
        enc = base64.b64encode(token.encode()).decode()
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "tricky.py").write_text(f"# fake comment should not bypass\nKEY = '{enc}'\n", encoding="utf-8")
            hits = scan_directory(p)
            self.assertGreaterEqual(len(hits), 1)
            self.assertTrue(any("GitHub PAT" in h for h in hits))


if __name__ == "__main__":
    unittest.main(verbosity=2)
