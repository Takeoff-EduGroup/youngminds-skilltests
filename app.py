"""
YoungMinds Skill Assessment Portal
Flask back end (SQLite locally, Postgres when DATABASE_URL is set e.g. on Vercel),
HTML/CSS/JS front end.

Run:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000

Admin login:  admin@youngminds.in / admin@12345   (URL: /admin/login)
"""
import csv
import io
import json
import os
import random
import secrets
import sqlite3
import stat
import time
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from questions import DEFAULT_COLLEGES, DOMAINS, QUESTIONS

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("YM_DB_PATH", os.path.join(BASE_DIR, "youngminds.db"))

ADMIN_EMAIL = "admin@youngminds.in"
ADMIN_PASSWORD_HASH = generate_password_hash("admin@12345")

SECONDS_PER_QUESTION = int(os.environ.get("YM_SECONDS_PER_QUESTION", 30))  # per-question timer
GRACE_SECONDS = 3            # network grace for a submit at the very last second
COOLDOWN_HOURS = 24          # gap between two exams for the same student
PASS_PERCENT = 60

# ---- Top-10 ranking: Performance Score (0-100) ----------------------------------
#   Accuracy  60 pts : percentage of correct answers          -> 60 * score / total
#   Marks     20 pts : marks secured vs the longest test       -> 20 * score / MAX_TOTAL
#   Speed     20 pts : time saved, earned only for correct answers
#                      -> 20 * (1 - time_taken / time_allowed) * (score / total)
# Ties: higher %, then higher marks, then less time, then who finished first.
WEIGHT_ACCURACY, WEIGHT_MARKS, WEIGHT_SPEED = 60, 20, 20
MAX_TOTAL = max(len(v) for v in QUESTIONS.values())


def performance(score, total, time_taken, seconds_per_question):
    """Python version of the SQL formula (used on the result page)."""
    if not total:
        return {"accuracy": 0, "marks": 0, "speed": 0, "total": 0}
    allowed = total * seconds_per_question
    speed_ratio = min(1.0, max(0.0, 1 - (time_taken or 0) / allowed)) if allowed else 0
    acc = WEIGHT_ACCURACY * score / total
    marks = WEIGHT_MARKS * score / MAX_TOTAL
    speed = WEIGHT_SPEED * speed_ratio * score / total
    return {"accuracy": round(acc, 1), "marks": round(marks, 1), "speed": round(speed, 1),
            "total": round(acc + marks + speed, 1)}

BRANCHES = ["CSE", "IT", "IoT", "AI & ML / AI & DS", "ECE", "EEE", "MECH", "CIVIL",
            "B.Sc", "B.Com", "BCA", "BBA", "MCA", "Other"]
YEARS = ["1st Year", "2nd Year", "3rd Year", "4th Year", "Graduated", "Post Graduate"]

try:
    from zoneinfo import ZoneInfo
    IST = ZoneInfo("Asia/Kolkata")
except Exception:  # tzdata missing (e.g. some Windows installs)
    IST = timezone(timedelta(hours=5, minutes=30))


# --------------------------------------------------------------------------
# Database: Postgres when DATABASE_URL / POSTGRES_URL is set (e.g. Vercel + Neon),
# otherwise a local SQLite file. The rest of the app uses the same API for both.
# --------------------------------------------------------------------------
DATABASE_URL = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or "").strip()
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
IS_PG = DATABASE_URL.startswith("postgresql")
ON_VERCEL = bool(os.environ.get("VERCEL"))
TEMP_STORAGE = False          # True when we had to fall back to a temporary SQLite file

if IS_PG:
    import psycopg
    DB_ERRORS = (sqlite3.Error, psycopg.Error)
else:
    DB_ERRORS = (sqlite3.Error,)
    if not os.environ.get("YM_DB_PATH") and (ON_VERCEL or not os.access(BASE_DIR, os.W_OK)):
        # Read-only server (Vercel, AWS Lambda...): only the temp folder is writable, and it is wiped
        # regularly. The app keeps working, but data is NOT permanent -> connect Postgres instead.
        import tempfile
        DB_PATH = os.path.join(tempfile.gettempdir(), "youngminds.db")
        TEMP_STORAGE = True

# SQL that differs between the two databases
CLAMP01 = "GREATEST(0.0, LEAST(1.0, {}))" if IS_PG else "MAX(0.0, MIN(1.0, {}))"


class Row:
    """Row usable as row[0], row['name'], dict(row) and row.name in Jinja (like sqlite3.Row)."""
    __slots__ = ("_cols", "_vals", "_map")

    def __init__(self, cols, vals):
        self._cols, self._vals = cols, vals
        self._map = dict(zip(cols, vals))

    def __getitem__(self, key):
        return self._vals[key] if isinstance(key, int) else self._map[key]

    def keys(self):
        return list(self._cols)

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)


class PGConnection:
    """Thin wrapper so Postgres accepts the same '?' style SQL used for SQLite."""

    def __init__(self, url):
        from decimal import Decimal

        def row_factory(cursor):
            cols = [c.name for c in cursor.description] if cursor.description else []
            return lambda values: Row(cols, [float(v) if isinstance(v, Decimal) else v for v in values])

        # prepare_threshold=None keeps it compatible with connection poolers (Neon / PgBouncer)
        self.conn = psycopg.connect(url, row_factory=row_factory, prepare_threshold=None,
                                    connect_timeout=15)

    @staticmethod
    def _sql(sql):
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql, params=()):
        return self.conn.execute(self._sql(sql), params)

    def executemany(self, sql, seq):
        with self.conn.cursor() as cur:
            cur.executemany(self._sql(sql), seq)

    def executescript(self, sql):
        self.conn.execute(sql)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def connect_db():
    if IS_PG:
        return PGConnection(DATABASE_URL)
    conn = sqlite3.connect(DB_PATH, timeout=15)   # wait up to 15 s if the file is busy
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def insert_returning_id(db, sql, params):
    if IS_PG:
        return db.execute(sql + " RETURNING id", params).fetchone()[0]
    return db.execute(sql, params).lastrowid


