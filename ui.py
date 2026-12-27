# SPDX-License-Identifier: GPL-3.0-or-later
"""Operators, preferences, panels and the status bar / top bar widget."""

import datetime
import os

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ExportHelper

from . import clock as ck
from . import ledger as lg
from . import report
from . import tracker as tr
from .tracker import T, fmt, prefs


def _refresh():
    tr.redraw()
    return {'FINISHED'}


def money(seconds, rate):
    return f"{prefs().currency}{max(0.0, seconds) / 3600 * rate:,.2f}"


# ─────────────────────────────────────────────
#  Operators
# ─────────────────────────────────────────────

class _Op:
    @classmethod
    def poll(cls, context):
        return T.opened


class TIMELENDER_OT_toggle(_Op, bpy.types.Operator):
    bl_idname = "timelender.toggle"
    bl_label = "Start / Pause"

    @classmethod
    def description(cls, context, properties):
        if T.clock.nudge():
            return f"Paused, but you worked {fmt(T.clock.offer.seconds, False)} since. Click to start"
        return {
            ck.RUNNING: "Counting. Click to pause",
            ck.WAITING: "Idle: counting resumes by itself when you work. Click to start now",
            ck.PAUSED: "Paused: stays paused until you click",
        }[T.clock.state]

    def execute(self, context):
        if T.clock.state == ck.RUNNING:
            T.pause()
        else:
            T.start()
        return _refresh()


class TIMELENDER_OT_pause(_Op, bpy.types.Operator):
    bl_idname = "timelender.pause"
    bl_label = "Pause"
    bl_description = "Stop counting, and don't resume by itself"

    def execute(self, context):
        T.pause()
        return _refresh()


class TIMELENDER_OT_restart(_Op, bpy.types.Operator):
    bl_idname = "timelender.restart"
    bl_label = "Restart From Zero"
    bl_description = ("Count this file from 00:00:00 as a new project. "
                      "Hours logged so far stay in the reports. Use it for files made from a template")

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        T.restart()
        return _refresh()


class TIMELENDER_OT_offer(_Op, bpy.types.Operator):
    bl_idname = "timelender.offer"
    bl_label = "Uncounted Time"
    bl_options = {'INTERNAL'}

    accept: BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def description(cls, context, properties):
        return "Add this time to the project" if properties.accept else "Leave it uncounted"

    def execute(self, context):
        if self.accept:
            self.report({'INFO'}, f"Added {fmt(T.accept_offer())}")
        else:
            T.clock.offer = None
        return _refresh()


class TIMELENDER_OT_adjust(_Op, bpy.types.Operator):
    bl_idname = "timelender.adjust"
    bl_label = "Add or Remove Time"
    bl_description = "Log time by hand: sketching, a client call, or a correction"

    minutes: IntProperty(name="Minutes", description="Negative removes time",
                         default=15, soft_min=-480, soft_max=480)
    task: StringProperty(name="Task", options={'SKIP_SAVE'})

    def invoke(self, context, event):
        self.task = T.task
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        seconds = max(self.minutes * 60, -T.total())
        T.add_time(seconds, task=self.task.strip())
        return _refresh()


class TIMELENDER_OT_project(_Op, bpy.types.Operator):
    bl_idname = "timelender.project"
    bl_label = "Project"
    bl_description = "Name, client, rate and time budget"

    name: StringProperty(name="Name")
    client: StringProperty(name="Client")
    own_rate: BoolProperty(name="Own Hourly Rate", description="Otherwise the rate from the preferences applies")
    rate: FloatProperty(name="Hourly Rate", min=0, soft_max=500, precision=2)
    budget: FloatProperty(name="Budget (hours)", description="Hours you quoted. 0 hides the budget bar",
                          min=0, soft_max=200, precision=1)

    def invoke(self, context, event):
        p = T.project
        self.name, self.client, self.budget = p["name"], p["client"], p["budget"]
        self.own_rate, self.rate = p["rate"] is not None, T.rate()
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        col = self.layout.column()
        col.use_property_split = True
        col.use_property_decorate = False
        col.prop(self, "name")
        col.prop(self, "client")
        col.prop(self, "own_rate")
        row = col.row()
        row.enabled = self.own_rate
        row.prop(self, "rate")
        col.prop(self, "budget")

    def execute(self, context):
        name = self.name.strip() or T.project["name"]
        T.edit_project(
            name=name, custom=int(T.project["custom"] or name != T.project["name"]),
            client=self.client.strip(), rate=self.rate if self.own_rate else None, budget=self.budget)
        return _refresh()


