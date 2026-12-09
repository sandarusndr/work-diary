"""Work Diary storage layer.

Python standard library only (sqlite3, pathlib, ...).  No networking.

Data layout (all private to the current user, chmod 700 / 600):

    ~/.local/share/work-diary/data/tasks.db          structured data (SQLite)
    ~/.local/share/work-diary/data/notes/YYYY-MM-DD.md   daily notes (Markdown)
"""

import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

APP_NAME = "work-diary"

# A reminder fires when the clock is within this many minutes AFTER its time.
# (The background timer only wakes every minute, so exact-minute matching
# would be fragile.)
REMINDER_GRACE_MINUTES = 15
# How far back day-rollover will backfill habit logs after a long absence.
BACKFILL_LIMIT_DAYS = 366
REMINDER_LOG_KEEP_DAYS = 30

TASK_CATEGORIES = ("scheduled", "todo", "ongoing")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    category      TEXT NOT NULL CHECK (category IN ('scheduled', 'todo', 'ongoing')),
    due_date      TEXT,                       -- YYYY-MM-DD, NULL for todo/ongoing
    reminder_time TEXT,                       -- HH:MM, nullable
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'done', 'missed')),
    created_at    TEXT NOT NULL,              -- ISO timestamp
    completed_at  TEXT                        -- ISO timestamp
);
CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks (due_date);
CREATE INDEX IF NOT EXISTS idx_tasks_category ON tasks (category, status);

CREATE TABLE IF NOT EXISTS recurring_templates (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    reminder_time TEXT,                       -- HH:MM, nullable
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at    TEXT NOT NULL               -- habit starts counting from this day
);

