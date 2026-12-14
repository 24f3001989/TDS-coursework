"""Main entrypoint for the autonomous TDS P2 Telegram agent."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AgentConfig
from core.health_server import HealthServer
from core.telegram_gateway import TelegramGateway
from kit.lifecycle_store import LifecycleStore


def acquire_instance_lock(lock_path: Path):
    """Prevent duplicate agent instances sharing the same Telethon session."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("w", encoding="utf-8")
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


async def run_agent(dry_run_override: bool | None = None, start_health_server: bool = True) -> None:
    project_root = Path(__file__).resolve().parent
    config = AgentConfig.from_env(project_root / ".env")
    if dry_run_override is not None:
        config = AgentConfig(**{**config.__dict__, "dry_run": dry_run_override})

    config.validate_for_live_telegram()
    lock_handle = acquire_instance_lock(config.data_dir / "agent.lock")

    store = LifecycleStore(config.data_dir / "agent.db")
    store.initialize()
    store.migrate_non_question_pending()
    t_rec, q_rec = store.recover_interrupted()
    if t_rec or q_rec:
        print(f"Recovered interrupted rows: tasks={t_rec}, questions={q_rec}")

    gateway = TelegramGateway(config=config, store=store, project_root=project_root)
    health = HealthServer(port=config.port, status_provider=gateway.runtime_status) if start_health_server else None

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass

    if health is not None:
        await health.start()
    try:
        await gateway.start()
        worker_task = asyncio.create_task(gateway.process_pending_loop())
        tg_task = asyncio.create_task(gateway.client.run_until_disconnected())
        stop_wait = asyncio.create_task(stop_event.wait())

        done, pending = await asyncio.wait(
            {worker_task, tg_task, stop_wait},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if not task.cancelled() and task.exception() is not None:
                raise task.exception()
    except asyncio.CancelledError:
        pass
    finally:
        await gateway.stop()
        if health is not None:
            await health.stop()
        lock_handle.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="TDS P2 Autonomous Telegram Agent")
    parser.add_argument("--dry-run", action="store_true", help="Solve tasks without sending answers to TDS bot.")
    parser.add_argument("--live", action="store_true", help="Enable live replies to TDS bot.")
    args = parser.parse_args()

    dry_override = True if args.dry_run else (False if args.live else None)
    try:
        asyncio.run(run_agent(dry_run_override=dry_override))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
