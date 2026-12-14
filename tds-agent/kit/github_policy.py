"""
Public-only GitHub repository policy & immutable registry verifier template.
Prevents private repo creation, deletions, renames, visibility changes, force-pushes
(including `+refspec` / `-c` / `--all`), `.git/` hooks, `.github/workflows/`, and
writes to repositories not created by the agent for the current task.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


FORBIDDEN_GIT_FLAGS = frozenset({
    "--force",
    "-f",
    "--force-with-lease",
    "--force-if-includes",
    "--delete",
    "--mirror",
    "--all",
    "--tags",
    "--prune",
    "-c",
})

FORBIDDEN_OPS = frozenset({
    "delete_repo",
    "rename_repo",
    "change_visibility",
    "transfer_repo",
    "update_settings",
    "modify_collaborators",
    "force_push",
})


@dataclass(frozen=True)
class GitHubRepoRecord:
    repo_id: int
    owner: str
    name: str
    task_id: int
    visibility: str  # must remain "public"
    url: str


class PublicGitHubPolicy:
    """Enforces public-only creation, task scoping, and permanent existing-repo isolation."""

    def __init__(self) -> None:
        self._registry: dict[int, GitHubRepoRecord] = {}

    def register(self, rec: GitHubRepoRecord) -> None:
        if rec.visibility != "public":
            raise PermissionError("Private repository registration permanently blocked")
        self._registry[rec.repo_id] = rec

    def validate_creation(self, *, name: str, private: bool = False, task_id: Optional[int] = None) -> None:
        if private:
            raise PermissionError("Private repository creation blocked by public-only policy")
        if task_id is None:
            raise PermissionError("Authorised task_id required for repository creation")
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,60}$", name or "") or ".." in name:
            raise ValueError("Invalid repository name")
        if any(r.task_id == task_id for r in self._registry.values()):
            raise PermissionError(f"Duplicate repository creation blocked for task {task_id}")

    def validate_write(
        self,
        *,
        repo_id: int,
        owner: str,
        name: str,
        visibility: str,
        current_task_id: int,
        files: list[str] = (),
        git_args: list[str] = (),
        operation: str = "push",
    ) -> GitHubRepoRecord:
        if operation in FORBIDDEN_OPS:
            raise PermissionError(f"Prohibited GitHub operation blocked: {operation}")
        if visibility != "public":
            raise PermissionError("Non-public visibility write blocked (fail closed)")

        rec = self._registry.get(repo_id)
        if rec is None:
            raise PermissionError("Unregistered or existing personal repository write permanently blocked")
        if rec.task_id != current_task_id:
            raise PermissionError("Cross-task repository write blocked")
        if rec.owner != owner or rec.name != name:
            raise PermissionError("Repository owner/name mismatch (rename or transfer detected)")

        for arg in git_args:
            a = str(arg or "").strip()
            if a in FORBIDDEN_GIT_FLAGS or a.startswith(("--force", "--upload-pack", "--receive-pack", "+")):
                raise PermissionError(f"Forbidden git push argument/refspec blocked: {a}")

        for f in files:
            norm = f.replace("\\", "/")
            if norm.startswith("/") or norm.startswith("../") or "/../" in f"/{norm}/":
                raise PermissionError(f"Unsafe repository file traversal blocked: {f}")
            clean = norm
            while clean.startswith("./"):
                clean = clean[2:]
            if (
                clean.startswith(".github/workflows/")
                or clean.startswith(".git/")
                or clean == ".git"
                or clean.startswith(".env")
                or "/.env" in clean
            ):
                raise PermissionError(f"Forbidden repository file path blocked: {f}")

        return rec
