# TDS Autonomous Telegram Bot — Complete Setup Guide (From Scratch)

This guide is for setting up **your own** 24/7 autonomous TDS Telegram agent using the shared `tds-agent/` codebase.  
Everything uses **free tiers with no credit card required** (Hugging Face Gradio ZeroGPU + Google AI Studio Gemini + Groq + Cloudflare Workers).

---

## 1. What to Keep vs. What You MUST Replace

> [!CAUTION]
> **Never reuse someone else's keys, tokens, group IDs, or Telegram session string.** Your friend's session controls *their* Telegram account and *their* API quotas.

| Variable | Keep or Replace? | Where You Get Yours |
|---|---|---|
| All code files (`app.py`, `agent.py`, `core/`, `kit/`, `scripts/`, `tests/`, `requirements.txt`, `packages.txt`, `README.md`) | **Keep as-is** | Copy from shared `tds-agent/` folder (do **not** copy `.venv/`, `data/`, or `.env`) |
| `TELEGRAM_API_ID` | **Replace (Yours)** | `https://my.telegram.org/apps` |
| `TELEGRAM_API_HASH` | **Replace (Yours)** | `https://my.telegram.org/apps` |
| `TELEGRAM_SESSION_STRING` | **Replace (Yours)** | Generated locally using `scripts/generate_session.py` with **your** phone number |
| `TDS_LOGS_GROUP_ID` | **Replace (Yours)** | Negative `chat_id` of **your** private 1-member Telegram group |
| `GEMINI_API_KEY` | **Replace (Yours)** | `https://aistudio.google.com` (free API key) |
| `GROQ_API_KEY` | **Replace (Yours)** | `https://console.groq.com` (free fallback API key) |
| `HF_TOKEN` & `HF_SPACE_URL` | **Replace (Yours)** | Your Hugging Face Read token & your Space Direct URL (for 24/7 ping) |
| `NOTIFY_BOT_TOKEN` & `NOTIFY_CHAT_ID` | **Optional (Yours)** | Only if you also want alerts sent to a personal BotFather bot |
| `TDS_BOT_ID` | **Same** | `@tdsiitmbot` (the official TDS bot you already use) |
| `DATA_DIR` | **Same** | `/tmp/tds_agent_data` (keeps runtime DB outside `/app` so `!selftest` passes 28/28) |
| `DISCOVERY_INTERVAL_SECONDS` | **Your choice** | `0` (quiet, push notifications only) or `3600` (hourly `/games` check) or `900` (15m) |
| `DRY_RUN` | **Start `true` → then `false`** | `true` during verification, `false` to go live |

---

## 2. Prerequisites (Create Free Accounts First)

Make sure you have:
1. **Python 3.10+** installed on your computer (needed only once locally to generate your Telegram session).
2. **Telegram account** already started with `@tdsiitmbot`.
3. **Google AI Studio** account (`https://aistudio.google.com`).
4. **Groq** account (`https://console.groq.com`).
5. **Hugging Face** account (`https://huggingface.co`).
6. **Cloudflare** account (`https://dash.cloudflare.com`).

---

## 3. Step-by-Step Setup

### Step 1 — Set Up the Folder Locally & Check Code Cleanliness
1. Place the shared `tds-agent/` folder on your PC.
2. Open a terminal inside `tds-agent/` and create a local virtual environment:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install telethon httpx aiohttp python-dotenv beautifulsoup4
   ```
   *(On Mac/Linux, use `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`.)*
3. Confirm no secrets were accidentally included in the code:
   ```powershell
   .\.venv\Scripts\python.exe scripts\audit_repo_secrets.py
   ```
   It must print `PUBLICATION SCAN CLEAN`.

---

### Step 2 — Get Your Free AI Keys (`GEMINI_API_KEY` + `GROQ_API_KEY`)
1. **Gemini (Primary + Vision):**
   * Go to `https://aistudio.google.com` → **Get API key** → **Create API key** → copy it (`GEMINI_API_KEY`).
   * Leave `GEMINI_MODEL` blank — the agent automatically discovers and falls back across working Gemini Flash models.
2. **Groq (Backup on rate limits / 503 outages):**
   * Go to `https://console.groq.com` → **API Keys** → **Create API Key** → copy it (`GROQ_API_KEY`).
