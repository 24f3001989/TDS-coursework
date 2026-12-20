"""One-time local helper to generate TELEGRAM_SESSION_STRING and locate your 1-member logs group ID."""

from __future__ import annotations

import asyncio
import getpass

from telethon import TelegramClient
from telethon.sessions import StringSession


async def main() -> None:
    api_id = int(input("Enter TELEGRAM_API_ID: ").strip())
    api_hash = getpass.getpass("Enter TELEGRAM_API_HASH (hidden): ").strip()

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_str = client.session.save()
        me = await client.get_me()
        print("\n=== COPY THIS INTO YOUR CLOUD SECRETS (NEVER COMMIT TO GIT) ===")
        print(f"TELEGRAM_SESSION_STRING={session_str}")
        print(f"Logged in as: {me.first_name} (user_id={me.id})")

        print("\n=== Your groups (1-member -> TDS_LOGS_GROUP_ID, 4-member P2 group -> TDS_P2_GROUP_ID) ===")
        async for dialog in client.iter_dialogs(limit=50):
            if dialog.is_group:
                try:
                    parts = await client.get_participants(dialog.entity, limit=10)
                    print(f"- {dialog.name!r} | chat_id={dialog.id} | members={len(parts)}")
                except Exception:
                    print(f"- {dialog.name!r} | chat_id={dialog.id}")


if __name__ == "__main__":
    asyncio.run(main())
