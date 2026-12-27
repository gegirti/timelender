# SPDX-License-Identifier: GPL-3.0-or-later
"""Connects the clock and the ledger to Blender.

What runs, and when:
  * once a second, on the main thread, from bpy.app.timers: `_tick` (~0.1 ms)
  * on file load/save: a handful of small SQLite statements
  * nothing else: no modal operator (it would block autosave), no depsgraph,
    undo or frame handlers (they run constantly, partly on the render thread),
    no threads.
"""

import datetime
import json
import os
import re
import sqlite3
import time
import traceback

import bpy
from bpy.app.handlers import persistent

from . import clock as ck
from . import ledger as lg

TICK = 1.0
FLUSH_EVERY = 30.0      # most work a crash can cost
MAX_COST = 0.005        # share of main-thread time the tick may use before it slows down
BLOCKED = 3.0           # a tick this late: the main loop was blocked...
BLOCKED_CPU = 0.25      # ...by work, if this share of the gap was CPU time
SLEPT = 60.0            # ...or, with an idle CPU for this long, the machine slept
JOBS = ('RENDER', 'OBJECT_BAKE', 'COMPOSITE')


class DefaultPrefs:
    """Used while the add-on has no preferences entry (e.g. run from a script)."""
    location = 'STATUSBAR'
    show_seconds = True
    auto_start = True
    idle_minutes = 5
    count_jobs = True
    hourly_rate = 0.0
    currency = "$"
    daily_goal = 4.0
    show_game = True
    data_dir = ""


def prefs():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon and addon.preferences else DefaultPrefs


def fmt(seconds, with_seconds=True):
    s = max(0, int(seconds))
    if with_seconds:
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def data_dir():
    """One folder for all Blender versions, so upgrades don't split the history."""
    custom = os.environ.get("TIMELENDER_DATA") or prefs().data_dir
    if custom:
        return bpy.path.abspath(custom)
    root = bpy.utils.resource_path('USER')
    if re.fullmatch(r"\d+\.\d+", os.path.basename(os.path.normpath(root))):
        root = os.path.dirname(os.path.normpath(root))
    return os.path.join(root, "timelender")


def project_name(path):
    """'/x/bracket_v03.blend' -> 'bracket'"""
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"[ _.-]+v\d+$", "", stem, flags=re.I) or stem


# ─────────────────────────────────────────────
#  Input probe
# ─────────────────────────────────────────────

class TIMELENDER_OT_probe(bpy.types.Operator):
    """Reads the window's last input event and returns at once.

    Any operator *invoked* from a timer is handed the window's event state:
    where the mouse is and which key or button came last. Comparing that once a
    second detects a present user without staying resident as a modal handler.
    """
    bl_idname = "timelender.probe"
    bl_label = "TimeLender Input Probe"
    bl_options = {'INTERNAL'}

    seen = None

    def invoke(self, context, e):
        TIMELENDER_OT_probe.seen = (
            e.mouse_x, e.mouse_y, e.type, e.value, e.type_prev, e.value_prev,
            e.mouse_prev_press_x, e.mouse_prev_press_y)
        return {'CANCELLED'}


def _probe():
    # In older versions the public bpy.ops wrapper also forces a view-layer update, which
    # runs every add-on's depsgraph handlers. Skip it where the direct call exists.
    call = vars(bpy.ops).get("_op_call")
    if call is not None:
        call(TIMELENDER_OT_probe.bl_idname, {}, 'INVOKE_DEFAULT')
    else:
        bpy.ops.timelender.probe('INVOKE_DEFAULT')
    return TIMELENDER_OT_probe.seen


# ─────────────────────────────────────────────
#  Tracker
# ─────────────────────────────────────────────