class TIMELENDER_OT_export(_Op, bpy.types.Operator, ExportHelper):
    bl_idname = "timelender.export"
    bl_label = "Export Timesheet"
    bl_description = "Save the logged work as a CSV file, one row per block"

    filename_ext = ".csv"
    filter_glob: StringProperty(default="*.csv", options={'HIDDEN'})
    scope: EnumProperty(name="Projects", items=[
        ('THIS', "This Project", "Only the project of the open file"),
        ('ALL', "All Projects", "Everything in the history")])
    range: EnumProperty(name="Period", items=[
        ('ALL', "All Time", ""), ('MONTH', "This Month", ""),
        ('LAST_MONTH', "Last Month", ""), ('WEEK', "This Week", "")])

    def invoke(self, context, event):
        name = bpy.path.clean_name(T.project["name"])
        folder = os.path.dirname(bpy.data.filepath)
        self.filepath = os.path.join(folder, f"{name}_timesheet.csv")
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        T.flush()
        first, last = lg.period(self.range, datetime.date.today())
        blocks = T.ledger.blocks(first, last, T.project["id"] if self.scope == 'THIS' else None)
        if not blocks:
            self.report({'WARNING'}, "No time logged in that period")
            return {'CANCELLED'}
        try:
            report.write_csv(self.filepath, blocks, prefs().hourly_rate)
        except OSError as e:
            self.report({'ERROR'}, f"Could not write the file: {e}")
            return {'CANCELLED'}
        total = sum(b["seconds"] for b in blocks)
        self.report({'INFO'}, f"Exported {len(blocks)} blocks, {fmt(total, False)}")
        return {'FINISHED'}


class TIMELENDER_OT_report(_Op, bpy.types.Operator):
    bl_idname = "timelender.report"
    bl_label = "Open Report"
    bl_description = "Charts of all your tracked work, as a local page in your browser"

    def execute(self, context):
        import pathlib
        T.flush()
        p = prefs()
        path = os.path.join(tr.data_dir(), "report.html")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            report.write_html(path, T.ledger.blocks(), rate=p.hourly_rate, currency=p.currency,
                              goal=p.daily_goal, game=p.show_game)
        except OSError as e:
            self.report({'ERROR'}, f"Could not write the report: {e}")
            return {'CANCELLED'}
        bpy.ops.wm.url_open(url=pathlib.Path(path).as_uri())
        return {'FINISHED'}


# ─────────────────────────────────────────────
#  Preferences
# ─────────────────────────────────────────────

def _reconnect(self, context):
    tr.reconnect()


def _stats_changed(self, context):
    T._stats = None


class TIMELENDER_AP_preferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    location: EnumProperty(
        name="Widget",
        items=[('STATUSBAR', "Status Bar", "At the bottom of the window"),
               ('TOPBAR_RIGHT', "Top Bar, Right", "Next to the scene selector"),
               ('TOPBAR_LEFT', "Top Bar, Left", "After the workspace tabs"),
               ('SIDEBAR', "Sidebar Only", "Only in the 3D viewport's N-panel")],
        default='STATUSBAR')
    show_seconds: BoolProperty(
        name="Show Seconds", description="Off: the clock redraws once a minute instead of once a second",
        default=True)
    auto_start: BoolProperty(
        name="Start by Itself", description="Start counting on the first input after a file is opened",
        default=True)
    idle_minutes: IntProperty(
        name="Idle After", description="Minutes without mouse or keyboard input until you count as away. "
        "The away time is not counted. 0 turns this off", default=5, min=0, max=120, subtype='UNSIGNED')
    count_jobs: BoolProperty(
        name="Count Renders and Bakes", description="Keep counting while Blender is rendering or baking",
        default=True)
    hourly_rate: FloatProperty(
        name="Hourly Rate", description="0 hides all amounts. A project can have its own rate",
        default=0, min=0, soft_max=500, precision=2, update=_stats_changed)
    currency: StringProperty(name="Currency", default="$", maxlen=8)
    daily_goal: FloatProperty(
        name="Daily Goal (hours)", description="0 hides the goal bar", default=4, min=0, max=24, precision=1,
        update=_stats_changed)
    show_game: BoolProperty(
        name="Streaks and Levels", description="Show your streak, level and personal best", default=True)
    data_dir: StringProperty(
        name="History Folder", description="Where the work history is kept. Empty: next to Blender's own "
        "settings, shared by all Blender versions", subtype='DIR_PATH', update=_reconnect)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column(heading="Display")
        col.prop(self, "location")
        col.prop(self, "show_seconds")
        col = layout.column(heading="Counting")
        col.prop(self, "auto_start")
        col.prop(self, "count_jobs")
        col.prop(self, "idle_minutes")
        col = layout.column()
        col.prop(self, "hourly_rate")
        col.prop(self, "currency")
        col = layout.column()
        col.prop(self, "daily_goal")
        col.prop(self, "show_game")
        layout.prop(self, "data_dir")
        col = layout.column(align=True)
        col.active = False
        col.label(text=f"History: {tr.data_dir()}")
        col.label(text=f"Last check took {tr.cost * 1000:.2f} ms, once per second")
        if T.problem:
            layout.label(text=T.problem, icon='ERROR')