CREATE TABLE IF NOT EXISTS recurring_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id INTEGER NOT NULL
                REFERENCES recurring_templates (id) ON DELETE CASCADE,
    log_date    TEXT NOT NULL,                -- YYYY-MM-DD
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'didnt_do')),
    UNIQUE (template_id, log_date)
);
CREATE INDEX IF NOT EXISTS idx_logs_date ON recurring_logs (log_date);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Remembers which reminders were already shown on which day, so the GUI and
-- the background timer never notify twice.
CREATE TABLE IF NOT EXISTS reminder_log (
    kind        TEXT NOT NULL,                -- 'task' or 'habit'
    ref_id      INTEGER NOT NULL,
    notify_date TEXT NOT NULL,
    PRIMARY KEY (kind, ref_id, notify_date)
);
"""

_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


# --------------------------------------------------------------------------
# Validation helpers
# --------------------------------------------------------------------------
def normalize_time(text):
    """Return 'HH:MM' for valid input, None for blank, raise ValueError otherwise."""
    text = (text or "").strip()
    if not text:
        return None
    match = _TIME_RE.match(text)
    if not match:
        raise ValueError("Time must look like HH:MM (24-hour), e.g. 07:30")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError("Time must be between 00:00 and 23:59")
    return "%02d:%02d" % (hour, minute)


def normalize_date(text):
    """Return 'YYYY-MM-DD' or raise ValueError."""
    try:
        return date.fromisoformat((text or "").strip()).isoformat()
    except ValueError:
        raise ValueError("Date must look like YYYY-MM-DD, e.g. 2026-12-15")


def default_data_dir():
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else Path.home() / ".local" / "share"
    return base / APP_NAME / "data"


def _private_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------
# Store
# --------------------------------------------------------------------------
class Store:
    """All persistence for Work Diary: SQLite for tasks, .md files for notes."""

    def __init__(self, data_dir=None):
        self.data_dir = _private_dir(Path(data_dir) if data_dir else default_data_dir())
        self.notes_dir = _private_dir(self.data_dir / "notes")
        self.db_path = self.data_dir / "tasks.db"

        self.conn = sqlite3.connect(str(self.db_path), timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        with self.conn:
            self.conn.executescript(SCHEMA)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def close(self):
        self.conn.close()

    # ---- settings -------------------------------------------------------
    def get_setting(self, key, default=None):
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key, value):
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value))
            )

    def get_setting_bool(self, key, default=False):
        value = self.get_setting(key)
        if value is None:
            return default
        return value == "1"

    def set_setting_bool(self, key, flag):
        self.set_setting(key, "1" if flag else "0")

    # ---- tasks ----------------------------------------------------------
    def add_task(self, title, category, due_date=None, reminder_time=None):
        title = (title or "").strip()
        if not title:
            raise ValueError("Title must not be empty")
        if category not in TASK_CATEGORIES:
            raise ValueError("Unknown category: %r" % (category,))
        if category == "scheduled":
            if not due_date:
                raise ValueError("Scheduled tasks need a due date")
            due_date = normalize_date(due_date)
        else:
            due_date = None
        reminder_time = normalize_time(reminder_time)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO tasks (title, category, due_date, reminder_time, status, created_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?)",
                (title, category, due_date, reminder_time, _now_iso()),
            )
        return cur.lastrowid

    def get_task(self, task_id):
        row = self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def delete_task(self, task_id):
        with self.conn:
            self.conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    def set_task_status(self, task_id, status):
        if status not in ("pending", "done", "missed"):
            raise ValueError("Bad status: %r" % (status,))
        completed = _now_iso() if status == "done" else None
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET status = ?, completed_at = ? WHERE id = ?",
                (status, completed, task_id),
            )

    def promote_to_today(self, task_id, today):
        """Move a backlog (or ongoing) item into Today's scheduled tasks."""
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET category = 'scheduled', due_date = ?, status = 'pending', "
                "completed_at = NULL WHERE id = ?",
                (today, task_id),
            )

    def promote_to_ongoing(self, task_id):
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET category = 'ongoing', due_date = NULL, status = 'pending', "
                "completed_at = NULL WHERE id = ?",
                (task_id,),
            )

    def tasks_for_day(self, day, today):
        """Scheduled tasks for `day`.  When `day` is today, overdue pending tasks
        from earlier days are included (they stay visible until handled)."""
        if day == today:
            sql = (
                "SELECT * FROM tasks WHERE category = 'scheduled' "
                "AND (due_date = ? OR (due_date < ? AND status = 'pending')) "
                "ORDER BY due_date, (reminder_time IS NULL), reminder_time, id"
            )
            params = (day, day)
        else:
            sql = (
                "SELECT * FROM tasks WHERE category = 'scheduled' AND due_date = ? "
                "ORDER BY (reminder_time IS NULL), reminder_time, id"
            )
            params = (day,)
        return [dict(r) for r in self.conn.execute(sql, params)]

    def upcoming_tasks(self, today):
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE category = 'scheduled' AND due_date > ? "
            "AND status = 'pending' ORDER BY due_date, (reminder_time IS NULL), reminder_time, id",
            (today,),
        )
        return [dict(r) for r in rows]

    def todo_tasks(self):
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE category = 'todo' ORDER BY (status = 'done'), created_at, id"
        )
        return [dict(r) for r in rows]

    def clear_completed_todos(self):
        with self.conn:
            self.conn.execute("DELETE FROM tasks WHERE category = 'todo' AND status = 'done'")

    def ongoing_tasks(self, completed=False):
        if completed:
            sql = "SELECT * FROM tasks WHERE category = 'ongoing' AND status = 'done' ORDER BY completed_at DESC"
        else:
            sql = "SELECT * FROM tasks WHERE category = 'ongoing' AND status != 'done' ORDER BY created_at, id"
        return [dict(r) for r in self.conn.execute(sql)]

    # ---- recurring habits -----------------------------------------------
    def add_template(self, title, reminder_time=None):
        title = (title or "").strip()
        if not title:
            raise ValueError("Title must not be empty")
        reminder_time = normalize_time(reminder_time)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO recurring_templates (title, reminder_time, active, created_at) "
                "VALUES (?, ?, 1, ?)",
                (title, reminder_time, _now_iso()),
            )
        return cur.lastrowid

    def list_templates(self, active_only=False):
        sql = "SELECT * FROM recurring_templates"
        if active_only:
            sql += " WHERE active = 1"
        sql += " ORDER BY (reminder_time IS NULL), reminder_time, id"
        return [dict(r) for r in self.conn.execute(sql)]

    def set_template_active(self, template_id, active):
        with self.conn:
            self.conn.execute(
                "UPDATE recurring_templates SET active = ? WHERE id = ?",
                (1 if active else 0, template_id),
            )

    def delete_template(self, template_id):
        """Deletes the habit and (via ON DELETE CASCADE) its whole history."""
        with self.conn:
            self.conn.execute("DELETE FROM recurring_templates WHERE id = ?", (template_id,))

    def ensure_logs(self, day):
        """Create a Pending log for every active habit on `day` (idempotent).
        A habit only exists from the day it was created onwards."""
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO recurring_logs (template_id, log_date, status) "
                "SELECT id, ?, 'pending' FROM recurring_templates "
                "WHERE active = 1 AND substr(created_at, 1, 10) <= ?",
                (day, day),
            )

    def logs_for_date(self, day):
        rows = self.conn.execute(
            "SELECT l.id AS id, l.template_id AS template_id, l.log_date AS log_date, "
            "l.status AS status, t.title AS title, t.reminder_time AS reminder_time "
            "FROM recurring_logs l JOIN recurring_templates t ON t.id = l.template_id "
            "WHERE l.log_date = ? ORDER BY (t.reminder_time IS NULL), t.reminder_time, t.id",
            (day,),
        )
        return [dict(r) for r in rows]

    def set_log_status(self, log_id, status):
        if status not in ("pending", "done", "didnt_do"):
            raise ValueError("Bad status: %r" % (status,))
        with self.conn:
            self.conn.execute("UPDATE recurring_logs SET status = ? WHERE id = ?", (status, log_id))

    def habit_history(self, today, days=7):
        """Returns (list_of_dates, templates, {(template_id, 'YYYY-MM-DD'): status})."""
        dates = [today - timedelta(days=n) for n in range(days - 1, -1, -1)]
        rows = self.conn.execute(
            "SELECT template_id, log_date, status FROM recurring_logs "
            "WHERE log_date BETWEEN ? AND ?",
            (dates[0].isoformat(), dates[-1].isoformat()),
        )
        mapping = {(r["template_id"], r["log_date"]): r["status"] for r in rows}
        return dates, self.list_templates(), mapping

    def _mark_pending_as_missed(self, day):
        with self.conn:
            cur = self.conn.execute(
                "UPDATE recurring_logs SET status = 'didnt_do' "
                "WHERE log_date = ? AND status = 'pending'",
                (day,),
            )
        return cur.rowcount

    # ---- day rollover ---------------------------------------------------
    def rollover(self, today=None):
        """Bring habit logs up to date for `today`.

        * Creates habit logs for every day since the last run (so days when the
          app was not opened still appear in history).
        * If the 'auto_missed' setting is on (default), any habit still Pending
          on a finished day becomes 'Didn't do'.
        * Creates today's logs.

        Safe to call repeatedly, from the GUI or the headless timer.
        Returns the number of habit logs auto-marked as Didn't do.
        """
        today = today or date.today()
        marked = 0
        last = self.get_setting("last_rollover")
        if last:
            try:
                start = date.fromisoformat(last)
            except ValueError:
                start = today
            start = max(start, today - timedelta(days=BACKFILL_LIMIT_DAYS))
            auto = self.get_setting_bool("auto_missed", True)
            day = start
            while day < today:
                iso = day.isoformat()
                self.ensure_logs(iso)
                if auto:
                    marked += self._mark_pending_as_missed(iso)
                day += timedelta(days=1)
        self.ensure_logs(today.isoformat())
        self.set_setting("last_rollover", today.isoformat())
        return marked

    # ---- reminders ------------------------------------------------------
    def due_reminders(self, now=None):
        """Reminders whose time has arrived (within the grace window) and which
        are still pending.  Claiming/dedup happens in claim_reminder()."""
        now = now or datetime.now()
        today = now.date().isoformat()
        now_min = now.hour * 60 + now.minute
        self.ensure_logs(today)

        candidates = []
        task_rows = self.conn.execute(
            "SELECT id, title, reminder_time FROM tasks "
            "WHERE status = 'pending' AND reminder_time IS NOT NULL "
            "AND ((category = 'scheduled' AND due_date = ?) OR category IN ('todo', 'ongoing'))",
            (today,),
        )
        for row in task_rows:
            candidates.append(("task", row["id"], row["title"], row["reminder_time"]))

        habit_rows = self.conn.execute(
            "SELECT t.id AS id, t.title AS title, t.reminder_time AS reminder_time "
            "FROM recurring_templates t JOIN recurring_logs l "
            "ON l.template_id = t.id AND l.log_date = ? "
            "WHERE t.active = 1 AND t.reminder_time IS NOT NULL AND l.status = 'pending'",
            (today,),
        )
        for row in habit_rows:
            candidates.append(("habit", row["id"], row["title"], row["reminder_time"]))

        due = []
        for kind, ref_id, title, hhmm in candidates:
            hour, minute = hhmm.split(":")
            delta = now_min - (int(hour) * 60 + int(minute))
            if 0 <= delta <= REMINDER_GRACE_MINUTES:
                due.append({"kind": kind, "ref_id": ref_id, "title": title, "time": hhmm})
        return due

    def claim_reminder(self, kind, ref_id, day):
        """Atomically mark a reminder as notified for `day`.
        Returns False if someone else (GUI or timer) already did."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO reminder_log (kind, ref_id, notify_date) VALUES (?, ?, ?)",
                (kind, ref_id, day),
            )
        return cur.rowcount == 1

    def release_reminder(self, kind, ref_id, day):
        with self.conn:
            self.conn.execute(
                "DELETE FROM reminder_log WHERE kind = ? AND ref_id = ? AND notify_date = ?",
                (kind, ref_id, day),
            )

    def prune_reminder_log(self, today=None, keep_days=REMINDER_LOG_KEEP_DAYS):
        today = today or date.today()
        cutoff = (today - timedelta(days=keep_days)).isoformat()
        with self.conn:
            self.conn.execute("DELETE FROM reminder_log WHERE notify_date < ?", (cutoff,))

    # ---- daily notes (Markdown files) -----------------------------------
    def note_path(self, day):
        iso = normalize_date(day)  # also guards against path tricks
        return self.notes_dir / (iso + ".md")

    def read_note(self, day):
        path = self.note_path(day)
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""

    def write_note(self, day, text):
        """Atomic write (temp file + rename) so a crash never corrupts a note."""
        path = self.note_path(day)
        if not text.strip() and not path.exists():
            return  # don't litter the folder with empty files
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(str(tmp), str(path))