class Tracker:
    def __init__(self):
        self.ledger = None
        self.clock = ck.Clock(ck.PAUSED)
        self.project = lg.new_project("Untitled")
        self.known = False          # project is in the ledger
        self.opened = False
        self.path = ""
        self.task = ""
        self.base = 0.0             # project seconds outside the current block
        self.problem = ""
        self._stats = None
        self._stats_key = None
        self._stats_at = 0.0
        self._inputs = {}
        self._mono = self._wall = self._cpu = None
        self._flushed = 0.0

    # -- numbers the UI shows (cheap: no queries unless something changed) --

    def total(self):
        return max(0.0, self.base + self.clock.live(time.monotonic()))

    def session(self):
        return self.clock.live(time.monotonic())

    def rate(self):
        rate = self.project["rate"]
        return prefs().hourly_rate if rate is None else rate

    def today(self):
        return self.stats()["today"] + self.clock.live(time.monotonic())

    def stats(self):
        """Aggregates without the current block. Cached until a block closes."""
        today = datetime.date.today()
        now = time.monotonic()
        row = self.clock.block.row if self.clock.block else None
        key = (today, row)
        if self._stats is None or key != self._stats_key or now - self._stats_at > 300:
            days = self.ledger.days(skip=row) if self.ledger else {}
            goal = prefs().daily_goal * 3600
            self._stats = {
                "days": days,
                "today": days.get(today.isoformat(), 0.0),
                "sum": sum(days.values()),
                "best": max(days.values(), default=0.0),
                "streak": lg.streak_before(days, goal, today),
                "projects": self.ledger.projects(limit=8) if self.ledger else [],
                "tasks": self.ledger.tasks(self.project["id"]) if self.ledger else [],
            }
            self._stats_key, self._stats_at = key, now
        return self._stats

    def dirty(self):
        self._stats = None
        self.base = self.ledger.total(
            self.project["id"], self.clock.block.row if self.clock.block else None)

    # -- ledger -------------------------------------------------------------

    def connect(self):
        self.problem = ""
        try:
            self.ledger = lg.Ledger(os.path.join(data_dir(), "ledger.sqlite3"))
            self.problem = self.ledger.problem
        except Exception as e:
            traceback.print_exc()
            self.ledger = lg.Ledger(":memory:")
            self.problem = f"History not saved to disk: {e}"

    def _commit_project(self):
        if not self.known:
            self.ledger.put_project(self.project)
            if self.path and not self.ledger.file(self.path):
                self.ledger.put_file(self.path, self.project["id"], saved=False)
            self.known = True

    def flush(self):
        """Write finished blocks and the current one's confirmed time."""
        self._flushed = time.monotonic()
        done, current = self.clock.closed, self.clock.block
        if not done and (current is None or current.seconds < 1.0):
            return
        self._commit_project()
        had_done = bool(done)
        while done:
            self.ledger.write_block(self.project["id"], done[0], self.task)
            done.pop(0)         # only after the write succeeded
        if current is not None and current.seconds >= 1.0:
            self.ledger.write_block(self.project["id"], current, self.task)
        if had_done:
            self.dirty()

    # -- project of the open file -------------------------------------------

    def open_file(self):
        if self.ledger is None:
            self.connect()
        self.path = bpy.data.filepath
        data, legacy = {}, 0
        if self.path:       # an unsaved file may carry data from the startup file: ignore it
            for scene in bpy.data.scenes:
                legacy = max(legacy, scene.tl_elapsed)
                data = data or _parse(scene.tl_data)

        pid = data.get("project")
        entry = self.ledger.file(self.path) if self.path else None
        if entry and pid and entry["replaced"] == pid:
            pid = entry["project"]      # restarted at zero, then closed without saving
        elif entry and not pid and not entry["saved"]:
            pid = entry["project"]      # worked on, then closed without saving

        project = self.ledger.project(pid) if pid else None
        self.known = project is not None
        same = pid == data.get("project")
        carried = {k: data[k] for k in lg.PROJECT_FIELDS if k in data} if same else {}
        if project is None:
            name = project_name(self.path) if self.path else time.strftime("Untitled %Y-%m-%d %H:%M")
            project = lg.new_project(name)
            project.update(carried)
            if pid:
                project["id"] = pid
        elif carried and carried.get("updated", 0) > project["updated"]:
            project.update(carried)     # edited on another machine since
            self.ledger.put_project(project)
        self.project = project

        if data and same:
            self._commit_project()
            self.ledger.merge_times(project["id"], data.get("time", {}))
        elif legacy and not data:
            self._commit_project()      # file from TimeLender < 1.0
            self.ledger.merge_times(project["id"], {"legacy": [legacy, 1]})

        self.task = ""
        self.clock = ck.Clock(ck.WAITING if prefs().auto_start else ck.PAUSED)
        self.opened = True
        self.dirty()

    def close_file(self):
        """Before another file replaces this one."""
        if self.opened:
            self.clock.finish()
            self.flush()

    def restart(self):
        """Count this file from zero. Hours already logged stay in the reports."""
        self.clock.pause(time.monotonic(), time.time())
        self.flush()
        old = self.project
        if self.known:
            today = datetime.date.today().isoformat()
            self.ledger.put_project({**old, "name": f"{old['name']} (until {today})", "custom": 1,
                                     "updated": time.time()})
        self.project = {**old, "id": lg.new_project("")["id"], "updated": time.time()}
        self.known = False
        if self.path:
            self.ledger.put_file(self.path, self.project["id"], saved=False, replaced=old["id"])
        self._commit_project()
        self.dirty()

    def edit_project(self, **fields):
        self.project.update(fields, updated=time.time())
        self.known = False
        self._commit_project()
        self._stats = None

    def set_task(self, task):
        """A new task starts a new block, so each block has exactly one."""
        if task == self.task:
            return
        if self.clock.state == ck.RUNNING:
            mono, wall = time.monotonic(), time.time()
            self.clock.touch(mono, wall)
            self.clock.finish()
            self.flush()
            self.task = task
            self.clock.start(mono, wall)
        else:
            self.task = task

    # -- user commands --------------------------------------------------------

    def start(self):
        self.clock.offer = None
        self.clock.start(time.monotonic(), time.time())

    def pause(self):
        self.clock.pause(time.monotonic(), time.time())
        self.flush()

    def add_time(self, seconds, start=None, kind="manual", task=None):
        block = ck.Block(time.time() if start is None else start)
        block.seconds = float(seconds)
        block.end = block.start + max(0.0, block.seconds)
        self._commit_project()
        self.ledger.write_block(self.project["id"], block, self.task if task is None else task, kind)
        self.dirty()

    def accept_offer(self):
        offer, self.clock.offer = self.clock.offer, None
        if offer is None:
            return 0.0
        self.add_time(offer.seconds, offer.start, "recovered")
        if offer.kind == 'PAUSED':
            self.start()
        return offer.seconds

    # -- .blend persistence -----------------------------------------------------

    def write_scenes(self):
        self.clock.touch(time.monotonic(), time.time())
        try:
            self.flush()
            self._commit_project()
        except sqlite3.OperationalError:
            _report("save")     # ledger busy: the next tick retries, the .blend still gets its data
        pid = self.project["id"]
        payload = {k: self.project[k] for k in lg.PROJECT_FIELDS}
        payload.update(v=1, project=pid, time=self.ledger.times(pid))
        text = json.dumps(payload)
        for scene in bpy.data.scenes:
            if scene.library is None:
                scene.tl_data = text
                scene.tl_elapsed = min(int(self.total()), 2**31 - 1)   # for older TimeLender versions

    def after_save(self):
        path = bpy.data.filepath
        if not path:
            return
        self.path = path
        if not self.project["custom"] and self.project["name"] != project_name(path):
            self.edit_project(name=project_name(path))
        self.ledger.put_file(path, self.project["id"], saved=True)

    # -- the tick ---------------------------------------------------------------

    def _user_active(self, wm):
        """Did any window see input since the last tick?"""
        inputs = {}
        for win in wm.windows:
            with bpy.context.temp_override(window=win):
                inputs[win.as_pointer()] = _probe()
        # A window seen for the first time is a baseline, not activity.
        active = any(k in self._inputs and self._inputs[k] != v for k, v in inputs.items())
        self._inputs = inputs
        return active

    def tick(self, mono, wall, cpu):
        if not self.opened:
            self.open_file()
        p = prefs()
        active = self._user_active(bpy.context.window_manager)
        if not active and p.count_jobs:
            active = any(bpy.app.is_job_running(job) for job in JOBS)

        if self._mono is not None:
            late, gap = mono - self._mono, max(mono - self._mono, wall - self._wall)
            worked = cpu - self._cpu >= gap * BLOCKED_CPU
            if late > BLOCKED and worked and p.count_jobs:
                active = True           # a render, bake or heavy operator held the main loop
            elif gap > SLEPT and not worked:
                self.clock.suspend()
        self._mono, self._wall, self._cpu = mono, wall, cpu

        self.clock.tick(mono, wall, active, p.idle_minutes * 60)
        if self.clock.closed or mono - self._flushed >= FLUSH_EVERY:
            self.flush()


