# Content OS: LinkedIn Content Hub and Lead Generation

Content OS is a self-hosted workspace with two parts that share one login:

- **LinkedIn OS:** plan, generate (AI), review, approve, schedule and publish LinkedIn posts for several **personal profiles** and **company pages**.
- **Lead Generation:** find developer job postings in Germany, Austria and Switzerland, research the hiring company, and write **outreach email drafts in the language of the posting** that you review and send from your own Hostinger mailbox. The app never sends email by itself.

---

## Contents

1. [How the whole project works](#how-the-whole-project-works)
2. [Who sees what (shared and private)](#who-sees-what-shared-and-private)
3. [Tech stack and structure](#tech-stack-and-structure)
4. [Setup](#setup)
5. [Running locally](#running-locally)
6. [Environment variables](#environment-variables)
7. [Using LinkedIn OS](#using-linkedin-os)
8. [Using Lead Generation](#using-lead-generation)
9. [LinkedIn app setup](#linkedin-app-setup)
10. [Accounts and roles](#accounts-and-roles)
11. [Testing](#testing)
12. [Deployment](#deployment)
13. [Troubleshooting](#troubleshooting)
14. [Security](#security)

---

## How the whole project works

### LinkedIn OS (start to end)

```text
Create project -> configure prompts/sources/brand -> Generate (AI text + image)
   -> Review (edit / regenerate) -> Manager approves -> Publish now / Schedule / Recurring automation
```

1. A **project** is one LinkedIn profile or page with its own text prompt, image prompt, brand colors, research sources and schedule.
2. **Generate:** you give a topic, number of posts and language. OpenAI or Gemini writes the captions (optionally with web research limited to your sources) and creates images with your brand palette.
3. **Review:** edit text, regenerate text or image, copy or download. Any edit resets approval.
4. **Approve:** a manager approves. Then publish now, schedule, or let the recurring automation publish (the scheduler process does this).
5. **Connect LinkedIn** (optional): each user connects their own LinkedIn account to a project with OAuth or a pasted token. Tokens are stored encrypted.

### Lead Generation (start to end)

```text
Focus Areas -> Search (job sources + AI web search) -> Jobs saved (no duplicates)
   -> waiting list -> company research -> email draft in the posting language
   -> Outreach: review/edit -> "Move to Hostinger Drafts" -> you press Send in Hostinger -> Mark as sent
```

1. **Focus Areas** (Full Stack, Backend, Frontend, DevOps, Mobile/other) hold keywords, ignore words and countries (DE, AT, CH).
2. **Search** runs every enabled focus area on every source: Bundesagentur, Arbeitnow, EURES and the **AI web search** (the AI searches the live web: career pages, Personio, Join, Softgarden, Greenhouse, Lever, job boards). Indeed, StepStone and LinkedIn Jobs are not scraped. Search runs by hand (**Search new jobs**), on a timer (**run_scheduler**), or for one place only (**Search the web for a place**: country, optional city, optional focus area).
3. **Every posting found is saved** with company, title, description, link, location, date found, source and any contact in the posting. Duplicates (same posting, or same company and title and city) are skipped.
4. **Waiting list:** only a limited number of drafts (default 15) are open at once. The rest wait and are drafted automatically when a draft is moved to Hostinger or discarded.
5. **Company research:** the app finds the company website, reads homepage, Impressum, contact, about and career pages, extracts managing directors and addresses, and summarizes the company with AI.
6. **Email draft:** written in the language of the posting (German, English, French or Italian; German when unsure), formal tone, offering a **dedicated external developer instead of a full-time hire**. Text is checked for long dashes, markdown, emoji, placeholders, URLs and the right language.
7. **Outreach page:** review, edit, regenerate or discard a draft. Click **Move to Hostinger Drafts**: the email is saved into the Drafts folder of your connected Hostinger mailbox (IMAP), in the background, no new tab. Open Hostinger, check it, press Send yourself. Then use **Mark as sent** here (this also blocks new drafts to that company for 90 days).

### Email accuracy rules

- An address is used only if it appears in the job posting or on the company's own website. **Addresses are never guessed.**
- Priority: contact in the posting (text or image), then a personal address of a named person, then a general company address (with a warning). If none is found the draft has no recipient and says so.
- Images of postings (flyers, banners) are read with the AI vision model. An address counts only if it is also in the AI's transcription, and such drafts carry a warning to check the spelling.
- Names of decision makers must appear in the fetched page text.

### Anti-spam and waiting list rules

- One company has one open email at a time. After an email was marked as sent, that company gets no new automatic draft for 90 days.
- Order: jobs with a verified email first, then companies with a known address, then the rest, newest first.
- Jobs without a verified email are not drafted automatically (status "Researched", with a note). **Research + draft** writes one by hand, with a warning.
- Every job without a draft shows the reason in the Jobs list.
- Cold B2B email can need consent in some countries (for example the German UWG). That is why nothing is sent automatically. Use a separate mailbox or domain, an Impressum and an opt-out line in the signature.

---

## Who sees what (shared and private)

| Data | Visible to |
|---|---|
| Jobs, companies, contacts, focus areas, email drafts, Moved/Sent state | Everybody who logs in (shared) |
| Lead Settings (sender name, company, offer, rules) | Everybody (shared, saved for all) |
| The three built-in LinkedIn projects (FahrQube, Jurbyte, LunarisFlow) | Everybody |
| LinkedIn **connection** of a shared project | Only the user who connected it. Everybody connects their own. |
| Projects created by a user | That user (and managers) |
| **Hostinger mailbox** (address and password) | Only the user who connected it. The password is stored encrypted and never sent to the browser. |

- Two users who enter the **same Hostinger address** see the same Moved or not moved state for every draft. A user with a different address can move the same draft into their own mailbox.
- Connections stay saved in the database until the user disconnects, so logging in again keeps them connected.

---

## Tech stack and structure

| Part | Technology |
|---|---|
| Backend | Python 3.12+, Django 5.2, Django REST Framework, SQLite |
| Frontend | TypeScript, Vite (no framework) |
| AI | OpenAI (Responses API with web search, Images API), Google Gemini |
| LinkedIn | Official LinkedIn REST APIs and OAuth 2.0 |
| Mail | IMAP (save to Drafts) |
| Encryption | `cryptography` (Fernet) |

```text
backend/                  LinkedIn OS API
  models.py               Project, Draft, PageConnection (per user)
  services.py             AI providers, generation, images, access control, conn_for()
  views.py, pages.py      REST endpoints, publishing
  oauth.py, connections.py  LinkedIn OAuth, token connections, refresh
  cadence.py              Scheduling and recurring automation
  management/commands/run_scheduler.py   Publishing + lead search/waiting-list worker
leads/                    Lead Generation
  models.py               FocusArea, Company, Contact, JobPosting, OutreachEmail, SearchRun, LeadSettings, MailboxAccount
  sources.py              Bundesagentur, Arbeitnow, EURES and AI web search
  pipeline.py             Search runs, waiting list, per-job pipeline, automatic tick
  research.py             Website, Impressum and contact research
  emailgen.py, matching.py  Email writer (4 languages), title matching, language detection
  mailbox.py              Per-user Hostinger connection and IMAP "save to Drafts"
  llm.py, netutil.py      AI helpers, SSRF-safe fetching
  views.py, urls.py       REST endpoints under /api/leads/
  management/commands/leads_check.py   Test the job sources from this machine
config/                   Django settings and URLs
poster/                   LinkedIn client and encryption helpers
frontend/src/             app.ts (shell, LinkedIn OS), leads.ts (Lead Generation), style.css
data/images/              Generated images (git-ignored)
```

---

## Setup

Requirements: Python 3.12+, Node.js 20+, an OpenAI and/or Gemini key, optionally a LinkedIn developer app.

**Windows (PowerShell):**

```powershell
git clone https://github.com/manzoorlunaris/LinkedIn-Automation.git
cd LinkedIn-Automation
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

**macOS / Linux:**

```bash
git clone https://github.com/manzoorlunaris/LinkedIn-Automation.git
cd LinkedIn-Automation
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Then:

```bash
# generate the encryption key ONCE and paste it into FERNET_KEY in .env
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python manage.py migrate
python manage.py createsuperuser      # the first manager
cd frontend && npm install && cd ..
```

Never change `FERNET_KEY` after first use: stored tokens and mailbox passwords can no longer be read (users would just connect again).

## Running locally

Three terminals (virtual environment active for the Python ones):

| Terminal | Command | Purpose |
|---|---|---|
| 1 | `python manage.py runserver` | API on http://127.0.0.1:8000 |
| 2 | `cd frontend` then `npm run dev` | App on **http://localhost:5173** |
| 3 | `python manage.py run_scheduler` | Scheduled posts, automatic job search, waiting list (one instance only) |

Open **http://localhost:5173** (use `localhost`, not `127.0.0.1`, for the LinkedIn callback). Without the scheduler everything works by hand; only timers and automatic refilling of the waiting list stop.

## Environment variables

Put these in `.env` (see `.env.example`). Restart the backend after changes.

| Variable | Example | Purpose |
|---|---|---|
| `DJANGO_SECRET_KEY` | long random string | Django secret. Also used to encrypt mailbox passwords. Change it per deployment. |
| `DJANGO_DEBUG` | `1` | `1` locally, `0` in production |
| `FERNET_KEY` | generated | Encrypts LinkedIn tokens and client secrets |
| `OPENAI_API_KEY` | `sk-...` | OpenAI key (captions, images, lead research, AI web search) |
| `GEMINI_API_KEY` | `...` | Gemini key (optional) |
| `TEXT_PROVIDER` / `IMAGE_PROVIDER` | `auto` | `openai`, `gemini` or `auto` |
| `OPENAI_TEXT_MODEL` | `gpt-5.4` | OpenAI text model |
| `OPENAI_IMAGE_MODEL` | `auto` | `auto` = newest available image model |
| `GEMINI_TEXT_MODEL` / `GEMINI_IMAGE_MODEL` | see `.env.example` | Gemini models |
| `LINKEDIN_REDIRECT_URI` | `http://localhost:5173/api/linkedin/callback` | Must match every LinkedIn app |
| `LINKEDIN_VERSION`, `LINKEDIN_PERSONAL_SCOPES`, `LINKEDIN_COMPANY_SCOPES` | defaults | LinkedIn API settings |
| `LINKEDIN_CLIENT_ID` / `LINKEDIN_CLIENT_SECRET` | empty | Optional default app (normally entered per project in the UI) |
| `ALLOW_REGISTRATION`, `REGISTRATION_CODE` | `true`, code | Self sign-up and optional invite code |
| `LEADS_USER_AGENT` | empty | Optional User-Agent when reading company websites |
| `LEADS_IMAP_HOST`, `LEADS_IMAP_PORT` | `imap.hostinger.com`, `993` | Optional. Only if your mail host is not Hostinger |
| `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` | your domain | Production hosts (comma separated) |
| `COOKIE_PATH`, `SESSION_COOKIE_NAME`, `CSRF_COOKIE_NAME`, `BEHIND_HTTPS_PROXY` | see Deployment | Subpath and HTTPS proxy deployments |

The mailbox address and password are **not** in `.env`. Each user connects their own on the Outreach page.

---

## Using LinkedIn OS

1. Sign up (or sign in as the superuser). New users are editors, managers (staff) approve.
2. **+ New project:** Personal Profile or Company Page. Only the name is required.
3. **Configure:** Prompt Setup (text prompt, image prompt, topics), Sources (URLs limit web research), Brand Rules (palette, audience), Automation (interval, posting times, time zone, auto drafts).
4. **Generate** from Overview, then **Drafts**: edit, regenerate, **Send to review**.
5. A manager **approves**. Publish now, schedule, or let automation publish. You can also copy and post by hand.
6. **Connect LinkedIn** in the project Overview with your own account.

| Navigation item | Contains |
|---|---|
| Dashboard | LinkedIn Automation and Lead Generation summaries |
| LinkedIn OS | Projects, Drafts, Schedule, Assets |
| Lead Generation | Jobs, Companies, Outreach, Focus Areas, Lead Settings |
| User card (bottom left) | Sign out, Help and Instructions |

Refreshing the browser keeps you on the same page.

## Using Lead Generation

1. **Lead Settings > Sender:** sender name, company, role, offer text, optional phone, booking link and real proof points. Emails only use facts from here. Saved for all users.
2. **Lead Settings > Automatic search:** on/off, interval (hours), how many days back, AI web search on/off, automatic research and drafting, and the number of drafts open at once.
3. **Lead Settings > Status and searches:** AI model status, **Test job sources**, and the list of recent searches with details (for example "AI returned 8, kept 8").
4. **Focus Areas:** edit keywords, ignore words and countries.
5. **Jobs:** **Search new jobs** (all sources) or **Search the web for a place**. Filter, select several jobs and delete or skip them in bulk, or press **Research + draft** on one job. Jobs already emailed cannot be deleted.
6. **Companies:** research result, contacts, and all postings of a company.
7. **Outreach:**
   - **Connect to Hostinger** (top of the page): popup with your mailbox address and password. The app tests the login, then saves it encrypted. Click **Connected: address** to test or disconnect.
   - Each draft shows **Move to Hostinger Drafts**. After moving, it appears in the tab **Moved to Hostinger**, where you can still use Back to draft, Mark as sent or Discard.
   - Filters: with or without email address, group by company.
8. In Hostinger (webmail or your mail app) open Drafts, check the email and press Send.

**Job sources**

| Source | Covers | Notes |
|---|---|---|
| Bundesagentur für Arbeit API | Germany | Official, free. If it answers 403 from your network, test it from the server (`python manage.py leads_check`). |
| Arbeitnow API | Germany and DACH tech jobs | Free |
| EURES | Austria, Switzerland | Free, best effort |
| AI web search | DE, AT, CH, or one chosen city | Uses AI credits. A posting is kept only with a real URL from the search. |

## LinkedIn app setup

1. Create an app at https://www.linkedin.com/developers/.
2. Under **Auth**, add the redirect URL from `LINKEDIN_REDIRECT_URI` (shown in the connect form).
3. Request the products the account type needs:
   - **Personal profile:** *Sign In with LinkedIn using OpenID Connect* and *Share on LinkedIn* (`openid profile w_member_social`).
   - **Company page:** *Community Management API* (`w_organization_social`, `r_organization_admin`). The connecting member must be an Administrator or Content administrator of the page.
4. In Content OS, enter the app's Client ID and Client Secret in the project's connect form.

Until the Community Management API is approved, company pages show "permission pending". Drafting, approval, copying and downloading still work.

## Accounts and roles

| Role | How | Can |
|---|---|---|
| Editor | Self sign-up | Create projects, generate, edit, send to review, use Lead Generation |
| Manager | `python manage.py createsuperuser` (staff) | Everything above, plus approve drafts and delete shared projects |

On a public server set `REGISTRATION_CODE`, or `ALLOW_REGISTRATION=false`.

## Testing

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
cd frontend && npx tsc --noEmit && npm run build
```

Tests mock OpenAI, Gemini, LinkedIn, IMAP and all job sources, so no keys or network are needed. A regression test also checks that the malicious files described under Security can not return.

## Deployment

- Set `DJANGO_DEBUG=0`, a strong `DJANGO_SECRET_KEY`, and keep `FERNET_KEY` unchanged.
- Build the frontend with `npm run build` and serve `frontend/dist`. Proxy `/api` and `/images` to Django.
- Behind a subpath (for example `https://jurbyte.de/linkedIn/`): build with `VITE_BASE=/linkedIn/`, set `COOKIE_PATH=/linkedIn`, a unique `SESSION_COOKIE_NAME` and `CSRF_COOKIE_NAME`, and `BEHIND_HTTPS_PROXY=1`.
- Set `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` for your domain, and `LINKEDIN_REDIRECT_URI` to `https://<your-domain>/.../api/linkedin/callback`.
- Run **exactly one** `run_scheduler` process (system service).
- After every update: `python manage.py migrate`, rebuild the frontend, restart Django and the scheduler.
- Back up `db.sqlite3` and `data/images/`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Set OPENAI_API_KEY ...` (503) | Add the key to `.env`, restart `runserver` |
| Drafts page shows "Server error 500" after an update | Run `python manage.py migrate` |
| `AI is not configured` when searching the web | Set `OPENAI_API_KEY` in `.env` and restart |
| AI web search "kept 0" | Open Lead Settings > Status > Recent searches > Details to see the reason |
| Bundesagentur HTTP 403 | Your network blocks it. Test from the server. Other sources still work. |
| Mailbox: "login failed" | Check address and password. Try them in Hostinger webmail first. |
| Mailbox: "could not reach the mail server" | Check internet. Host is `imap.hostinger.com` port 993 unless you set `LEADS_IMAP_HOST`. |
| Mailbox shows disconnected after changing `DJANGO_SECRET_KEY` | Connect again (the saved password can not be decrypted) |
| `npm` cannot find `package.json` | Run npm commands inside `frontend/` |
| LinkedIn callback says "sign in first" | Open the app at `http://localhost:5173`, not `127.0.0.1` |
| Company page "permission pending" | Wait for Community Management API approval; publish manually meanwhile |

## Security

- Never commit `.env`, `db.sqlite3` or `data/` (they are git-ignored).
- LinkedIn tokens, client secrets and mailbox passwords are encrypted and never sent to the browser.
- Every user connects their own LinkedIn and mailbox. Nobody can use or see another user's.
- Company websites are fetched with SSRF protection and robots.txt is respected.
- AI keys stay in the backend `.env`.

## Security notice (supply chain cleanup)

An earlier commit titled "Support deployment under a URL subpath" also added hidden code: a script appended to `frontend/vite.config.ts`, a decoy `frontend/init` file, `node init &&` in the `dev` and `build` scripts, and a `.vscode` folder that ran obfuscated code when the folder was opened. It downloaded and ran remote code and used a committed `.env`. All of it has been removed, `.env` and `.vscode/` are git-ignored again, and a test guards against it.

If anyone ran `npm run dev`, `npm run build` or opened the project in VS Code with that code present, treat that computer and the server as compromised: rotate every key (OpenAI, Gemini, LinkedIn client secrets, Django secret, `FERNET_KEY` data), change passwords, and remove the old commit from the GitHub history.
