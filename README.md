# YoungMinds Skill Assessment Portal (Flask + SQLite)

A clone of https://youngminds-skilltest.lovable.app with extra features:

- **College name at registration** – pick from a list or type a new one ("Other"); new names are saved to the list.
- **Per-question timer** (30 s by default) – when it hits zero the question is submitted automatically.
  The timer is enforced on the server, so refreshing / closing the tab doesn't reset it.
- **Total time taken + secured marks** on the result page, with a full answer review (time spent per question).
- **24-hour gap** – after finishing an exam a student can take the next one only 24 hours later (live countdown shown).
- **Admin panel** (`/admin/login`, or the normal login box) – `admin@youngminds.in` / `admin@12345`
  - Analytics report: KPIs, exams per day, score distribution, exams & average score by domain, college-wise performance
  - **Top 10 students** ranked by a **Performance Score (0–100)** that combines all three factors (filter by domain):
    - Accuracy – 60 pts: percentage of correct answers
    - Marks – 20 pts: marks secured compared with the longest test (20 questions)
    - Speed – 20 pts: share of the allowed time saved, multiplied by accuracy (fast *and* correct)
    - Each student's best exam counts; ties → higher %, more marks, less time. Weights are in `app.py` (`WEIGHT_*`).
  - All students (with college, search + college filter, unlock 24-hour lock, delete), all exam results, college list management
  - **Date filter** (from/to + quick presets: today, yesterday, last 7/30 days, this month) – applies to analytics, Top 10, students, results
  - CSV exports of the filtered data: Top 10, students, results

## Branding & mobile
- Logo: `static/img/logo.png` (favicon: `static/img/favicon.png`), colours taken from the logo (blue `#324EA0`, green `#7DB029`).
- Fonts are bundled in `static/fonts/` (Oswald for headings/nav/buttons, Plus Jakarta Sans for body) – no internet needed.
- Fully responsive: hamburger menu on phones, stacked layouts, touch-friendly exam options, admin tables scroll sideways.

## Run

```bash
python -m venv venv
venv\Scripts\activate          # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
python app.py
```
Open http://127.0.0.1:5000

Locally, the SQLite database `youngminds.db` is created automatically on first run and seeded with
200 questions (13 domains, incl. IT and IoT) and a starter list of colleges.

## Deploying on Vercel (important)
Vercel's file system is **read-only**, so a SQLite file cannot save data there. The app therefore
uses **Postgres automatically whenever `DATABASE_URL` (or `POSTGRES_URL`) is set**:

1. Vercel → your project → **Storage** → **Create Database** → **Neon (Serverless Postgres)** → Free plan → **Connect** to this project.
   Vercel adds `DATABASE_URL` / `POSTGRES_URL` to the project's environment variables for you.
2. **Deployments** → ⋯ on the latest deployment → **Redeploy**.
3. Open the site – tables, the 200 questions and the college list are created automatically on first start.

Without a database the app still runs on Vercel but stores data in a temporary file that Vercel wipes,
and the admin dashboard shows a red warning. Locally (`python app.py`) it keeps using `youngminds.db`.

Optional environment variables: `YM_SECRET_KEY` (session secret – otherwise generated and stored in the
database), `YM_SECONDS_PER_QUESTION`, `YM_DB_PATH` (SQLite file location).

## Configuration
| What | Where |
|---|---|
| Seconds per question | `SECONDS_PER_QUESTION` in `app.py` (or env `YM_SECONDS_PER_QUESTION`) |
| Gap between exams | `COOLDOWN_HOURS` in `app.py` |
| Pass mark | `PASS_PERCENT` in `app.py` |
| Admin email / password | `ADMIN_EMAIL`, `ADMIN_PASSWORD_HASH` in `app.py` |
| Questions, domains, default colleges | `questions.py` (delete `youngminds.db` to re-seed) |

## Structure
```
app.py              Flask routes, exam engine, analytics
questions.py        Question bank + domains + default colleges
templates/          Jinja HTML pages
static/css/style.css
static/js/main.js   toasts, countdowns
static/js/exam.js   exam runner (timers, palette, auto-submit)
static/js/admin.js  tabs, filters, charts
static/js/chart.umd.min.js  Chart.js (bundled, works offline)
static/img/          logo + favicon
static/fonts/        Oswald + Plus Jakarta Sans
```