def _parse(text):
    """Data stored in a file is input: accept it only in the shape we write."""
    try:
        data = json.loads(text) if text else {}
        if not isinstance(data, dict) or not isinstance(data.get("project"), str) or not data["project"]:
            return {}
        out = {"project": data["project"], "time": {}}
        for machine, (seconds, stamp) in data.get("time", {}).items():
            out["time"][str(machine)] = [float(seconds), float(stamp)]
        rate = data.get("rate")
        out.update(name=str(data.get("name") or "Untitled"), custom=int(bool(data.get("custom"))),
                   client=str(data.get("client") or ""), rate=None if rate is None else float(rate),
                   budget=float(data.get("budget") or 0), updated=float(data.get("updated") or 0))
        return out
    except (ValueError, TypeError, AttributeError):
        return {}


T = Tracker()


# ─────────────────────────────────────────────
#  Redraw
# ─────────────────────────────────────────────

# What drew the clock since it was last tagged: 'SIDEBAR', 'STATUSBAR', 'TOPBAR'.
# Each entry is used once and comes back with the next draw, so a hidden sidebar
# tab or closed bar costs nothing.
_drawn = set()
_bar_regions = {}           # {window pointer: region}, only for Blender without Window.global_areas
_last_shown = None


def note_drawn(kind, context=None):
    _drawn.add(kind)
    if context is not None and context.window and not hasattr(context.window, "global_areas"):
        _bar_regions[context.window.as_pointer()] = context.region


