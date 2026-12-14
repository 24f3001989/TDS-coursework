---
title: TDS Autonomous Agent
emoji: 🤖
colorFrom: blue
colorTo: indigo
sdk: gradio
app_file: app.py
---

# TDS P2 Autonomous Telegram Agent

A hardened 24/7 Telegram task-solving agent built around the MIT-licensed [`24f3002017/tds-p2-autonomous-agent-kit`](https://github.com/24f3002017/tds-p2-autonomous-agent-kit) safety & protocol layer, adapted for **free cloud hosting (Hugging Face Spaces Docker)** and **free LLM APIs (Gemini AI Studio primary + Groq fallback)**.

## Architecture & Guardrails

- **Strict `NO_REPLY` Default (`kit/protocol_classifier.py`):** 16-category `@tdsiitmbot` classifier + independent `authorise_action()` gate. Announcements, reminders, results, and ambiguous messages never receive replies.
- **Recorded-Answer Protection (`kit/lifecycle_store.py`):** Manual or previously recorded submissions (`manual_protected=1`) and `SUBMISSION_UNKNOWN` tasks are preserved in SQLite WAL state.
- **Three-Chat Telegram Isolation (`kit/telegram_policy.py`):** Listens only to `TDS_BOT_ID` (and optional `TDS_P2_GROUP_ID`). Owner commands (`!help`, `!status`, `!health`, `!stop`, `!resume`, `!selftest`) are accepted **only** inside a verified 1-member private `TDS_LOGS_GROUP_ID`.
- **Sandboxed Execution (`core/sandbox_runner.py` & `kit/sandbox_policy.py`):** Every task runs in an isolated temp workspace with **all API keys and Telegram session tokens stripped** from subprocess env, hop-by-hop SSRF/DNS validation on URLs, and outbound secret/PII scanning.
- **Free Dual-LLM Solver (`core/llm_providers.py`):** Auto-discovers your active Gemini Flash text/vision model via `GEMINI_API_KEY` and automatically falls back to `GROQ_API_KEY` (`llama-3.3-70b-versatile`) on `429` rate limits or transient errors.

## Setup (Hugging Face Space — Free, No Card Needed)

1. **Get Telegram Userbot API Credentials:**
   - Visit `https://my.telegram.org` → *API development tools* → create an app → note `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`.
   - In Telegram, create a **private group with only yourself** (create a group with a friend/alt, then remove them so it has 1 member = you).
2. **Generate Session String locally (once):**
   ```bash
   pip install telethon
   python scripts/generate_session.py
   ```
   Copy `TELEGRAM_SESSION_STRING` and your 1-member group's `chat_id` (`TDS_LOGS_GROUP_ID`).
3. **Get Free LLM Keys:**
   - `GEMINI_API_KEY` from Google AI Studio (`aistudio.google.com`).
   - `GROQ_API_KEY` from Groq (`console.groq.com`).
4. **Create a Private Hugging Face Space (Docker SDK):**
   - Upload the contents of `tds-agent/` to the Space.
   - Add these **Repository Secrets** in Space *Settings → Variables and secrets*:
     - `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_SESSION_STRING`
     - `TDS_BOT_ID` (e.g. `@tdsiitmbot`), `TDS_LOGS_GROUP_ID`
     - `GEMINI_API_KEY`, `GROQ_API_KEY`
     - Optional: `NOTIFY_BOT_TOKEN`, `NOTIFY_CHAT_ID`
     - Start with `DRY_RUN=true` to verify `!selftest` and passive logs; switch to `DRY_RUN=false` when ready.
5. **Keep Awake 24/7:**
   - Hugging Face Spaces sleep after 48h of zero HTTP requests. Point a free cron (e.g., a Cloudflare Worker cron every 15 minutes or UptimeRobot) at `https://<your-space>.hf.space/health`.

## Local Tests

```bash
python -m unittest discover -s tests -p "test_*.py" -v
python scripts/audit_repo_secrets.py
```
