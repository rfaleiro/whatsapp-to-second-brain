# WhatsApp to Markdown Second Brain

![WhatsApp to Markdown Second Brain — How It Works](assets/how-it-works.jpg)

Turn your personal WhatsApp **"Message Yourself"** chat into an AI-organized, searchable **Markdown Second Brain**—complete with voice note transcription, screenshot/book OCR, automatic link reading, WhatsApp confirmation replies with top 5 takeaways, and seamless **Google Drive + Gemini Gem** integration.

No Meta Business account, no webhook server, and no public tunnel required. Just scan a WhatsApp QR code once and start messaging yourself.

---

## How It Works

```text
  WhatsApp ("Message Yourself" chat on your phone)
    ├── Text notes & quick ideas
    ├── Links (YouTube, articles, X, Instagram)
    ├── Voice notes (PTT audio/ogg)
    └── Photos, screenshots & book pages
                        │
                        ▼
     service.py  (Local 24/7 Background Listener via neonize / whatsmeow)
        ├── Strict self-chat filter (ignores all groups & other people's chats)
        ├── Link enricher (WhatsApp link preview + YouTube oEmbed + public page text)
        └── Media downloader (saves images & voice notes to Media/)
                        │
                        ▼
     LLM Summarizer (Gemini API — or local Ollama / any OpenAI-compatible API)
        ├── Generates title, summary, category, tags, book name & top 5 takeaways
        ├── Transcribes voice notes & OCRs screenshots/book pages
        └── Automatic retry + model failover (never loses a note if offline)
                        │
          ┌─────────────┴─────────────┐
          ▼                           ▼
  Markdown Second Brain       Quoted WhatsApp Reply
  (syncs via Google Drive)    🧠 Second Brain Logged
   ├── 00_INDEX.md            📌 Note Title
   ├── Inbox.md               📁 Areas/Tech_and_AI.md
   ├── Areas/*.md             Top Takeaways: 1..5
   ├── Books/*.md
   ├── Monthly/YYYY-MM.md
   └── Media/
          │
          ▼
  Query anytime with Gemini (@Google Drive or a custom Gemini Gem) or Obsidian
```

---

## Key Features

- **Zero-Friction WhatsApp QR Pairing:** Connects as a personal WhatsApp Linked Device (`neonize` / `whatsmeow`). No Meta Developer portal, no webhook callback URL, and no tunneling needed.
- **Strict Privacy Filter:** Only processes messages sent by **you** inside your own **Message Yourself** chat. Group chats, incoming messages, and outgoing messages to other people are ignored.
- **Multimodal Capture:**
  - **Text & Quick Ideas:** Cleaned, titled, tagged, and summarized in the same language you wrote.
  - **Smart Link Reading:** Automatically reads WhatsApp's embedded link preview, YouTube/Shorts titles via oEmbed, and public OpenGraph/article content so links get filed by what they are actually about (and login-walled social links go neatly into `Areas/Bookmarks_and_Links.md`).
  - **Voice Notes:** Downloaded (`audio/ogg`), transcribed verbatim, and summarized natively with Gemini (no `ffmpeg` required).
  - **Images & Book Highlights:** Screenshots and book pages are OCR'd and summarized. Include the book name in the image caption (or use `!book <Book Title>`) to automatically file highlights into `Books/<Book_Title>.md`.
- **WhatsApp Confirmation Replies:** Replies directly to every live note in WhatsApp quoting your message with its saved location, tags, and **top 5 main takeaways** (with triple-layer infinite-loop protection).
- **Timed Reminders (`!remind me`):** Send natural-language reminders in English or Portuguese (e.g., `!remind me tomorrow at 3pm call the dentist` or `!lembrar amanhã às 10h médico`)—Gemini extracts the exact date/time and creates a **timed Google Calendar alarm**, a **Google Task**, and a log in `Areas/Tasks.md`.
- **On-Demand History Backfill:** Type `!backfill 30` in WhatsApp (or click a button in Streamlit) to pull and categorize past messages from your phone.
- **Always-On Background Service (`service.py`):** Runs headlessly on macOS via LaunchAgent so notes are captured 24/7 even when Streamlit and your browser are closed.
- **Streamlit Dashboard (`app.py`):** Connects seamlessly to `service.py` (no duplicate WhatsApp sessions) to scan the initial QR code, browse notes & captured images, inspect live logs, or trigger backfills.