def forget_regions():
    _bar_regions.clear()


def shown():
    """Everything visible in the widget. Redraw only when this changes."""
    return (T.clock.state, T.clock.nudge(), T.clock.offer is not None, T.problem,
            fmt(T.total(), prefs().show_seconds))


def redraw():
    global _last_shown
    now = shown()
    if now == _last_shown or not _drawn:
        return
    _last_shown = now
    kinds = set(_drawn)
    _drawn.clear()
    windows = bpy.context.window_manager.windows
    alive = {win.as_pointer() for win in windows}
    for pointer in [k for k in _bar_regions if k not in alive]:
        del _bar_regions[pointer]
    for win in windows:
        if 'SIDEBAR' in kinds and win.screen:
            for area in win.screen.areas:
                if area.type == 'VIEW_3D':
                    for region in area.regions:
                        if region.type == 'UI' and region.width > 1:
                            region.tag_redraw()
        if hasattr(win, "global_areas"):
            for area in win.global_areas:
                if area.type in kinds:
                    for region in area.regions:
                        region.tag_redraw()
        elif win.as_pointer() in _bar_regions:
            _bar_regions.pop(win.as_pointer()).tag_redraw()


# ─────────────────────────────────────────────
#  Timer and handlers
# ─────────────────────────────────────────────

_errors = set()
cost = 0.0      # seconds the last tick took, shown in the preferences


def _report(where):
    """Print each distinct error once: a failing tick must not flood the console."""
    text = traceback.format_exc()
    if text not in _errors:
        _errors.add(text)
        print(f"TimeLender: error in {where}\n{text}")


def _tick():
    global cost
    t = time.perf_counter()
    try:
        T.tick(time.monotonic(), time.time(), time.process_time())
        redraw()
    except Exception:
        _report("timer")
    cost = time.perf_counter() - t
    # Self-limiting: if ticks ever get expensive, run them less often.
    return min(30.0, max(TICK, cost / MAX_COST))


def _guard(fn):
    """Time tracking must never get in the way of loading or saving a file."""
    @persistent
    def handler(*_args):
        try:
            fn()
        except Exception:
            _report(fn.__name__)
    handler.__name__ = fn.__name__
    return handler


@_guard
def on_load_pre():
    forget_regions()
    if T.opened and T.clock.state == ck.RUNNING:
        T.clock.touch(time.monotonic(), time.time())
    T.close_file()


@_guard
def on_load_post():
    T.open_file()


@_guard
def on_save_pre():
    if T.opened:
        T.write_scenes()


@_guard
def on_save_post():
    if T.opened:
        T.after_save()


HANDLERS = (
    (bpy.app.handlers.load_pre, on_load_pre),
    (bpy.app.handlers.load_post, on_load_post),
    (bpy.app.handlers.save_pre, on_save_pre),
    (bpy.app.handlers.save_post, on_save_post),
)


def reconnect():
    """The history folder changed: move the open project over to that ledger."""
    if not T.opened:
        return
    T.close_file()
    old, T.ledger = T.ledger, None
    T.connect()
    T.known = False
    T._commit_project()
    T.ledger.merge_times(T.project["id"], old.times(T.project["id"]))
    old.close()
    T.dirty()


def enable():
    for handlers, fn in HANDLERS:
        handlers.append(fn)
    # The current file is opened by the first tick: bpy.data is off limits during register().
    bpy.app.timers.register(_tick, first_interval=0.5, persistent=True)


def disable():
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    for handlers, fn in HANDLERS:
        if fn in handlers:
            handlers.remove(fn)
    try:
        T.close_file()
    except Exception:
        _report("shutdown")
    if T.ledger is not None:
        T.ledger.close()
    forget_regions()
    _drawn.clear()
    T.__init__()