3. *(Optional)* Test the solver locally on a mock prompt (does **not** touch Telegram):
   * **PowerShell:**
     ```powershell
     $env:GEMINI_API_KEY = Read-Host "GEMINI_API_KEY"
     $env:GROQ_API_KEY = Read-Host "GROQ_API_KEY"
     .\.venv\Scripts\python.exe scripts\dry_run_test.py
     ```
   * **Git Bash / Mac / Linux:**
     ```bash
     read -sp "GEMINI_API_KEY: " GEMINI_API_KEY && echo && export GEMINI_API_KEY
     read -sp "GROQ_API_KEY: " GROQ_API_KEY && echo && export GROQ_API_KEY
     .venv/Scripts/python.exe scripts/dry_run_test.py
     ```
   You should see `Outcome ok=True` and `/answer awake-995b75d7df 148fc2c40c3b73264c63231a7532373080cdcf73`.

---

### Step 3 — Create Your Private 1-Member Telegram Logs Group
The agent only accepts control commands (`!stop`, `!health`, `!selftest`, etc.) from a **private group where you are the sole member**.
1. In Telegram, create a new **Private Group** (e.g., name it `TDS Agent Logs`) by adding 1 friend or a throwaway bot.
2. Immediately **remove** that other person/bot from the group so **members = 1** (only you).

---

### Step 4 — Get Telegram API Credentials (`TELEGRAM_API_ID` & `TELEGRAM_API_HASH`)
> [!NOTE]
> A regular BotFather bot cannot read messages from `@tdsiitmbot` (Telegram blocks bot-to-bot messaging). The agent uses Telegram's official MTProto client API on your account, restricted strictly to `@tdsiitmbot` and your 1-member logs group.

1. Open **`https://my.telegram.org/auth`** in your browser *(use this direct login URL; disable VPN/ad-blockers if you see errors)*.
2. Enter your phone number with country code (e.g. `+9198XXXXXXXX`) and paste the login code sent to your Telegram app.
3. Click **API development tools** (or open `https://my.telegram.org/apps`).
4. Under **Create new application**:
   * **App title:** `tdsagent`
   * **Short name:** `tdsagent01` *(plain letters/numbers, no spaces)*
   * **URL:** leave blank *(or `https://example.com`)*
   * **Platform:** `Other`
5. Click **Create application** and copy **`App api_id`** (`TELEGRAM_API_ID`) and **`App api_hash`** (`TELEGRAM_API_HASH`).

---

### Step 5 — Generate `TELEGRAM_SESSION_STRING` & Get `TDS_LOGS_GROUP_ID`
Run the helper script locally:
```powershell
.\.venv\Scripts\python.exe scripts\generate_session.py
```
1. Enter your `TELEGRAM_API_ID` and `TELEGRAM_API_HASH`.
2. When Telethon prompts **`Please enter your phone (or bot token):`**, enter **your phone number with country code** (e.g. `+9198XXXXXXXX`) — **NOT a bot token**.
3. Enter the Telegram login code (and your 2FA password if enabled).
4. From the output, save:
   * **`TELEGRAM_SESSION_STRING=...`**
   * The negative **`chat_id`** of the group with **`members=1`** → this is your **`TDS_LOGS_GROUP_ID`**.

> [!TIP]
> Keep `TELEGRAM_SESSION_STRING` private. You can revoke it anytime in Telegram App → **Settings → Devices**.

---

### Step 6 — Create & Upload to a Private Hugging Face Space (Free)
1. Go to **`https://huggingface.co/new-space`**:
   * **Space name:** e.g. `tds-agent`
   * **License:** `mit`
   * **Space SDK:** **Gradio** → **Blank** *(Docker is paid; Gradio ZeroGPU is free)*
   * **Hardware:** **ZeroGPU (Free)** *(Note: `app.py` already has `import spaces` before `import gradio` and `@spaces.GPU` required by ZeroGPU.)*
   * **Visibility:** **Private**
   * Click **Create Space**.
2. **Upload files from inside `tds-agent/` directly to the Space root:**
   * Open Space **Files → Add file → Upload files** (or push via `git clone` / `git push`).
   * **Important:** Upload the contents *inside* `tds-agent/` so `app.py`, `agent.py`, `requirements.txt`, `packages.txt`, `README.md`, `LICENSE`, `kit/`, `core/`, `scripts/`, and `tests/` sit at the **top level** of the Space — **not** nested inside a `tds-agent/` subfolder.
   * **Do NOT upload** `.venv/`, `data/`, or any `.env` file.
   * Double-check the Space **Files** tab afterward to verify the `core/` and `kit/` folders are visible!

---

### Step 7 — Add Space Secrets & Variables
In your Space, open **Settings → Variables and secrets**:

