# SPDX-License-Identifier: GPL-3.0-or-later
"""TimeLender: automatic work timer for Blender."""

bl_info = {      # Blender 4.0/4.1; newer versions read blender_manifest.toml
    "name": "TimeLender",
    "author": "TimeLender",
    "version": (1, 0, 0),
    "blender": (4, 0, 0),
    "location": "Status Bar, 3D Viewport > Sidebar > TimeLender",
    "description": "Counts the time you actually work on each project",
    "category": "System",
}

import bpy
from bpy.props import IntProperty, StringProperty

if "tracker" in locals():       # "Reload Scripts"
    import importlib
    for _module in (clock, ledger, report, tracker, ui):  # noqa: F821
        importlib.reload(_module)

from . import clock, ledger, report, tracker, ui  # noqa: E402,F401


def register():
    # Travels with the .blend: project id, details and time per machine (JSON).
    bpy.types.Scene.tl_data = StringProperty(name="TimeLender Data", options={'HIDDEN'})
    # Total seconds, as written by TimeLender 0.x.
    bpy.types.Scene.tl_elapsed = IntProperty(name="Elapsed Seconds", default=0, min=0, options={'HIDDEN'})
    ui.register()
    if not bpy.app.background:      # no user, no timing: render farms stay untouched
        tracker.enable()


def unregister():
    tracker.disable()
    ui.unregister()
    del bpy.types.Scene.tl_elapsed
    del bpy.types.Scene.tl_data