# ─────────────────────────────────────────────
#  Panels
# ─────────────────────────────────────────────

def _task_search(self, context, edit_text):
    return T.stats()["tasks"]


def _task_get(self):
    return T.task


def _task_set(self, value):
    T.set_task(value.strip())


def draw_clock(layout):
    clock = T.clock
    if T.problem:
        layout.label(text=T.problem, icon='ERROR')

    row = layout.row(align=True)
    row.scale_y = 1.4
    running = clock.state == ck.RUNNING
    row.alert = clock.nudge()
    row.operator("timelender.toggle", text=fmt(T.total()), icon='PAUSE' if running else 'PLAY', depress=running)

    state = {ck.RUNNING: f"Counting, {fmt(T.session(), False)} in one go" if T.session() >= 60 else "Counting",
             ck.WAITING: "Idle: resumes when you work",
             ck.PAUSED: "Paused"}[clock.state]
    row = layout.row()
    row.active = False
    row.label(text=state)
    if clock.state == ck.WAITING:
        row.operator("timelender.pause", text="", icon='PAUSE', emboss=False)

    if clock.offer and clock.offer.seconds >= ck.MIN_OFFER:
        what = "Away" if clock.offer.kind == 'AWAY' else "Worked while paused:"
        row = layout.row(align=True)
        row.label(text=f"{what} {fmt(clock.offer.seconds, False)}", icon='QUESTION')
        row.operator("timelender.offer", text="Count It").accept = True
        row.operator("timelender.offer", text="", icon='X').accept = False


def draw_project(layout, context):
    p, total = T.project, T.total()
    col = layout.column(align=True)
    label = f"{p['name']}, {p['client']}" if p["client"] else p["name"]
    col.operator("timelender.project", text=label, icon='FILE_BLEND')
    if bpy.app.version >= (4, 1, 0):
        col.prop(context.window_manager, "timelender_task", text="", icon='BOOKMARKS', placeholder="Task")
    else:
        col.prop(context.window_manager, "timelender_task", text="Task")
    rate = T.rate()
    if p["budget"]:
        used = total / 3600 / p["budget"]
        text = f"{fmt(total, False)} of {p['budget']:g}h quoted"
        if used > 1:
            row = col.row()
            row.alert = True
            row.label(text=f"{fmt(total - p['budget'] * 3600, False)} over the {p['budget']:g}h quoted", icon='ERROR')
        else:
            col.progress(factor=used, text=text)
    if rate:
        col.label(text=f"{money(total, rate)} at {prefs().currency}{rate:g}/h")


def draw_today(layout):
    p, s, today = prefs(), T.stats(), T.today()
    col = layout.column(align=True)
    if p.daily_goal:
        done = today / 3600 / p.daily_goal
        text = f"Today {fmt(today, False)}" + (", goal reached" if done >= 1 else f" of {p.daily_goal:g}h")
        col.progress(factor=min(1.0, done), text=text)
    else:
        col.label(text=f"Today {fmt(today, False)}")
    if p.show_game:
        reached = bool(p.daily_goal) and today >= p.daily_goal * 3600
        days = s["streak"] + reached
        level, title, progress, _left = lg.level((s["sum"] + T.session()) / 3600)
        col.progress(factor=progress, text=f"Level {level}: {title}")
        if days and p.daily_goal:
            col.label(text=f"{days} day streak", icon='FUND')


def draw_tools(layout):
    row = layout.row(align=True)
    row.operator("timelender.report", text="Report", icon='GRAPH')
    row.operator("timelender.export", text="Export", icon='EXPORT')
    row.menu("TIMELENDER_MT_more", text="", icon='DOWNARROW_HLT')


class TIMELENDER_MT_more(bpy.types.Menu):
    bl_idname = "TIMELENDER_MT_more"
    bl_label = "TimeLender"

    def draw(self, context):
        layout = self.layout
        layout.operator("timelender.adjust", icon='PLUS', text="Add or Remove Time...")
        layout.operator("timelender.restart", icon='LOOP_BACK', text="Restart From Zero...")
        layout.separator()
        layout.operator("preferences.addon_show", icon='PREFERENCES', text="Settings...").module = __package__


class _Main:
    bl_label = "TimeLender"

    def draw(self, context):
        layout = self.layout
        if not T.opened:
            layout.label(text="Starting...")
            return
        draw_clock(layout)
        draw_project(layout, context)
        layout.separator(factor=0.5)
        draw_today(layout)
        draw_tools(layout)