Add these as **Secrets** (**New secret**):
* `TELEGRAM_API_ID` = *your api_id*
* `TELEGRAM_API_HASH` = *your api_hash*
* `TELEGRAM_SESSION_STRING` = *your session string from Step 5*
* `TDS_LOGS_GROUP_ID` = *your 1-member group `chat_id` (e.g. `-5...` or `-100...`)*
* `GEMINI_API_KEY` = *your Google AI Studio key*
* `GROQ_API_KEY` = *your Groq key*

Add these as **Variables** (**New variable**):
* `TDS_BOT_ID` = `@tdsiitmbot`
* `DATA_DIR` = `/tmp/tds_agent_data`
* `DRY_RUN` = `true`
* `DISCOVERY_INTERVAL_SECONDS` = `0` *(or `3600` if you want hourly `/games` sync; `0` = passive push-only)*

---

### Step 8 — Verify & Go Live
1. Wait for the Space status badge to change from **Building** → **Running** (first build takes ~2–3 minutes).
2. Open your **1-member Telegram logs group**. You should see `"TDS Agent started | ... | dry_run=True"`.
3. Send **`!health`** and **`!selftest`** in that logs group:
   * `!health` should reply `Health OK | paused=False | dry_run=True | bot_id=...`
   * `!selftest` should report **`Ran 28 tests ... OK`** (`exit=0`).
4. Go back to Space **Settings → Variables and secrets**, edit **`DRY_RUN`** from `true` to **`false`** (Space restarts automatically).
5. Send **`!health`** again and confirm **`dry_run=False`**.
6. *(Live test)* Send **`/test_agent`** to `@tdsiitmbot` in Telegram — your bot should solve it and reply `/test_agent <HASH>` within ~1 minute, and `@tdsiitmbot` should reply `Correct. Your agent can receive a task and send a correct answer.`!

---

### Step 9 — Keep the Space Awake 24/7 (Cloudflare Worker Cron)
Hugging Face Spaces sleep after **48 hours** of zero web traffic. Prevent this for free:
1. Create a **Read** token at `https://huggingface.co/settings/tokens` → **Create new token** → **Read** → copy the `hf_...` token.
2. Open your Space → click **`⋮` (three dots) → Embed this Space** → copy the **Direct URL** (`https://<your-user>-<space-name>.hf.space/`).
3. Go to Cloudflare (`https://dash.cloudflare.com`) → **Workers & Pages → Create → Create Worker** → **Edit code** and paste:
   ```javascript
   export default {
     async scheduled(event, env, ctx) {
       const res = await fetch(env.HF_SPACE_URL, {
         headers: { Authorization: `Bearer ${env.HF_TOKEN}` },
       });
       console.log("HF ping status:", res.status);
     },
   };
   ```
   Click **Deploy**.
4. In that Worker's **Settings → Variables and Secrets**:
   * Add **`HF_SPACE_URL`** = your Space Direct URL (`https://...hf.space/`)
   * Add **`HF_TOKEN`** = your `hf_...` Read token *(mark as Secret)*
5. In that Worker's **Settings → Triggers → Cron Triggers → Add**:
   * Enter **`0 */6 * * *`** (pings every 6 hours).
   * Click **Test** once to confirm `HF ping status: 200`.

---

## 4. Owner Control Commands (Use in Your 1-Member Logs Group Only)

| Command | What It Does |
|---|---|
| `!help` | List all available owner commands |
| `!health` | Check connection, `paused`, `dry_run`, and `bot_id` |
| `!status` / `!stats` | View question & task counts |
| `!history` | Show last 5 tracked questions and protection status |
| `!selftest` | Run all 28 safety & protocol tests inside the container |
| `!stop` | **Emergency kill switch:** pauses solving across restarts & cancels active jobs |
| `!resume` | Resume solving after `!stop` |

---

## 5. Quick Troubleshooting

* **`ModuleNotFoundError: No module named 'core'`:** The `core/` or `kit/` folders weren't uploaded to the Space root. Drag-and-drop the folders directly (or use `git push`), not individual top-level files only.
* **`No @spaces.GPU function detected during startup`:** Ensure `app.py` was not modified (`import spaces` must stay *before* `import gradio`, with `@spaces.GPU` on `check_status`).
* **`!selftest` fails on `FORBIDDEN_FILE: data/agent.db`:** Set Space Variable `DATA_DIR=/tmp/tds_agent_data` and let the Space restart.
* **`my.telegram.org` shows 404 or error:** Visit `https://my.telegram.org/auth` directly, disable VPN/ad-blockers, and keep the app short name alphanumeric with no spaces.
* **Harmless `BaseEventLoop.__del__: ValueError: Invalid file descriptor: -1` in HF logs:** Normal Python 3.10 cleanup noise from Gradio/ZeroGPU worker startup — ignore if the Space status is **Running** and `!health` responds.