app = Flask(__name__)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)

DOMAIN_MAP = {d["slug"]: d for d in DOMAINS}

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS colleges (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS students (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE COLLATE NOCASE,
    phone           TEXT NOT NULL,
    college         TEXT NOT NULL,
    branch          TEXT NOT NULL,
    year            TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    created_at      REAL NOT NULL,
    lock_cleared_at REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS questions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    domain        TEXT NOT NULL,
    text          TEXT NOT NULL,
    options       TEXT NOT NULL,      -- JSON list of 4 strings
    correct_index INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_questions_domain ON questions(domain);
CREATE TABLE IF NOT EXISTS attempts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id          INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    domain              TEXT NOT NULL,
    question_ids        TEXT NOT NULL,   -- JSON list, order shown to the student
    total               INTEGER NOT NULL,
    seconds_per_question INTEGER NOT NULL,
    current_index       INTEGER NOT NULL DEFAULT 0,
    question_started_at REAL NOT NULL,
    started_at          REAL NOT NULL,
    completed_at        REAL,
    score               INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL DEFAULT 'in_progress'
);
CREATE INDEX IF NOT EXISTS idx_attempts_student ON attempts(student_id);
CREATE TABLE IF NOT EXISTS attempt_answers (
    attempt_id  INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    q_index     INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    selected    INTEGER,            -- NULL = skipped / timed out
    is_correct  INTEGER NOT NULL DEFAULT 0,
    time_spent  REAL NOT NULL,
    timed_out   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (attempt_id, q_index)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS colleges (
    id    SERIAL PRIMARY KEY,
    name  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_colleges_name ON colleges (lower(name));
CREATE TABLE IF NOT EXISTS students (
    id              SERIAL PRIMARY KEY,
    name            TEXT NOT NULL,
    email           TEXT NOT NULL UNIQUE,
    phone           TEXT NOT NULL,
    college         TEXT NOT NULL,
    branch          TEXT NOT NULL,
    year            TEXT NOT NULL,
    password_hash   TEXT NOT NULL,
    created_at      DOUBLE PRECISION NOT NULL,
    lock_cleared_at DOUBLE PRECISION NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS questions (
    id            SERIAL PRIMARY KEY,
    domain        TEXT NOT NULL,
    text          TEXT NOT NULL,
    options       TEXT NOT NULL,
    correct_index INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_questions_domain ON questions(domain);
CREATE TABLE IF NOT EXISTS attempts (
    id                   SERIAL PRIMARY KEY,
    student_id           INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    domain               TEXT NOT NULL,
    question_ids         TEXT NOT NULL,
    total                INTEGER NOT NULL,
    seconds_per_question INTEGER NOT NULL,
    current_index        INTEGER NOT NULL DEFAULT 0,
    question_started_at  DOUBLE PRECISION NOT NULL,
    started_at           DOUBLE PRECISION NOT NULL,
    completed_at         DOUBLE PRECISION,
    score                INTEGER NOT NULL DEFAULT 0,
    status               TEXT NOT NULL DEFAULT 'in_progress'
);
CREATE INDEX IF NOT EXISTS idx_attempts_student ON attempts(student_id);
CREATE TABLE IF NOT EXISTS attempt_answers (
    attempt_id  INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    q_index     INTEGER NOT NULL,
    question_id INTEGER NOT NULL,
    selected    INTEGER,
    is_correct  INTEGER NOT NULL DEFAULT 0,
    time_spent  DOUBLE PRECISION NOT NULL,
    timed_out   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (attempt_id, q_index)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def get_db():
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def seed_questions(conn, only_missing=False):
    """Seed the question bank. With only_missing=True, only domains that have no
    questions yet are added (so new domains appear in an existing database)."""
    have = {r[0] for r in conn.execute("SELECT DISTINCT domain FROM questions")}
    if not only_missing:
        conn.execute("DELETE FROM questions")
        have = set()
    rows = []
    for slug, items in QUESTIONS.items():
        if slug in have:
            continue
        for i, (text, correct, wrong) in enumerate(items):
            opts = [correct] + list(wrong)
            random.Random(f"{slug}-{i}").shuffle(opts)   # deterministic shuffle
            rows.append((slug, text, json.dumps(opts), opts.index(correct)))
    if rows:
        conn.executemany("INSERT INTO questions(domain, text, options, correct_index) VALUES (?,?,?,?)", rows)


def _make_writable(path):
    """Clear the read-only flag on a file (common after unzipping / copying on Windows)."""
    if os.path.exists(path) and not os.access(path, os.W_OK):
        try:
            os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE | stat.S_IWUSR)
            print(f"[YoungMinds] Removed read-only flag from {path}")
        except OSError as exc:
            print(f"[YoungMinds] Could not remove read-only flag from {path}: {exc}")


def check_db_writable():
    """Fix what we can and return a list of problems that stop the app saving data."""
    if IS_PG:
        return []
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)
    for suffix in ("", "-journal", "-wal", "-shm"):
        _make_writable(DB_PATH + suffix)
    problems = []
    if not os.access(folder, os.W_OK):
        problems.append(f"The folder '{folder}' is read-only. SQLite needs to create a temporary "
                        f"file next to the database, so the whole folder must be writable.")
    if os.path.exists(DB_PATH) and not os.access(DB_PATH, os.W_OK):
        problems.append(f"The file '{DB_PATH}' is read-only.")
    if not problems:   # final proof: try a real write
        try:
            conn = sqlite3.connect(DB_PATH, timeout=5)
            conn.execute("CREATE TABLE IF NOT EXISTS _write_check (x INTEGER)")
            conn.execute("DROP TABLE _write_check")
            conn.commit()
            conn.close()
        except sqlite3.OperationalError as exc:
            problems.append(f"SQLite cannot write to '{DB_PATH}': {exc}")
    return problems


def db_error_message(action, exc):
    text = str(exc).lower()
    if "readonly" in text or "read-only" in text:
        if ON_VERCEL:
            return (f"Could not {action}: Vercel's file system is read-only. Connect a Postgres "
                    f"database in Vercel (Storage → Neon) so DATABASE_URL is set, then redeploy.")
        return (f"Could not {action}: the database file is read-only. Fix: stop the app, right-click "
                f"youngminds.db → Properties → untick 'Read-only' → OK (do the same for the project "
                f"folder if needed), keep the project outside OneDrive / Program Files, then restart "
                f"with 'python app.py'. Database location: {DB_PATH}")
    if "locked" in text:
        return (f"Could not {action}: the database is locked by another program. Close youngminds.db "
                f"in DB Browser for SQLite (or click 'Write Changes' / 'Close Database') and try again.")
    return f"Could not {action}: {exc}"


DB_PROBLEMS = []


def load_secret_key(conn):
    """Secret for login sessions. Kept in the database so every server instance shares it
    (no .secret_key file needed - Vercel cannot write files)."""
    env = os.environ.get("YM_SECRET_KEY")
    if env:
        return env
    row = conn.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()
    if row:
        return row[0]
    legacy = os.path.join(BASE_DIR, ".secret_key")          # keep old logins valid when upgrading
    value = open(legacy).read().strip() if os.path.exists(legacy) else secrets.token_hex(32)
    conn.execute("INSERT INTO settings(key, value) VALUES ('secret_key', ?) ON CONFLICT DO NOTHING", (value,))
    conn.commit()
    return conn.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()[0]


def init_db():
    DB_PROBLEMS[:] = check_db_writable()
    if DB_PROBLEMS:
        print("\n" + "!" * 78 + "\n[YoungMinds] WARNING – the app cannot save data:")
        for p_ in DB_PROBLEMS:
            print("  - " + p_)
        print("  Fix on Windows: right-click the file/folder → Properties → untick 'Read-only' → OK,\n"
              "  or move the project to a normal folder such as C:\\Projects\\youngminds.\n" + "!" * 78 + "\n")
    if TEMP_STORAGE:
        print("[YoungMinds] WARNING: using temporary storage " + DB_PATH +
              " - data will be lost. Set DATABASE_URL to a Postgres database.")
    conn = connect_db()
    try:
        conn.executescript(SCHEMA_PG if IS_PG else SCHEMA_SQLITE)
        conn.commit()
        seed_questions(conn, only_missing=True)
        if conn.execute("SELECT COUNT(*) FROM colleges").fetchone()[0] == 0:
            conn.executemany("INSERT INTO colleges(name) VALUES (?) ON CONFLICT DO NOTHING",
                             [(c,) for c in DEFAULT_COLLEGES])
        conn.commit()
        app.config["SECRET_KEY"] = load_secret_key(conn)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------
def fmt_ts(ts, fmt="%d %b %Y, %I:%M %p"):
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, IST).strftime(fmt)


def fmt_duration(seconds):
    if seconds is None:
        return "—"
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s"


app.jinja_env.filters["ts"] = fmt_ts
app.jinja_env.filters["dur"] = fmt_duration


@app.context_processor
def inject_globals():
    return {"current_year": datetime.now(IST).year, "domain_map": DOMAIN_MAP,
            "pass_percent": PASS_PERCENT, "w_acc": WEIGHT_ACCURACY, "w_marks": WEIGHT_MARKS,
            "w_speed": WEIGHT_SPEED, "max_total": MAX_TOTAL}


# --------------------------------------------------------------------------
# Auth decorators
# --------------------------------------------------------------------------
def student_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("student_id"):
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.path))
        student = get_db().execute("SELECT * FROM students WHERE id=?",
                                   (session["student_id"],)).fetchone()
        if student is None:
            session.clear()
            return redirect(url_for("login"))
        g.student = student
        return view(*args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------
# Exam engine (server is the source of truth for every timer)
# --------------------------------------------------------------------------
def finalize_attempt(db, attempt_id, completed_at):
    score = db.execute("SELECT COALESCE(SUM(is_correct),0) FROM attempt_answers WHERE attempt_id=?",
                       (attempt_id,)).fetchone()[0]
    db.execute("UPDATE attempts SET status='completed', completed_at=?, score=? WHERE id=?",
               (completed_at, score, attempt_id))


def sync_attempt(db, attempt_id):
    """Auto-advance any questions whose timer has run out. Returns the fresh row."""
    att = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if att is None or att["status"] != "in_progress":
        return att
    now = time.time()
    limit = att["seconds_per_question"]
    idx, q_start = att["current_index"], att["question_started_at"]
    qids = json.loads(att["question_ids"])
    changed = False
    while idx < att["total"] and now > q_start + limit + GRACE_SECONDS:
        db.execute("INSERT INTO attempt_answers(attempt_id,q_index,question_id,selected,"
                   "is_correct,time_spent,timed_out) VALUES (?,?,?,NULL,0,?,1) ON CONFLICT DO NOTHING",
                   (attempt_id, idx, qids[idx], limit))
        idx += 1
        q_start += limit
        changed = True
    if changed:
        db.execute("UPDATE attempts SET current_index=?, question_started_at=? WHERE id=?",
                   (idx, q_start, attempt_id))
        if idx >= att["total"]:
            finalize_attempt(db, attempt_id, q_start)
        db.commit()
        att = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    return att


def eligibility(db, student):
    """Returns dict(can_start, in_progress_id, next_allowed_ts, last_ts)."""
    rows = db.execute("SELECT id FROM attempts WHERE student_id=? AND status='in_progress'",
                      (student["id"],)).fetchall()
    for r in rows:
        sync_attempt(db, r["id"])
    active = db.execute("SELECT id FROM attempts WHERE student_id=? AND status='in_progress' "
                        "ORDER BY id DESC LIMIT 1", (student["id"],)).fetchone()
    if active:
        return {"can_start": False, "in_progress_id": active["id"], "next_allowed_ts": None}
    last = db.execute("SELECT MAX(completed_at) FROM attempts WHERE student_id=? AND status='completed' "
                      "AND started_at > ?", (student["id"], student["lock_cleared_at"])).fetchone()[0]
    if last:
        next_allowed = last + COOLDOWN_HOURS * 3600
        if time.time() < next_allowed:
            return {"can_start": False, "in_progress_id": None, "next_allowed_ts": next_allowed}
    return {"can_start": True, "in_progress_id": None, "next_allowed_ts": None}


def attempt_owned(attempt_id):
    att = get_db().execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if att is None or att["student_id"] != g.student["id"]:
        abort(404)
    return att


def attempt_state(db, att):
    att = sync_attempt(db, att["id"])
    if att["status"] != "in_progress":
        return {"status": "completed", "redirect": url_for("result", attempt_id=att["id"])}
    qids = json.loads(att["question_ids"])
    q = db.execute("SELECT * FROM questions WHERE id=?", (qids[att["current_index"]],)).fetchone()
    now = time.time()
    answered = db.execute("SELECT q_index, selected FROM attempt_answers WHERE attempt_id=?",
                          (att["id"],)).fetchall()
    marks = ["pending"] * att["total"]
    for a in answered:
        marks[a["q_index"]] = "answered" if a["selected"] is not None else "skipped"
    marks[att["current_index"]] = "current"
    return {
        "status": "in_progress",
        "index": att["current_index"],
        "total": att["total"],
        "question": {"text": q["text"], "options": json.loads(q["options"])},
        "remaining": max(0.0, att["question_started_at"] + att["seconds_per_question"] - now),
        "per_question": att["seconds_per_question"],
        "elapsed": now - att["started_at"],
        "marks": marks,
    }


# --------------------------------------------------------------------------
# Public pages
# --------------------------------------------------------------------------
@app.route("/")
def index():
    db = get_db()
    counts = {r["domain"]: r["n"] for r in
              db.execute("SELECT domain, COUNT(*) n FROM questions GROUP BY domain")}
    return render_template("index.html", domains=DOMAINS, counts=counts)


@app.route("/culture")
def culture():
    return render_template("culture.html")


@app.route("/commitment")
def commitment():
    return render_template("commitment.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    db = get_db()
    colleges = [r["name"] for r in db.execute("SELECT name FROM colleges ORDER BY name")]
    form = request.form
    if request.method == "POST":
        name = form.get("name", "").strip()
        email = form.get("email", "").strip().lower()
        phone = form.get("phone", "").strip()
        college = form.get("college", "").strip()
        if college == "__other__":
            college = form.get("college_other", "").strip()
        branch = form.get("branch", "").strip()
        year = form.get("year", "").strip()
        pw, pw2 = form.get("password", ""), form.get("confirm_password", "")

        errors = []
        if len(name) < 3:
            errors.append("Please enter your full name.")
        if "@" not in email or "." not in email.split("@")[-1]:
            errors.append("Please enter a valid email address.")
        if not (phone.isdigit() and len(phone) == 10):
            errors.append("Mobile number must be 10 digits.")
        if len(college) < 3:
            errors.append("Please select or enter your college name.")
        if branch not in BRANCHES:
            errors.append("Please select your branch / course.")
        if year not in YEARS:
            errors.append("Please select your year of study.")
        if len(pw) < 6:
            errors.append("Password must be at least 6 characters.")
        if pw != pw2:
            errors.append("Passwords do not match.")
        if email and db.execute("SELECT 1 FROM students WHERE email=?", (email,)).fetchone():
            errors.append("An account with this email already exists. Please log in.")

        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("register.html", colleges=colleges, branches=BRANCHES,
                                   years=YEARS, form=form)

        # Remember new colleges so the next student can pick them from the list.
        db.execute("INSERT INTO colleges(name) VALUES (?) ON CONFLICT DO NOTHING", (college,))
        new_id = insert_returning_id(
            db, "INSERT INTO students(name,email,phone,college,branch,year,password_hash,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
            (name, email, phone, college, branch, year, generate_password_hash(pw), time.time()))
        db.commit()
        session.clear()
        session["student_id"] = new_id
        flash(f"Welcome, {name}! Your account has been created.", "success")
        return redirect(url_for("dashboard"))
    return render_template("register.html", colleges=colleges, branches=BRANCHES, years=YEARS, form={})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if email == ADMIN_EMAIL and check_password_hash(ADMIN_PASSWORD_HASH, pw):
            session.clear()
            session["is_admin"] = True
            return redirect(url_for("admin_dashboard"))
        st = get_db().execute("SELECT * FROM students WHERE email=?", (email,)).fetchone()
        if st and check_password_hash(st["password_hash"], pw):
            session.clear()
            session["student_id"] = st["id"]
            nxt = request.args.get("next")
            if nxt and nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("dashboard"))
        flash("Invalid email or password.", "error")
        return redirect(request.referrer or url_for("login"))
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


# --------------------------------------------------------------------------
# Student area
# --------------------------------------------------------------------------
@app.route("/dashboard")
@student_required
def dashboard():
    db = get_db()
    elig = eligibility(db, g.student)
    history = db.execute(
        "SELECT * FROM attempts WHERE student_id=? AND status='completed' ORDER BY started_at DESC",
        (g.student["id"],)).fetchall()
    counts = {r["domain"]: r["n"] for r in
              db.execute("SELECT domain, COUNT(*) n FROM questions GROUP BY domain")}
    return render_template("dashboard.html", student=g.student, elig=elig, history=history,
                           domains=DOMAINS, counts=counts, spq=SECONDS_PER_QUESTION,
                           cooldown=COOLDOWN_HOURS)


@app.route("/exam/start/<slug>", methods=["POST"])
@student_required
def start_exam(slug):
    if slug not in DOMAIN_MAP:
        abort(404)
    db = get_db()
    elig = eligibility(db, g.student)
    if elig["in_progress_id"]:
        flash("You already have an exam in progress. Resuming it.", "warning")
        return redirect(url_for("exam", attempt_id=elig["in_progress_id"]))
    if not elig["can_start"]:
        flash(f"You can take your next exam after {fmt_ts(elig['next_allowed_ts'])} "
              f"(24-hour gap between exams).", "warning")
        return redirect(url_for("dashboard"))
    qids = [r["id"] for r in db.execute("SELECT id FROM questions WHERE domain=?", (slug,))]
    if not qids:
        flash("No questions available for this test yet.", "error")
        return redirect(url_for("dashboard"))
    random.shuffle(qids)
    now = time.time()
    new_id = insert_returning_id(
        db, "INSERT INTO attempts(student_id,domain,question_ids,total,seconds_per_question,"
            "current_index,question_started_at,started_at) VALUES (?,?,?,?,?,0,?,?)",
        (g.student["id"], slug, json.dumps(qids), len(qids), SECONDS_PER_QUESTION, now, now))
    db.commit()
    return redirect(url_for("exam", attempt_id=new_id))


@app.route("/exam/<int:attempt_id>")
@student_required
def exam(attempt_id):
    att = attempt_owned(attempt_id)
    att = sync_attempt(get_db(), att["id"])
    if att["status"] != "in_progress":
        return redirect(url_for("result", attempt_id=attempt_id))
    return render_template("exam.html", att=att, domain=DOMAIN_MAP[att["domain"]])


@app.route("/api/attempt/<int:attempt_id>/state")
@student_required
def api_state(attempt_id):
    att = attempt_owned(attempt_id)
    return jsonify(attempt_state(get_db(), att))


@app.route("/api/attempt/<int:attempt_id>/answer", methods=["POST"])
@student_required
def api_answer(attempt_id):
    db = get_db()
    att = attempt_owned(attempt_id)
    att = sync_attempt(db, att["id"])
    data = request.get_json(silent=True) or {}
    if att["status"] == "in_progress" and data.get("q_index") == att["current_index"]:
        selected = data.get("selected")
        qids = json.loads(att["question_ids"])
        q = db.execute("SELECT correct_index, options FROM questions WHERE id=?",
                       (qids[att["current_index"]],)).fetchone()
        n_opts = len(json.loads(q["options"]))
        if not isinstance(selected, int) or isinstance(selected, bool) or not 0 <= selected < n_opts:
            selected = None
        now = time.time()
        spent = min(now - att["question_started_at"], att["seconds_per_question"])
        db.execute("INSERT INTO attempt_answers(attempt_id,q_index,question_id,selected,"
                   "is_correct,time_spent,timed_out) VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                   (att["id"], att["current_index"], qids[att["current_index"]], selected,
                    int(selected is not None and selected == q["correct_index"]), spent,
                    int(bool(data.get("timed_out")))))
        nxt = att["current_index"] + 1
        db.execute("UPDATE attempts SET current_index=?, question_started_at=? WHERE id=?",
                   (nxt, now, att["id"]))
        if nxt >= att["total"]:
            finalize_attempt(db, att["id"], now)
        db.commit()
        att = db.execute("SELECT * FROM attempts WHERE id=?", (att["id"],)).fetchone()
    return jsonify(attempt_state(db, att))


def build_result(db, att):
    rows = db.execute(
        "SELECT a.*, q.text, q.options, q.correct_index FROM attempt_answers a "
        "JOIN questions q ON q.id=a.question_id WHERE a.attempt_id=? ORDER BY a.q_index",
        (att["id"],)).fetchall()
    review = []
    for r in rows:
        opts = json.loads(r["options"])
        review.append({
            "n": r["q_index"] + 1, "text": r["text"], "options": opts,
            "selected": r["selected"], "correct": r["correct_index"],
            "is_correct": bool(r["is_correct"]), "time_spent": r["time_spent"],
            "timed_out": bool(r["timed_out"]),
        })
    answered = sum(1 for r in review if r["selected"] is not None)
    pct = round(100.0 * att["score"] / att["total"], 1) if att["total"] else 0
    return {
        "review": review, "answered": answered, "pct": pct,
        "wrong": answered - att["score"], "unanswered": att["total"] - answered,
        "time_taken": (att["completed_at"] or att["started_at"]) - att["started_at"],
        "passed": pct >= PASS_PERCENT,
        "perf": performance(att["score"], att["total"],
                            (att["completed_at"] or att["started_at"]) - att["started_at"],
                            att["seconds_per_question"]),
    }


@app.route("/result/<int:attempt_id>")
@student_required
def result(attempt_id):
    db = get_db()
    att = sync_attempt(db, attempt_owned(attempt_id)["id"])
    if att["status"] != "completed":
        return redirect(url_for("exam", attempt_id=attempt_id))
    res = build_result(db, att)
    next_allowed = att["completed_at"] + COOLDOWN_HOURS * 3600
    return render_template("result.html", att=att, res=res, domain=DOMAIN_MAP[att["domain"]],
                           student=g.student, next_allowed=next_allowed)


# --------------------------------------------------------------------------
# Admin area
# --------------------------------------------------------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        pw = request.form.get("password", "")
        if email == ADMIN_EMAIL and check_password_hash(ADMIN_PASSWORD_HASH, pw):
            session.clear()
            session["is_admin"] = True
            return redirect(url_for("admin_dashboard"))
        flash("Invalid admin credentials.", "error")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


_SPEED = CLAMP01.format("1.0 - (a.completed_at - a.started_at) / (a.total * a.seconds_per_question)")


def _r1(expr):
    """ROUND(expr, 1) that works on both SQLite and Postgres."""
    return f"ROUND(CAST({expr} AS NUMERIC), 1)"


ATTEMPT_ROWS_SQL = f"""
SELECT a.id, a.domain, a.score, a.total, a.started_at, a.completed_at,
       a.seconds_per_question AS spq,
       (a.completed_at - a.started_at) AS time_taken,
       {_r1("100.0 * a.score / a.total")} AS pct,
       {_r1(f"{WEIGHT_ACCURACY} * 1.0 * a.score / a.total")} AS acc_pts,
       {_r1(f"{WEIGHT_MARKS} * 1.0 * a.score / {MAX_TOTAL}")} AS marks_pts,
       {_r1(f"{WEIGHT_SPEED} * {_SPEED} * a.score / a.total")} AS speed_pts,
       {_r1(f"{WEIGHT_ACCURACY} * 1.0 * a.score / a.total + {WEIGHT_MARKS} * 1.0 * a.score / {MAX_TOTAL}"
            f" + {WEIGHT_SPEED} * {_SPEED} * a.score / a.total")} AS perf,
       s.id AS student_id, s.name, s.email, s.phone, s.college, s.branch, s.year
FROM attempts a JOIN students s ON s.id = a.student_id
WHERE a.status = 'completed'
"""

RANK_ORDER = "perf DESC, pct DESC, score DESC, time_taken ASC, completed_at ASC"


def _parse_day(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=IST)
    except (TypeError, ValueError):
        return None


def date_range():
    """Read ?from=YYYY-MM-DD&to=YYYY-MM-DD (IST, both inclusive) from the request."""
    d_from, d_to = _parse_day(request.args.get("from")), _parse_day(request.args.get("to"))
    if d_from and d_to and d_from > d_to:
        d_from, d_to = d_to, d_from
    rng = {"active": bool(d_from or d_to),
           "from": d_from.strftime("%Y-%m-%d") if d_from else "",
           "to": d_to.strftime("%Y-%m-%d") if d_to else "",
           "start": d_from.timestamp() if d_from else None,
           "end": (d_to + timedelta(days=1)).timestamp() if d_to else None}
    if d_from and d_to:
        rng["label"] = (d_from.strftime("%d %b %Y") if d_from == d_to else
                        f"{d_from.strftime('%d %b %Y')} – {d_to.strftime('%d %b %Y')}")
    elif d_from:
        rng["label"] = f"From {d_from.strftime('%d %b %Y')}"
    elif d_to:
        rng["label"] = f"Up to {d_to.strftime('%d %b %Y')}"
    else:
        rng["label"] = "All time"
    return rng


def ts_clause(column, rng):
    """SQL condition limiting `column` to the range. Values are floats we computed, not user text."""
    parts = []
    if rng and rng["start"] is not None:
        parts.append(f"{column} >= {rng['start']:.3f}")
    if rng and rng["end"] is not None:
        parts.append(f"{column} < {rng['end']:.3f}")
    return (" AND " + " AND ".join(parts)) if parts else ""


def attempts_sql(rng=None):
    return ATTEMPT_ROWS_SQL + ts_clause("a.completed_at", rng)


def top_students(db, limit=10, domain=None, rng=None):
    """Each student's best attempt by Performance Score, then ranked by the same rule."""
    where = "AND a.domain = ?" if domain else ""
    params = (domain, limit) if domain else (limit,)
    return db.execute(f"""
        WITH ranked AS (
            SELECT t.*, ROW_NUMBER() OVER (
                PARTITION BY t.student_id ORDER BY t.perf DESC, t.pct DESC, t.score DESC, t.time_taken ASC, t.completed_at ASC) rn,
                COUNT(*) OVER (PARTITION BY t.student_id) AS attempts
            FROM ({attempts_sql(rng)} {where}) t
        )
        SELECT * FROM ranked WHERE rn = 1
        ORDER BY {RANK_ORDER} LIMIT ?""", params).fetchall()


def analytics(db, rng):
    now = time.time()
    att_sql = attempts_sql(rng)
    today_start = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    kp = db.execute(f"""SELECT COUNT(*) n, AVG(pct) avg_pct, AVG(time_taken) avg_time,
                         SUM(CASE WHEN pct >= {PASS_PERCENT} THEN 1 ELSE 0 END) passed,
                         COUNT(DISTINCT student_id) tested, COUNT(DISTINCT college) tested_colleges
                         FROM ({att_sql}) t""").fetchone()
    kpis = {
        "students": db.execute("SELECT COUNT(*) FROM students s WHERE 1=1" +
                               ts_clause("s.created_at", rng)).fetchone()[0],
        "tested": kp["tested"] or 0,
        "colleges": kp["tested_colleges"] or 0,
        "attempts": kp["n"] or 0,
        "avg_pct": round(kp["avg_pct"] or 0, 1),
        "pass_rate": round(100.0 * (kp["passed"] or 0) / kp["n"], 1) if kp["n"] else 0,
        "avg_time": kp["avg_time"],
        "today": db.execute("SELECT COUNT(*) FROM attempts WHERE started_at >= ?",
                            (today_start,)).fetchone()[0],
        "in_progress": db.execute("SELECT COUNT(*) FROM attempts WHERE status='in_progress'").fetchone()[0],
    }
    by_domain = {r["domain"]: r for r in db.execute(
        f"SELECT domain, COUNT(*) n, AVG(pct) avg_pct, AVG(time_taken) avg_time "
        f"FROM ({att_sql}) t GROUP BY domain")}
    domain_stats = [{
        "slug": d["slug"], "name": d["name"], "tag": d["tag"],
        "attempts": by_domain[d["slug"]]["n"] if d["slug"] in by_domain else 0,
        "avg_pct": round(by_domain[d["slug"]]["avg_pct"], 1) if d["slug"] in by_domain else 0,
        "avg_time": by_domain[d["slug"]]["avg_time"] if d["slug"] in by_domain else None,
    } for d in DOMAINS]

    join = "JOIN" if rng["active"] else "LEFT JOIN"   # filtered: only colleges active in the period
    college_stats = [dict(r) for r in db.execute(f"""
        SELECT * FROM (
            SELECT s.college, COUNT(DISTINCT s.id) students,
                   COUNT(t.id) attempts, {_r1("AVG(t.pct)")} avg_pct, MAX(t.pct) best_pct
            FROM students s {join} ({att_sql}) t ON t.student_id = s.id
            GROUP BY s.college) cs
        ORDER BY (avg_pct IS NULL), avg_pct DESC, students DESC""")]

    # Daily chart: the selected period (max 92 days), otherwise the last 14 days.
    today0 = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    if rng["active"]:
        last_day = _parse_day(rng["to"]) or today0
        first_day = _parse_day(rng["from"])
        if first_day is None:
            first = db.execute(f"SELECT MIN(completed_at) FROM ({att_sql}) t").fetchone()[0]
            first_day = (datetime.fromtimestamp(first, IST).replace(hour=0, minute=0, second=0, microsecond=0)
                         if first else last_day)
        first_day = max(first_day, last_day - timedelta(days=91))
    else:
        last_day, first_day = today0, today0 - timedelta(days=13)
    days, d0 = [], first_day
    while d0 <= last_day:
        d1 = d0 + timedelta(days=1)
        n = db.execute("SELECT COUNT(*) FROM attempts WHERE status='completed' AND completed_at>=? "
                       "AND completed_at<?", (d0.timestamp(), d1.timestamp())).fetchone()[0]
        days.append({"label": d0.strftime("%d %b"), "n": n})
        d0 = d1

    buckets = [0] * 5
    for r in db.execute(f"SELECT pct FROM ({att_sql}) t"):
        buckets[min(int(r["pct"] // 20), 4)] += 1
    dist = [{"label": l, "n": n} for l, n in
            zip(["0–19%", "20–39%", "40–59%", "60–79%", "80–100%"], buckets)]

    return {"kpis": kpis, "domains": domain_stats, "colleges": college_stats,
            "days": days, "dist": dist, "generated": now}


def filter_args(rng, **extra):
    args = {k: v for k, v in (("from", rng["from"]), ("to", rng["to"])) if v}
    args.update({k: v for k, v in extra.items() if v})
    return args


@app.route("/admin")
@admin_required
def admin_dashboard():
    db = get_db()
    for r in db.execute("SELECT id FROM attempts WHERE status='in_progress'").fetchall():
        sync_attempt(db, r["id"])
    rng = date_range()
    domain_filter = request.args.get("domain") or None
    if domain_filter not in DOMAIN_MAP:
        domain_filter = None
    att_sql = attempts_sql(rng)
    # Students tab: registered in the period; exam count / best % are for exams in the period.
    students = db.execute(f"""
        SELECT s.*, COUNT(t.id) attempts, MAX(t.pct) best_pct, MAX(t.completed_at) last_completed
        FROM students s LEFT JOIN ({att_sql}) t ON t.student_id = s.id
        WHERE 1=1 {ts_clause("s.created_at", rng)}
        GROUP BY s.id ORDER BY s.created_at DESC""").fetchall()
    student_rows = []
    now = time.time()
    for s in students:
        last = db.execute("SELECT MAX(completed_at) FROM attempts WHERE student_id=? AND status='completed' "
                          "AND started_at > ?", (s["id"], s["lock_cleared_at"])).fetchone()[0]
        locked_until = last + COOLDOWN_HOURS * 3600 if last and last + COOLDOWN_HOURS * 3600 > now else None
        student_rows.append({**dict(s), "locked_until": locked_until})
    attempts = db.execute(att_sql + " ORDER BY a.completed_at DESC").fetchall()
    colleges = db.execute("""SELECT c.id, c.name, COUNT(s.id) students FROM colleges c
                             LEFT JOIN students s ON lower(s.college) = lower(c.name)
                             GROUP BY c.id ORDER BY c.name""").fetchall()
    today = datetime.now(IST).date()
    presets = [
        ("Today", today, today),
        ("Yesterday", today - timedelta(days=1), today - timedelta(days=1)),
        ("Last 7 days", today - timedelta(days=6), today),
        ("Last 30 days", today - timedelta(days=29), today),
        ("This month", today.replace(day=1), today),
    ]
    presets = [{"label": l, "from": a.isoformat(), "to": b.isoformat(),
                "active": rng["from"] == a.isoformat() and rng["to"] == b.isoformat()} for l, a, b in presets]
    if DB_PROBLEMS:   # re-check, maybe the admin fixed it
        DB_PROBLEMS[:] = check_db_writable()
    return render_template("admin_dashboard.html", top=top_students(db, 10, domain_filter, rng),
                           db_problems=DB_PROBLEMS, db_path=os.path.abspath(DB_PATH),
                           temp_storage=TEMP_STORAGE, on_vercel=ON_VERCEL,
                           domain_filter=domain_filter, stats=analytics(db, rng), rng=rng, presets=presets,
                           fargs=filter_args(rng), students=student_rows, attempts=attempts,
                           colleges=colleges, domains=DOMAINS, cooldown=COOLDOWN_HOURS,
                           today=today.isoformat())


@app.route("/admin/student/<int:student_id>")
@admin_required
def admin_student(student_id):
    db = get_db()
    st = db.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
    if st is None:
        abort(404)
    attempts = db.execute(ATTEMPT_ROWS_SQL + " AND s.id=? ORDER BY a.completed_at DESC",
                          (student_id,)).fetchall()
    return render_template("admin_student.html", st=st, attempts=attempts, elig=eligibility(db, st))


@app.route("/admin/attempt/<int:attempt_id>")
@admin_required
def admin_attempt(attempt_id):
    db = get_db()
    att = db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
    if att is None or att["status"] != "completed":
        abort(404)
    st = db.execute("SELECT * FROM students WHERE id=?", (att["student_id"],)).fetchone()
    return render_template("result.html", att=att, res=build_result(db, att),
                           domain=DOMAIN_MAP[att["domain"]], student=st, admin_view=True,
                           next_allowed=None)


@app.route("/admin/student/<int:student_id>/reset-lock", methods=["POST"])
@admin_required
def admin_reset_lock(student_id):
    db = get_db()
    db.execute("UPDATE students SET lock_cleared_at=? WHERE id=?", (time.time(), student_id))
    db.commit()
    flash("24-hour lock cleared. The student can take an exam now.", "success")
    return redirect(request.referrer or url_for("admin_dashboard"))


@app.route("/admin/student/<int:student_id>/delete", methods=["POST"])
@admin_required
def admin_delete_student(student_id):
    db = get_db()
    st = db.execute("SELECT name FROM students WHERE id=?", (student_id,)).fetchone()
    if st is None:
        flash("Student not found (it may already have been deleted).", "warning")
        return redirect(url_for("admin_dashboard") + "#students")
    try:
        # Delete child rows explicitly so this works even on older databases
        # where ON DELETE CASCADE is missing or foreign keys are off.
        db.execute("DELETE FROM attempt_answers WHERE attempt_id IN "
                   "(SELECT id FROM attempts WHERE student_id=?)", (student_id,))
        db.execute("DELETE FROM attempts WHERE student_id=?", (student_id,))
        db.execute("DELETE FROM students WHERE id=?", (student_id,))
        db.commit()
        flash(f"Student \"{st['name']}\" and their exam records were deleted.", "success")
    except DB_ERRORS as exc:
        db.rollback()
        app.logger.exception("Delete student failed")
        flash(db_error_message("delete the student", exc), "error")
    return redirect(url_for("admin_dashboard") + "#students")


@app.route("/admin/colleges", methods=["POST"])
@admin_required
def admin_add_college():
    name = " ".join(request.form.get("name", "").split())     # trim + collapse spaces
    if len(name) < 3:
        flash("College name is too short.", "error")
        return redirect(url_for("admin_dashboard") + "#colleges")
    db = get_db()
    try:
        exists = db.execute("SELECT 1 FROM colleges WHERE lower(name) = lower(?)", (name,)).fetchone()
        if exists:
            flash(f"College \"{name}\" is already in the list.", "warning")
        else:
            db.execute("INSERT INTO colleges(name) VALUES (?)", (name,))
            db.commit()
            flash(f"College \"{name}\" added.", "success")
    except DB_ERRORS as exc:
        db.rollback()
        app.logger.exception("Add college failed")
        flash(db_error_message("add the college", exc), "error")
    return redirect(url_for("admin_dashboard") + "#colleges")


@app.route("/admin/colleges/<int:college_id>/delete", methods=["POST"])
@admin_required
def admin_delete_college(college_id):
    db = get_db()
    try:
        db.execute("DELETE FROM colleges WHERE id=?", (college_id,))
        db.commit()
        flash("College removed from the registration list (existing students keep their college).", "success")
    except DB_ERRORS as exc:
        db.rollback()
        app.logger.exception("Delete college failed")
        flash(db_error_message("remove the college", exc), "error")
    return redirect(url_for("admin_dashboard") + "#colleges")


def csv_response(filename, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@app.route("/admin/export/<kind>.csv")
@admin_required
def admin_export(kind):
    db = get_db()
    rng = date_range()
    suffix = ""
    if rng["active"]:
        suffix = "_" + (rng["from"] or "start") + "_to_" + (rng["to"] or "today")
    if kind == "attempts":
        domain = request.args.get("domain")
        sql = attempts_sql(rng) + (" AND a.domain = ?" if domain in DOMAIN_MAP else "")
        rows = db.execute(sql + " ORDER BY a.completed_at DESC",
                          (domain,) if domain in DOMAIN_MAP else ()).fetchall()
        return csv_response(f"exam_results{suffix}.csv",
                            ["Student", "Email", "Phone", "College", "Branch", "Year", "Test",
                             "Score", "Total", "Percentage", "Time taken", "Performance score",
                             "Started", "Completed"],
                            [[r["name"], r["email"], r["phone"], r["college"], r["branch"], r["year"],
                              DOMAIN_MAP[r["domain"]]["name"], r["score"], r["total"], r["pct"],
                              fmt_duration(r["time_taken"]), r["perf"], fmt_ts(r["started_at"]),
                              fmt_ts(r["completed_at"])] for r in rows])
    if kind == "students":
        rows = db.execute(f"""
            SELECT s.*, COUNT(t.id) attempts, MAX(t.pct) best_pct
            FROM students s LEFT JOIN ({attempts_sql(rng)}) t ON t.student_id = s.id
            WHERE 1=1 {ts_clause("s.created_at", rng)}
            GROUP BY s.id ORDER BY s.created_at DESC""").fetchall()
        return csv_response(f"students{suffix}.csv",
                            ["Name", "Email", "Phone", "College", "Branch", "Year", "Registered",
                             "Exams taken", "Best %"],
                            [[r["name"], r["email"], r["phone"], r["college"], r["branch"], r["year"],
                              fmt_ts(r["created_at"]), r["attempts"],
                              r["best_pct"] if r["best_pct"] is not None else ""] for r in rows])
    if kind == "top10":
        domain = request.args.get("domain")
        rows = top_students(db, 10, domain if domain in DOMAIN_MAP else None, rng)
        return csv_response(f"top10_students{suffix}.csv",
                            ["Rank", "Student", "College", "Branch", "Year", "Email", "Phone", "Test",
                             "Score", "Percentage", "Time taken", "Accuracy pts (60)", "Marks pts (20)",
                             "Speed pts (20)", "Performance score (100)", "Date"],
                            [[i + 1, r["name"], r["college"], r["branch"], r["year"], r["email"], r["phone"],
                              DOMAIN_MAP[r["domain"]]["name"], f"{r['score']}/{r['total']}", r["pct"],
                              fmt_duration(r["time_taken"]), r["acc_pts"], r["marks_pts"], r["speed_pts"],
                              r["perf"], fmt_ts(r["completed_at"])]
                             for i, r in enumerate(rows)])
    abort(404)


@app.errorhandler(500)
def server_error(exc):
    app.logger.exception("Server error")
    orig = getattr(exc, "original_exception", exc)
    msg = (db_error_message("save your changes", orig) if isinstance(orig, DB_ERRORS)
           else f"Something went wrong: {orig}")
    return render_template("error.html", code=500, message=msg), 500


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", code=404, message="Page not found."), 404


try:
    init_db()
except DB_ERRORS as _exc:
    print(f"[YoungMinds] Database setup problem: {_exc}")
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = os.environ.get("YM_SECRET_KEY") or secrets.token_hex(32)

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="0.0.0.0",
            port=int(os.environ.get("PORT", 5000)))