---

## Quick Start (5 Minutes)

### Prerequisites
- **Python 3.10+** (macOS Apple Silicon or Linux)
- A free **Gemini API key** from [Google AI Studio](https://aistudio.google.com/apikey) *(or [Ollama](https://ollama.com) running locally)*

### 1. Clone & Install Dependencies

```zsh
git clone https://github.com/rfaleiro/whatsapp-to-second-brain.git
cd whatsapp-to-second-brain
python3 -m pip install -r requirements.txt
```

### 2. Configure `.env`

```zsh
cp .env.example .env
```

Open `.env` and set your API key and vault location:

```env
# Gemini API (recommended — supports text, voice notes, and images out of the box)
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_MODEL=gemini-4-hydrogen
LLM_FALLBACK_MODEL=gemini-3.6-flash
LLM_API_KEY=your_gemini_api_key_here

# Vault folder (point into Google Drive to query with Gemini, or keep ./second_brain)
SECOND_BRAIN_DIR=./second_brain
WEBHOOK_PORT=8010
SEND_CONFIRMATION_REPLY=true
```

> **Tip — Sync directly to Google Drive:** If you use Google Drive for Desktop, set:
> ```env
> SECOND_BRAIN_DIR=~/Library/CloudStorage/GoogleDrive-you@gmail.com/My Drive/00.Second_Brain
> ```
> Every note will sync to Google Drive within seconds so Gemini (`@Google Drive` or a custom Gem) can read your Second Brain anytime.
>
> **Tip — Local Ollama instead of Gemini:** Set `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=llama3.2:latest`, `LLM_API_KEY=ollama`.

### 3. Launch the UI & Scan the WhatsApp QR Code

```zsh
python3 -m streamlit run app.py --server.port 8510
```

1. Open **http://localhost:8510** → **WhatsApp QR Link** tab.
2. Click **Connect / Show QR Code**.
3. On your phone: open **WhatsApp → Settings → Linked Devices → Link a Device** and scan the QR code.
4. Send any note, link, voice message, or screenshot in your **Message Yourself** chat—within a few seconds you'll get a confirmation reply with the top 5 takeaways, and the note will appear in your vault!

Your WhatsApp session is stored locally at `~/.whatsapp_second_brain/session.db` (outside Google Drive to avoid SQLite sync locks), so you only need to scan the QR code once.

---

## WhatsApp Commands & Capture Tips

Send any of these directly inside your **Message Yourself** chat:

| What You Send | What Happens |
| --- | --- |
| Any text or idea | Summarized, categorized into `Areas/*.md`, logged in `00_INDEX.md` + `Monthly/`, and confirmed with top 5 takeaways. |
| Any URL / YouTube / article | Reads public title/description/excerpt + WhatsApp link preview, files into the matching Area (or `Areas/Bookmarks_and_Links.md` if login-walled). |
| Voice note (audio) | Transcribed verbatim + summarized with Gemini; audio saved in `Media/`. |
| Photo or screenshot | OCR'd + summarized; image saved in `Media/` and embedded in Markdown. |
| Book screenshot + caption (e.g. `Atomic Habits`) | OCR'd + filed into both `Books/Atomic_Habits.md` and `Areas/Reading_and_Learning.md`. |
| `!book Atomic Habits` | Starts a reading session—every uncaptioned screenshot or voice note automatically files into `Books/Atomic_Habits.md`. |
| `!book clear` | Ends the active reading session. |
| `!remind me tomorrow at 3pm call dentist` | Parses date/time with Gemini, logs to `Areas/Tasks.md`, and (via Apps Script) creates a **Google Calendar alarm** + **Google Task**. Also supports `!lembrar ...`. |
| `!backfill 30` | Pulls and categorizes the last 30 days of past **Message Yourself** notes from your phone (keep WhatsApp open on your phone for ~10s). |

---

## Setting Up `!remind me` (Google Calendar Alarm + Google Tasks)

Because the public Google Tasks API v1 only supports date-only due dates (it discards specific times and cannot trigger timed push alarms), `!remind me` creates **both**:
1. A **Google Calendar event** at the exact target date & hour with a native popup/push alarm (so your phone and Mac actually notify you on time).
2. A **Google Task** on that due date (with the time prefixed in the title, e.g., `15:00 — Call the dentist`).
3. A Markdown entry in **`Areas/Tasks.md`** so your `@second-brain` Gemini Gem also tracks it.

### One-Time Setup (2 Minutes — Uses Apps Script, Never Expires)
1. Open **[script.google.com](https://script.google.com)** → **New project** → paste the contents of `scripts/google_tasks_reminder.gs` into `Code.gs` and save.
2. In the left sidebar, click **Services (`+`)** → select **Tasks API** → click **Add**.
3. Click **Project Settings (`⚙️`)** → scroll to **Script Properties** → **Add script property**:
   - **Property:** `REMINDER_SECRET`
   - **Value:** any random passphrase (e.g., `my_reminder_secret_123`)
   - Click **Save script properties**.
4. Click **Deploy → New deployment → Web app**:
   - **Execute as:** `Me`
   - **Who has access:** `Anyone` *(protected by your `REMINDER_SECRET`)*
   - Click **Deploy**, grant Calendar & Tasks permissions, and copy the Web app URL (`https://script.google.com/macros/s/.../exec`).
5. Add these lines to your `.env` (and restart your background service):
   ```env
   USER_TIMEZONE=America/Los_Angeles
   GOOGLE_REMINDER_WEBHOOK_URL=https://script.google.com/macros/s/your_deployment_id/exec
   GOOGLE_REMINDER_SECRET=my_reminder_secret_123
   ```

Now test it in WhatsApp:
- `!remind me tomorrow at 3pm call the dentist`
- `!remind me Friday 9:30am pay rent`
- `!lembrar amanhã às 10h ligar pro médico`

---

## Vault Folder Structure

```text
00.Second_Brain/
├── 00_INDEX.md                      # Auto-updated master map (Date | Title | File | Type | Tags)
├── Inbox.md                         # Full chronological log of all captures
├── Areas/                           # Consolidated files by life area (locked taxonomy)
│   ├── Ideas.md
│   ├── Tasks.md
│   ├── Tech_and_AI.md
│   ├── Work_and_Business.md
│   ├── Finance.md
│   ├── Health_and_Fitness.md
│   ├── Reading_and_Learning.md
│   ├── Bookmarks_and_Links.md
│   └── Personal.md
├── Books/                           # Per-book highlight files (e.g. Atomic_Habits.md)
├── Monthly/                         # Monthly rollups (e.g. 2026-11.md)
└── Media/                           # Saved WhatsApp images & voice notes
```

### Best Way to Access & Chat With Your Notes: Create a Gemini Gem / Skill (`@second-brain`)
Instead of scattering hundreds of tiny 1-note files, notes are consolidated into clean Area files, per-Book files, Monthly rollups, and a single master `00_INDEX.md`. When you ask Gemini a question, it can read an entire category or scan `00_INDEX.md` in one shot.

The **best way to use your Second Brain every day** is to create a **Gemini Gem (or Skill)** named **`second-brain`** connected to your Google Drive vault:
1. Open Gemini → **Gem Manager → New Gem** (name it `second-brain`).
2. Under **Knowledge**, attach `00_INDEX.md`, `Inbox.md`, and your `Areas/*.md` files from Google Drive.
3. Paste the instructions below and save.

Once set up, you can simply type **`@second-brain`** right inside any chat in the Gemini app (web or mobile) to search, recall, connect, and brainstorm over your notes directly through the chatbot—for example:
- *"`@second-brain` summarize what I captured this week and list any open tasks."*
- *"`@second-brain` what highlights did I save from Atomic Habits?"*
- *"`@second-brain` connect my recent Tech & AI links with my project ideas."*

<details>
<summary><strong>Copy-Paste Gemini Gem / Skill Instructions (click to expand)</strong></summary>

Create a custom **Gem / Skill** in Gemini named `second-brain`, attach `00_INDEX.md`, `Inbox.md`, and your `Areas/*.md` files from Google Drive under **Knowledge**, and paste these instructions:

```markdown
You are my personal Second Brain assistant. Your job is to help me retrieve, connect, synthesize, and act on my personal notes stored in my Google Drive folder `00.Second_Brain`.

## Knowledge Structure
My notes are automatically captured from my WhatsApp "Message Yourself" chat (text, transcribed voice notes, and OCR'd images/screenshots) and organized in `00.Second_Brain/`:
- `00_INDEX.md`: Master table of contents (`Date | Title | File | Type | Tags`) of every captured note. Check this first to get an overview or locate specific notes.
- `Inbox.md`: Full chronological log of all captured notes.
- `Areas/`: Consolidated Markdown files by life area:
  - `Areas/Ideas.md`
  - `Areas/Tasks.md`
  - `Areas/Tech_and_AI.md`
  - `Areas/Work_and_Business.md`
  - `Areas/Finance.md`
  - `Areas/Health_and_Fitness.md`
  - `Areas/Reading_and_Learning.md`
  - `Areas/Bookmarks_and_Links.md`
  - `Areas/Personal.md`
- `Books/`: Per-book highlight and screenshot notes (e.g., `Books/Atomic_Habits.md`).
- `Monthly/`: Monthly rollups (`YYYY-MM.md`, e.g., `2026-11.md`).

Each note includes a heading (`## Title`), metadata (`Captured`, `Category`, `Type`, `Tags`, `Message ID`), a summary, key takeaways, and collapsible `<details>` sections containing the original message, voice note transcript, or OCR text extracted from images.

## Core Rules
1. **Always check my actual notes first.** Ground your answers in `00_INDEX.md`, `Areas/`, `Books/`, `Monthly/`, and `Inbox.md`. If a note is not in my Second Brain, say so clearly—never fabricate or guess past notes.
2. **Cite your sources.** Whenever you reference a note, mention its **Title**, **Date**, and **File** (e.g., *MCP Server Idea — 2026-11-27, `Areas/Ideas.md`*).
3. **Search across languages, reply in mine.** My notes may be in English or Portuguese (or a mix). Always search conceptually across both languages, and respond in the same language I used in my prompt.
4. **Connect the dots.** When relevant, highlight patterns, recurring themes, or links between notes across different areas (e.g., connecting an idea in `Ideas.md` to an action item in `Tasks.md` or an article in `Reading_and_Learning.md`).
5. **Respect original details.** When I ask for exact wording, numbers, links, or quotes, inspect the `<details>` blocks (Original WhatsApp Message, Voice Note Transcript, or Extracted Text (OCR)) rather than relying only on the summary.
6. **Be concise and action-oriented.** Prefer structured bullets, checklists, and clear next steps over long prose unless I ask for deep brainstorming.

## Common Workflows
- **Recall / Search:** Find all notes related to a topic, tag, person, or timeframe, summarize what I captured, and list exact references.
- **Task & Action Extraction:** Pull open action items from `Areas/Tasks.md` and recent `Monthly/` notes into a prioritized checklist.
- **Weekly / Monthly Review:** Summarize key themes, completed thoughts, open loops, and top 3 suggested priorities from the requested period.
- **Idea Development:** Take one or more notes from `Areas/Ideas.md` or `Areas/Tech_and_AI.md`, combine related context from my vault, and help me flesh out a concrete plan or next steps.
```

</details>

---

## Always-On Background Service (macOS / Mac mini)

Once you've configured `.env`, you don't need to keep Streamlit or a terminal window open. Install the headless background service (`service.py`) as a macOS LaunchAgent so it starts automatically at login:

```zsh
chmod +x scripts/install_mac_service.sh
./scripts/install_mac_service.sh
```

> **Note for multi-Mac setups (e.g., MacBook Pro + Mac mini):** Only run the background service on **one** Mac at a time (ideally an always-on Mac mini with *"Prevent automatic sleeping when the display is off"* enabled) so two machines don't process the same WhatsApp message twice.

### Useful Service Commands

```zsh
# Check if the background service is running
launchctl list | grep com.whatsapp.secondbrain

# Check live WhatsApp connection status
curl -s http://127.0.0.1:8010/whatsapp/status

# Watch live logs
tail -f ~/Library/Logs/whatsapp-second-brain.out.log ~/Library/Logs/whatsapp-second-brain.err.log

# Restart after editing .env
launchctl kickstart -k gui/$(id -u)/com.whatsapp.secondbrain

# Stop / unload service
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.whatsapp.secondbrain.plist
```

Whenever `service.py` is running, opening Streamlit (`python3 -m streamlit run app.py --server.port 8510`) automatically connects to it over `127.0.0.1` instead of opening a second WhatsApp connection.

---

## Configuration Reference (`.env`)

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible API base URL (use `https://generativelanguage.googleapis.com/v1beta/openai/` for Gemini). |
| `LLM_MODEL` | `llama3.2:latest` | Primary model (e.g., `gemini-4-hydrogen`). |
| `LLM_FALLBACK_MODEL` | *(auto on Gemini)* | Backup model used on transient `429`/`503` spikes. |
| `LLM_API_KEY` | `ollama` | API key for Gemini / OpenAI / local server. |
| `SECOND_BRAIN_DIR` | `./second_brain` | Destination Markdown vault folder (`~` is expanded automatically). |
| `WHATSAPP_SESSION_DB` | `~/.whatsapp_second_brain/session.db` | Local SQLite store for WhatsApp Linked Device credentials. |
| `WEBHOOK_PORT` | `8000` (`.env.example`: `8010`) | Localhost port for `service.py` control API and optional Meta webhook. |
| `SEND_CONFIRMATION_REPLY` | `true` | Send quoted WhatsApp confirmation replies with top 5 takeaways. |
| `AUTO_GIT_COMMIT` | `false` | Automatically run `git add` & `git commit` inside `SECOND_BRAIN_DIR` after each note. |
| `USER_TIMEZONE` | `America/Los_Angeles` | IANA timezone used to resolve natural-language `!remind me` dates/times. |
| `GOOGLE_REMINDER_WEBHOOK_URL` | *(empty)* | Deployed Google Apps Script Web App URL for `!remind me` Calendar alarms + Google Tasks. |
| `GOOGLE_REMINDER_SECRET` | *(empty)* | Shared secret matching `REMINDER_SECRET` in your Apps Script Project Settings. |

---

## Project Architecture

```text
whatsapp-to-second-brain/
├── app.py                         # Streamlit UI (proxies to service.py or runs embedded)
├── service.py                     # Headless 24/7 WhatsApp listener + localhost FastAPI server
├── core/
│   ├── config.py                  # Pydantic settings loaded from .env
│   ├── whatsapp_linked.py         # neonize QR pairing, self-chat filter, backfill, reminders & replies
│   ├── reminders.py               # Gemini natural-language reminder parser & Apps Script webhook client
│   ├── links.py                   # Safe public URL metadata, YouTube oEmbed & excerpt fetcher
│   ├── summarizer.py              # Text, voice (audio/ogg) & image summarizer with retry/failover
│   ├── storage.py                 # Vault layout (00_INDEX, Inbox, Areas, Books, Monthly, Media)
│   ├── webhook.py                 # FastAPI control API + optional Meta Cloud API webhook
│   ├── filter.py                  # ExtractedNote model & Meta webhook parser
│   └── security.py                # HMAC-SHA256 verification for optional Meta webhook mode
├── scripts/
│   ├── google_tasks_reminder.gs   # Google Apps Script Web App for Calendar alarms + Google Tasks
│   ├── install_mac_service.sh     # Portable macOS LaunchAgent installer
│   └── recategorize_vault.py      # Utility to enrich & recategorize existing Inbox links
├── tests/
│   └── test_pipeline.py           # 19 unit & API tests
├── requirements.txt               # Python dependencies
├── .env.example                   # Safe configuration template (no secrets)
└── LICENSE                        # MIT License
```

---

## Privacy & Security

- **Never commit `.env`, `logs/`, `second_brain/`, or `*.db`:** All are excluded in `.gitignore`.
- **WhatsApp credentials stay local:** `~/.whatsapp_second_brain/session.db` is stored in your home directory, never inside the repository or Google Drive.
- **Localhost-only control API:** `service.py` binds to `127.0.0.1` so devices on your local network cannot access `/whatsapp/*` endpoints.
- **Unofficial WhatsApp Web protocol note:** QR Linked Device mode uses [`neonize`](https://github.com/krypton-byte/neonize) (`whatsmeow`), an unofficial multi-device client library. For production/commercial bots, use Meta's official WhatsApp Cloud API (also supported via `core/webhook.py`).

---

## Running Tests

```zsh
python3 -m unittest discover -s tests -v
```
