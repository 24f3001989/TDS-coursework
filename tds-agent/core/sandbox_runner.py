"""Isolated task workspace, secret-stripped command execution, and SSRF-safe URL downloader."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

import httpx

from kit.sandbox_policy import (
    build_bwrap_args,
    check_path_safety,
    validate_public_url,
)
from kit.telegram_policy import redact_secrets

MAX_OUTPUT_CHARS = 12_000
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
MAX_REDIRECTS = 5

_SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR", "COMSPEC")


def build_sanitized_env(task_dir: Path) -> dict[str, str]:
    """Construct a clean subprocess environment stripping all API keys and Telegram secrets."""
    env: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        val = os.environ.get(key)
        if val:
            env[key] = val
    env["HOME"] = str(task_dir)
    env["TMPDIR"] = str(task_dir)
    env["TMP"] = str(task_dir)
    env["TEMP"] = str(task_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Allow `git commit` inside temp repos without touching global user config
    env["GIT_AUTHOR_NAME"] = "TDS Agent"
    env["GIT_AUTHOR_EMAIL"] = "tds-agent@example.invalid"
    env["GIT_COMMITTER_NAME"] = "TDS Agent"
    env["GIT_COMMITTER_EMAIL"] = "tds-agent@example.invalid"
    return env


def _truncate_and_redact(text: str, registered_secrets: Iterable[str]) -> str:
    clean = redact_secrets(text, registered_secrets=registered_secrets)
    if len(clean) <= MAX_OUTPUT_CHARS:
        return clean
    half = MAX_OUTPUT_CHARS // 2 - 40
    return f"{clean[:half]}\n... [truncated {len(clean) - MAX_OUTPUT_CHARS} chars] ...\n{clean[-half:]}"


class TaskSandbox:
    """Isolated per-task directory and tool execution engine."""

    def __init__(self, task_id: int | str, registered_secrets: Iterable[str] = ()) -> None:
        self.task_dir = Path(tempfile.mkdtemp(prefix=f"tds_task_{task_id}_")).resolve()
        self.registered_secrets = tuple(registered_secrets)
        self.env = build_sanitized_env(self.task_dir)
        self._bwrap_available = sys.platform.startswith("linux") and shutil.which("bwrap") is not None

    def cleanup(self) -> None:
        shutil.rmtree(self.task_dir, ignore_errors=True)

    def _safe_path(self, rel_path: str) -> Path:
        raw = Path(rel_path)
        candidate = raw if raw.is_absolute() else (self.task_dir / raw)
        return check_path_safety(candidate, [self.task_dir])

    def write_file(self, path: str, content: str, append_newline: bool = False) -> dict[str, Any]:
        """Write exact text inside the sandbox workspace (no trailing newline by default)."""
        target = self._safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = content + ("\n" if append_newline and not content.endswith("\n") else "")
        target.write_bytes(payload.encode("utf-8"))
        return {
            "ok": True,
            "path": str(target.relative_to(self.task_dir)),
            "bytes": target.stat().st_size,
        }

    def read_file(self, path: str, max_bytes: int = 32768) -> dict[str, Any]:
        """Read a workspace file safely with size cap and secret redaction."""
        target = self._safe_path(path)
        if not target.exists() or not target.is_file():
            return {"ok": False, "error": f"File not found: {path}"}
        data = target.read_bytes()[: max(1, min(max_bytes, 65536))]
        text = data.decode("utf-8", errors="replace")
        return {
            "ok": True,
            "path": str(target.relative_to(self.task_dir)),
            "bytes": target.stat().st_size,
            "content": _truncate_and_redact(text, self.registered_secrets),
        }

    async def _exec_subprocess(self, cmd: list[str], timeout_sec: int) -> dict[str, Any]:
        capped_timeout = max(1, min(int(timeout_sec), 60))
        exec_cmd = cmd
        if self._bwrap_available:
            exec_cmd = build_bwrap_args(
                task_dir=str(self.task_dir),
                home_dir=str(self.task_dir),
                cmd=cmd,
            )

        proc = await asyncio.create_subprocess_exec(
            *exec_cmd,
            cwd=str(self.task_dir),
            env=self.env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=capped_timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"ok": False, "exit_code": -1, "error": f"Command timed out after {capped_timeout}s"}

        stdout = _truncate_and_redact(stdout_b.decode("utf-8", errors="replace"), self.registered_secrets)
        stderr = _truncate_and_redact(stderr_b.decode("utf-8", errors="replace"), self.registered_secrets)
        return {
            "ok": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout": stdout,
            "stderr": stderr,
        }

    async def run_shell(self, command: str, timeout_sec: int = 30) -> dict[str, Any]:
        """Execute a shell command inside the isolated task workspace."""
        if sys.platform == "win32":
            git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
            which_bash = shutil.which("bash")
            if git_bash.exists():
                cmd = [str(git_bash), "-lc", command]
            elif which_bash and "system32" not in which_bash.lower():
                cmd = [which_bash, "-lc", command]
            else:
                cmd = ["powershell", "-NoProfile", "-Command", command]
        else:
            cmd = ["/bin/sh", "-c", command]
        return await self._exec_subprocess(cmd, timeout_sec=timeout_sec)

    async def run_python(self, code: str, timeout_sec: int = 30) -> dict[str, Any]:
        """Execute a Python snippet inside the isolated task workspace."""
        script_path = self.task_dir / "_agent_step.py"
        script_path.write_text(code, encoding="utf-8")
        return await self._exec_subprocess([sys.executable, str(script_path)], timeout_sec=timeout_sec)

    async def fetch_url(self, url: str, save_as: Optional[str] = None, timeout_sec: int = 20) -> dict[str, Any]:
        """Fetch a public HTTP(S) URL with hop-by-hop SSRF/DNS validation."""
        current_url = url.strip()
        validate_public_url(current_url, resolve_dns=True)

        async with httpx.AsyncClient(follow_redirects=False, timeout=min(timeout_sec, 30)) as client:
            resp = None
            for _ in range(MAX_REDIRECTS + 1):
                validate_public_url(current_url, resolve_dns=True)
                resp = await client.get(current_url, headers={"User-Agent": "tds-agent/1.0"})
                if resp.is_redirect:
                    loc = resp.headers.get("location")
                    if not loc:
                        break
                    current_url = str(resp.url.join(loc))
                    continue
                break

        if resp is None:
            return {"ok": False, "error": "No HTTP response"}

        content = resp.content[:MAX_DOWNLOAD_BYTES]
        saved_rel: Optional[str] = None
        if save_as:
            target = self._safe_path(save_as)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            saved_rel = str(target.relative_to(self.task_dir))
        else:
            # Automatically save binary/large responses into workspace so Python can inspect them
            ctype = resp.headers.get("content-type", "").lower()
            if not any(t in ctype for t in ("text/", "json", "xml", "javascript")) or len(content) > 8192:
                slug_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(httpx.URL(current_url).path).name or "downloaded.bin")
                target = self._safe_path(slug_name[:64])
                target.write_bytes(content)
                saved_rel = str(target.relative_to(self.task_dir))

        preview = ""
        if len(content) <= 200_000:
            preview = _truncate_and_redact(content.decode("utf-8", errors="replace"), self.registered_secrets)

        return {
            "ok": resp.status_code < 400,
            "status_code": resp.status_code,
            "final_url": str(resp.url),
            "content_type": resp.headers.get("content-type", ""),
            "bytes": len(resp.content),
            "saved_path": saved_rel,
            "preview": preview[:6000],
        }
