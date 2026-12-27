# SPDX-License-Identifier: GPL-3.0-or-later
"""Every block of work, in one SQLite file shared by all .blend files.

No bpy here. The .blend carries a project id plus a per-machine total; the
ledger is what survives crashes and quitting without saving, and what makes
cross-project reports possible.
"""

import datetime
import os
import sqlite3
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS project(
    id TEXT PRIMARY KEY, name TEXT NOT NULL, custom INTEGER NOT NULL DEFAULT 0,
    client TEXT NOT NULL DEFAULT '', rate REAL, budget REAL NOT NULL DEFAULT 0,
    updated REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS block(
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, day TEXT NOT NULL,
    start REAL NOT NULL, end REAL NOT NULL, seconds REAL NOT NULL,
    task TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'work');
CREATE INDEX IF NOT EXISTS block_day ON block(day, seconds);
CREATE INDEX IF NOT EXISTS block_project ON block(project, seconds);
CREATE TABLE IF NOT EXISTS elsewhere(
    project TEXT NOT NULL, machine TEXT NOT NULL, seconds REAL NOT NULL,
    stamp REAL NOT NULL, PRIMARY KEY(project, machine));
CREATE TABLE IF NOT EXISTS file(
    path TEXT PRIMARY KEY, project TEXT NOT NULL, replaced TEXT,
    saved INTEGER NOT NULL DEFAULT 0);
"""

PROJECT_FIELDS = ("name", "custom", "client", "rate", "budget", "updated")


def new_project(name):
    return {"id": uuid.uuid4().hex, "name": name, "custom": 0, "client": "",
            "rate": None, "budget": 0.0, "updated": time.time()}


def day_of(wall):
    return datetime.date.fromtimestamp(wall).isoformat()


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


class Ledger:
    def __init__(self, path):
        """`path` may be ':memory:'. Never blocks for more than ~50 ms."""
        self.path = path
        self.problem = ""
        try:
            self._open(path)
        except sqlite3.OperationalError:
            raise               # unreadable folder, locked, disk full: not corruption
        except sqlite3.DatabaseError:
            # Damaged file: keep it for forensics, carry on with a new one.
            self.db.close()
            aside = f"{path}.damaged-{int(time.time())}"
            os.replace(path, aside)
            for ext in ("-wal", "-shm"):
                if os.path.exists(path + ext):
                    os.replace(path + ext, aside + ext)
            self.problem = f"Ledger was damaged; kept as {os.path.basename(aside)}"
            self._open(path)

    def _open(self, path):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, timeout=0.05, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        # WAL + NORMAL: a commit is a buffered append, with no fsync to wait for.
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT OR IGNORE INTO meta VALUES('machine', ?)", (uuid.uuid4().hex[:12],))
        self.machine = self._one("SELECT value FROM meta WHERE key='machine'")

    def close(self):
        self.db.close()

    def _one(self, sql, args=(), default=None):
        row = self.db.execute(sql, args).fetchone()
        return default if row is None or row[0] is None else row[0]

    # -- projects ---------------------------------------------------------

    def project(self, pid):
        row = self.db.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        return dict(row) if row else None

    def put_project(self, p):
        self.db.execute(
            "INSERT INTO project(id,name,custom,client,rate,budget,updated) "
            "VALUES(:id,:name,:custom,:client,:rate,:budget,:updated) "
            "ON CONFLICT(id) DO UPDATE SET name=:name,custom=:custom,client=:client,"
            "rate=:rate,budget=:budget,updated=:updated", p)

    def file(self, path):
        row = self.db.execute("SELECT * FROM file WHERE path=?", (_norm(path),)).fetchone()
        return dict(row) if row else None

    def put_file(self, path, pid, saved, replaced=None):
        self.db.execute("INSERT OR REPLACE INTO file VALUES(?,?,?,?)",
                        (_norm(path), pid, replaced, int(saved)))

    # -- blocks -----------------------------------------------------------

    def write_block(self, pid, block, task="", kind="work"):
        """Insert or update; `block.row` remembers which."""
        if block.row is None:
            block.row = self.db.execute(
                "INSERT INTO block(project,day,start,end,seconds,task,kind) VALUES(?,?,?,?,?,?,?)",
                (pid, day_of(block.start), block.start, block.end, block.seconds, task, kind)).lastrowid
        else:
            self.db.execute("UPDATE block SET end=?, seconds=?, task=? WHERE id=?",
                            (block.end, block.seconds, task, block.row))

    def total(self, pid, skip=None):
        """All time on a project, on every machine, minus block row `skip`."""
        here = self._one("SELECT SUM(seconds) FROM block WHERE project=? AND id IS NOT ?", (pid, skip), 0.0)
        there = self._one("SELECT SUM(seconds) FROM elsewhere WHERE project=?", (pid,), 0.0)
        return here + there

    def tasks(self, pid):
        return [r[0] for r in self.db.execute(
            "SELECT task FROM block WHERE project=? AND task<>'' GROUP BY task ORDER BY MAX(start) DESC LIMIT 30", (pid,))]

    # -- time carried inside .blend files ----------------------------------

    def merge_times(self, pid, times):
        """Each machine is the only writer of its own total, so newest wins."""
        for machine, (seconds, stamp) in times.items():
            if machine != self.machine:
                self.db.execute(
                    "INSERT INTO elsewhere VALUES(?,?,?,?) ON CONFLICT(project,machine) DO UPDATE "
                    "SET seconds=excluded.seconds, stamp=excluded.stamp WHERE excluded.stamp>stamp",
                    (pid, machine, float(seconds), float(stamp)))

    def times(self, pid):
        out = {r["machine"]: [round(r["seconds"], 1), r["stamp"]]
               for r in self.db.execute("SELECT * FROM elsewhere WHERE project=?", (pid,))}
        here = self._one("SELECT SUM(seconds) FROM block WHERE project=?", (pid,))
        if here is not None:
            out[self.machine] = [round(here, 1), round(time.time(), 1)]
        return out

    # -- reporting --------------------------------------------------------

    def days(self, skip=None):
        """{iso day: seconds} over all projects."""
        return dict(self.db.execute(
            "SELECT day, SUM(seconds) FROM block WHERE id IS NOT ? GROUP BY day", (skip,)).fetchall())

    def projects(self, since="0000", limit=-1):
        """Projects with time since `since`, most recently worked on first."""
        return [dict(r) for r in self.db.execute(
            "SELECT p.*, SUM(b.seconds) AS seconds, MAX(b.end) AS last FROM block b "
            "JOIN project p ON p.id=b.project WHERE b.day>=? GROUP BY p.id ORDER BY last DESC LIMIT ?",
            (since, limit))]

    def blocks(self, first="0000", last="9999", pid=None):
        return [dict(r) for r in self.db.execute(
            "SELECT b.*, p.name, p.client, p.rate FROM block b JOIN project p ON p.id=b.project "
            "WHERE b.day BETWEEN ? AND ? AND (? IS NULL OR b.project=?) ORDER BY b.start, b.id",
            (first, last, pid, pid))]


# -- statistics -----------------------------------------------------------

TITLES = ("Default Cube", "Donut Baker", "Edge Looper", "Topology Tamer", "Boolean Brawler",
          "Manifold Mage", "Node Whisperer", "Overhang Slayer", "Mesh Architect", "Render Legend")


def level(hours):
    """(level, title, progress to next, hours needed). Level n starts at (n-1)^2 hours."""
    hours = max(0.0, hours)
    n = int(hours ** 0.5) + 1
    low, high = (n - 1) ** 2, n ** 2
    return n, TITLES[min((n - 1) // 4, len(TITLES) - 1)], (hours - low) / (high - low), high - hours


def streak_before(days, goal_seconds, today):
    """Consecutive days before `today` that met the goal."""
    need, count = max(goal_seconds, 60), 0
    day = today - datetime.timedelta(days=1)
    while days.get(day.isoformat(), 0) >= need:
        count += 1
        day -= datetime.timedelta(days=1)
    return count


def streak(days, goal_seconds, today):
    """The same including today, which counts once it's done but doesn't break the run before."""
    done = days.get(today.isoformat(), 0) >= max(goal_seconds, 60)
    return streak_before(days, goal_seconds, today) + done


def period(name, today):
    """(first, last) ISO days for a named range."""
    first, last = today, today
    if name == 'WEEK':
        first = today - datetime.timedelta(days=today.weekday())
    elif name == 'MONTH':
        first = today.replace(day=1)
    elif name == 'LAST_MONTH':
        last = today.replace(day=1) - datetime.timedelta(days=1)
        first = last.replace(day=1)
    elif name == 'ALL':
        return "0000", "9999"
    return first.isoformat(), last.isoformat()
