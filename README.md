# TimeLender

Counts the time you actually work on each Blender project, by itself.

<img src="docs/popover.png" width="300" alt="The TimeLender popover above the status bar">

Open a file and work. The clock in the status bar starts with your first input, stops when you walk away and leaves the time you were gone out of the count. Click the clock for everything else.

## What it does

- **Automatic.** Starts on input, goes idle after 5 minutes without any, resumes by itself. Renders and bakes count. If you were away but working (sketching, on the phone), press **Count It**.
- **Paused means paused.** But if you forget and work on for 5 minutes, the widget turns red and offers the time back.
- **Nothing gets lost.** Every block of work is logged on disk as you go. A crash costs at most 30 seconds, and quitting without saving costs nothing.
- **Projects, not files.** `bracket_v1.blend` saved as `bracket_v2.blend` is still one project. The total also travels inside the .blend, so work on another computer adds up.
- **For billing.** Client, hourly rate and quoted hours per project, a task per block of work, CSV timesheets.
- **For fun.** Daily goal, streaks, levels, personal best. Can be turned off.
- **Report.** One click opens a page with your days, projects and working hours. It's a local file; the add-on never goes online.

<img src="docs/report.png" width="720" alt="The report: hours per day, projects, and a weekday by hour heatmap">

## Install

Needs Blender 4.2 or newer.

1. Build the zip:
   ```bash
   mkdir -p dist && blender --command extension build --output-dir dist
   ```
2. Drag `dist/timelender-1.0.0.zip` into Blender, or use *Preferences > Get Extensions > Install from Disk*.

Remove the old TimeLender add-on first. Time stored in your files by 0.x is picked up when you open them. Settings start fresh, and the old event log is not shown any more.

## Good to know

- **Made a file from a template or an old project?** It continues that project's clock. Use *Restart From Zero* in the menu next to **Export**. The old hours stay in the reports.
- **History** is one SQLite file next to Blender's settings folders, shared by all Blender versions: `~/.config/blender/timelender` on Linux, `%APPDATA%\Blender Foundation\Blender\timelender` on Windows, `~/Library/Application Support/Blender/timelender` on macOS. You can move it in the preferences.
- **Show Seconds** off makes the clock redraw once a minute instead of once a second.

## How it stays light

Version 0.x kept a modal operator running. Blender postpones autosave while one is active, so **autosave never ran**, and it redrew every editor every second.

Now one timer runs once a second. It takes about 0.3 ms and slows itself down if it ever gets expensive. To see whether you're there, it invokes an operator that returns immediately: Blender hands it the window's last mouse and keyboard event. There is no modal operator, no depsgraph, undo or frame handler, and no thread.

| Blender 4.0, clock running, mouse still, software OpenGL | CPU |
|---|---|
| No add-on | 0.65% of a core |
| TimeLender 0.1 | 56.9% |
| TimeLender 1.0 | 6.9% |
| TimeLender 1.0, seconds hidden | 0.70% |

Software OpenGL makes every redraw expensive; expect less with a real GPU.

## Code

| File | |
|---|---|
| `clock.py` | When time counts. Pure Python |
| `ledger.py` | The SQLite history, goals and levels. Pure Python |
| `report.py` | CSV and HTML. Pure Python |
| `tracker.py` | The timer, the input probe, file handling |
| `ui.py` | Operators, panels, preferences |

```bash
python3 tests/test_core.py
```
```bash
blender -b --factory-startup -P tests/test_blender.py
```

## Credits

- [ActivityWatch / aw-core](https://github.com/ActivityWatch/aw-core) (MPL-2.0): the counting rule in `clock.py` is their heartbeat merge from `aw_transform/heartbeats.py`, rewritten to run live.
- [PhinDev / TimeTracker](https://github.com/PhinDev/TimeTracker) (GPL-3.0) and [blender-wakatime](https://github.com/wakatime/blender-wakatime) (MIT): studied for how they detect activity and name projects. No code was copied.

Licensed under GPL-3.0-or-later.
