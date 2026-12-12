# Jobert

Jobert is an AI-powered job application assistant that tracks internships and helps you prepare applications using your CV and a Notion-based Knowledge Base.

---

## Architecture

| Component | Technology |
| :--- | :--- |
| **Scraper** | Python 3.11 (GitHub Actions) |
| **Orchestrator** | FastAPI |
| **Onboarding Bot** | Telegram Bot API (`python-telegram-bot`) |
| **Database** | Supabase (Postgres + Storage) |
| **AI Agent** | Gemini 3 Flash |
| **Knowledge Base** | Notion API |

---

## One-time Setup

### 1 · Telegram Configuration
1. **Create a Bot**: Chat with [@BotFather](https://t.me/BotFather), send `/newbot`, and save your **Bot Token**.
2. **Get Chat ID**:
   - Add your bot to a group.
   - Send a message (e.g., `/test`).
   - Visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`.
   - Copy the `id` from the `"chat"` object (e.g., `-100...`).

### 2 · Supabase Configuration
1. **Database**: Run the SQL in `schema.sql` in your Supabase SQL Editor.
2. **Storage**: Create a **public** bucket named `cv_storage` in Supabase Storage.
3. **Credentials**: Copy your `SUPABASE_URL` and `SUPABASE_KEY` (service_role) from **Project Settings → API**.

### 3 · Encryption Key
Generate a secure 32-byte key for encrypting user tokens:
```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 4 · Notion Integration
1. Go to [Notion Integrations](https://www.notion.so/my-integrations).
2. Create a new "Internal Integration".
3. **IMPORTANT**: On a page in your Notion workspace, click `...` → `Connect to` → Select your integration. This allows the bot to create your KB page.

---

## Running the Application

### Local Development
1. **Install Dependencies**:
   ```bash
   pip install -r requirements.txt
   pip install -r backend/requirements.txt
   ```
2. **Configure `.env`**: Copy `.env.example` to `.env` and fill in all values.
3. **Start the Onboarding Bot**:
   ```bash
   python -m backend.bot
   ```
4. **Start the API Orchestrator**:
   ```bash
   uvicorn backend.main:app --reload
   ```

### Deployment
The scraper continues to run on **GitHub Actions**. The backend (FastAPI + Bot) is designed to run on **Fly.io**, **DigitalOcean**, or any persistent VPS.

### API health alerts
Before sending job notifications, the scheduled scraper checks that Trackr still
returns usable programme lists and the fields Jobert depends on, including
`openingDate`. Invalid JSON,
request failures, missing programme fields, changed response wrappers, or empty
results across every configured season pause the scrape and send a Telegram API
alert with a link to the failed GitHub Actions run.
Timeouts and connection failures are retried twice for the affected request
before the run pauses. Invalid responses still fail immediately.

Jobert only notifies programmes with a confirmed opening date on or before today,
no past closing date, and a reachable external link. Missing or invalid
dates are treated as unconfirmed. Each eligible programme not already in
`seen_jobs.json` gets an individual emoji alert, newest opening date first.
Jobert sends at most 15 per run, waits two seconds between alerts, and defers
any remaining listings to the next run. Only successful sends are added to
`seen_jobs.json`; an empty run sends no job message.
When Trackr supplies no closing date, openings older than 180 days are also
treated as unconfirmed, since an old careers URL can still return HTTP 200.

The reviewed 14-15 September burst shortlist is separate from routine alerts.
The `burst-summary` manual workflow mode sends one clickable Telegram message
from `burst_summary_2026-09-14.json`, then records `sent_at` so later dispatches
do not repeat it. Scheduled runs never send this retrospective summary.

Jobert stores the failure fingerprint in `api_health.json`, so it sends one alert
per distinct problem instead of repeating it every run. It sends a recovery
message when the API becomes usable again. The workflow commits this health state
even when the scraper fails. A Trackr failure pauses only Trackr alerts: the
direct sources below still run, and the workflow run is then marked as failed.

### Direct sources

Trackr lists roles late and misses some, so Jobert also goes to the source
(`sources.py`), every hour:

- **Employer job boards.** Every employer Trackr links to on Greenhouse, Lever,
  Ashby, SmartRecruiters, Workable, Oracle Recruiting or Workday is added to
  `sources_state.json` automatically, and Jobert reads that employer's board
  through its public JSON endpoint. A role shows up as soon as the employer
  posts it, whether or not Trackr ever lists it. Workday rate-limits hard, so
  it is best-effort: when it starts refusing, the rest of Workday waits for the
  next run.
- **Simplify's internship list.** The UK rows of SimplifyJobs'
  `listings.json`, which is updated daily.

Only UK, student (internship, placement, spring week and similar) and tech
roles are sent. A direct alert says where it was found. Every alert stores a
link key and a company-and-title key, so a role found by Trackr and directly is
sent once, whichever finds it first.

The first time a board is read, its open roles are a backlog, not news: roles
posted in the last 30 days go into one catch-up digest, older ones are marked as
seen, and only roles posted after that get individual alerts. Boards that return
404 for six runs in a row are switched off.

To add an employer Trackr doesn't cover, try its name on each job system:

```bash
python sources.py probe monzo synthesia          # show what exists
python sources.py probe monzo synthesia --add    # add the boards it finds
```

To see what a run would send without sending anything or changing state:

```bash
python scraper.py --dry-run
```

---

## Project Structure
```
.
├── backend/
│   ├── bot.py           # Telegram Onboarding Flow
│   ├── database.py      # Supabase & Storage interactions
│   ├── encryption.py    # Fernet encryption for secrets
│   ├── notion_api.py    # Notion KB creation & population
│   └── main.py          # FastAPI Orchestrator
├── schema.sql           # Database schema
├── scraper.py           # Scraper and Telegram alerts (GitHub Actions)
├── sources.py           # Direct sources: employer job boards and Simplify
├── sources_state.json   # Known boards and direct-source state
└── SPECIFICATION.md     # Technical roadmap
```