class TIMELENDER_PT_popover(_Main, bpy.types.Panel):
    bl_idname = "TIMELENDER_PT_popover"
    bl_space_type = 'TOPBAR'
    bl_region_type = 'HEADER'
    bl_options = {'INSTANCED'}
    bl_ui_units_x = 13


class _Sidebar:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "TimeLender"


class TIMELENDER_PT_sidebar(_Sidebar, _Main, bpy.types.Panel):
    bl_idname = "TIMELENDER_PT_sidebar"

    def draw(self, context):
        tr.note_drawn('SIDEBAR')
        super().draw(context)


class TIMELENDER_PT_week(_Sidebar, bpy.types.Panel):
    bl_idname = "TIMELENDER_PT_week"
    bl_label = "Last 7 Days"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return T.opened

    def draw(self, context):
        s, today = T.stats(), datetime.date.today()
        days = [today - datetime.timedelta(days=n) for n in range(6, -1, -1)]
        hours = [T.today() if d == today else s["days"].get(d.isoformat(), 0.0) for d in days]
        top = max(max(hours), prefs().daily_goal * 3600, 1.0)
        col = self.layout.column(align=True)
        for d, h in zip(days, hours):
            split = col.split(factor=0.2, align=True)
            split.label(text=d.strftime("%a"))
            split.progress(factor=max(0.0, h) / top, text=fmt(h, False) if h >= 60 else "")
        col.separator()
        col.label(text=f"Total {fmt(sum(hours), False)}")
        if prefs().show_game and s["best"]:
            col.label(text=f"Best day ever {fmt(max(s['best'], T.today()), False)}", icon='SOLO_ON')


class TIMELENDER_PT_projects(_Sidebar, bpy.types.Panel):
    bl_idname = "TIMELENDER_PT_projects"
    bl_label = "Recent Projects"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return T.opened

    def draw(self, context):
        rows = T.stats()["projects"]
        col = self.layout.column(align=True)
        if not rows:
            col.label(text="Nothing logged yet")
        for p in rows:
            split = col.split(factor=0.65)
            split.label(text=p["name"])
            sub = split.row()
            sub.alignment = 'RIGHT'
            sub.label(text=fmt(p["seconds"], False))


# ─────────────────────────────────────────────
#  Status bar / top bar widget
# ─────────────────────────────────────────────

def draw_widget(layout):
    if not T.opened:
        return
    running = T.clock.state == ck.RUNNING
    row = layout.row(align=True)
    row.alert = T.clock.nudge()
    row.operator("timelender.toggle", text="", icon='PAUSE' if running else 'PLAY')
    sub = row.row(align=True)
    sub.active = running or T.clock.nudge()
    sub.popover(panel="TIMELENDER_PT_popover", text=fmt(T.total(), prefs().show_seconds),
                icon='QUESTION' if T.clock.offer else 'TIME')


def draw_statusbar(self, context):
    if prefs().location == 'STATUSBAR':
        tr.note_drawn('STATUSBAR', context)
        draw_widget(self.layout)


def draw_topbar(self, context):
    location = prefs().location
    # The top bar is two header regions; only the right one is aligned 'RIGHT'.
    side = 'TOPBAR_RIGHT' if context.region.alignment == 'RIGHT' else 'TOPBAR_LEFT'
    if location == side:
        tr.note_drawn('TOPBAR', context)
        self.layout.separator()
        draw_widget(self.layout)


CLASSES = (
    tr.TIMELENDER_OT_probe,
    TIMELENDER_OT_toggle,
    TIMELENDER_OT_pause,
    TIMELENDER_OT_restart,
    TIMELENDER_OT_offer,
    TIMELENDER_OT_adjust,
    TIMELENDER_OT_project,
    TIMELENDER_OT_export,
    TIMELENDER_OT_report,
    TIMELENDER_AP_preferences,
    TIMELENDER_MT_more,
    TIMELENDER_PT_popover,
    TIMELENDER_PT_sidebar,
    TIMELENDER_PT_week,
    TIMELENDER_PT_projects,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.WindowManager.timelender_task = StringProperty(
        name="Task", description="What you are working on. It becomes a column in the timesheet",
        get=_task_get, set=_task_set, search=_task_search)
    bpy.types.STATUSBAR_HT_header.append(draw_statusbar)
    bpy.types.TOPBAR_HT_upper_bar.append(draw_topbar)


def unregister():
    bpy.types.TOPBAR_HT_upper_bar.remove(draw_topbar)
    bpy.types.STATUSBAR_HT_header.remove(draw_statusbar)
    del bpy.types.WindowManager.timelender_task
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
