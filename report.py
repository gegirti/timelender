# SPDX-License-Identifier: GPL-3.0-or-later
"""Timesheet CSV and the HTML report. No bpy, no network, no dependencies."""

import csv
import datetime
from html import escape

from .ledger import level, streak

DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _local(wall):
    return datetime.datetime.fromtimestamp(wall)


def write_csv(path, blocks, default_rate):
    # utf-8-sig: Excel only recognises UTF-8 with the marker.
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Start", "End", "Project", "Client", "Task", "Type", "Hours", "Rate", "Amount"])
        for b in blocks:
            rate = default_rate if b["rate"] is None else b["rate"]
            hours = round(b["seconds"] / 3600, 4)
            timed = b["kind"] != "manual"
            w.writerow([b["day"], _local(b["start"]).strftime("%H:%M") if timed else "",
                        _local(b["end"]).strftime("%H:%M") if timed else "",
                        b["name"], b["client"], b["task"], b["kind"], hours,
                        rate or "", round(hours * rate, 2) if rate else ""])


def _hm(seconds):
    m = max(0, int(round(seconds / 60)))
    return f"{m // 60}h {m % 60:02d}m"


def _by_hour(blocks):
    """{(weekday, hour): seconds}, each block spread evenly over its span."""
    grid = {}
    for b in blocks:
        if b["kind"] == "manual" or b["seconds"] <= 0:
            continue
        start, end = b["start"], max(b["end"], b["start"] + 1)
        density = b["seconds"] / (end - start)
        t = start
        while t < end:
            at = _local(t)
            next_hour = (at.replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)).timestamp()
            stop = min(end, next_hour if next_hour > t else t + 3600)
            key = (at.weekday(), at.hour)
            grid[key] = grid.get(key, 0.0) + (stop - t) * density
            t = stop
    return grid


def _columns(days, today, goal, count=30):
    """Hours per day, last `count` days."""
    dates = [today - datetime.timedelta(days=n) for n in range(count - 1, -1, -1)]
    hours = [max(0.0, days.get(d.isoformat(), 0.0)) / 3600 for d in dates]
    top = max(max(hours), goal, 1.0)
    step = next(s for s in (0.5, 1, 2, 3, 4, 6, 8, 12) if top / s <= 5 or s == 12)
    top = step * -(-top // step)
    w, h, left, foot = 900, 220, 34, 22
    band, bar = (w - left) / count, min(24, (w - left) / count - 8)
    y = lambda v: 10 + (h - 10) * (1 - v / top)
    out = [f'<svg viewBox="0 0 {w} {h + foot}" role="img" aria-label="Hours per day, last {count} days">']
    v = 0
    while v <= top + 1e-9:
        out.append(f'<line class="{"axis" if v == 0 else "grid"}" x1="{left}" x2="{w}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text x="{left - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:g}</text>')
        v += step
    best = max(range(count), key=lambda i: hours[i])
    for i, (d, v) in enumerate(zip(dates, hours)):
        x, top_y = left + i * band + (band - bar) / 2, y(v)
        tip = escape(f"{d:%a %d %b}: {_hm(v * 3600)}", quote=True)
        if v > 0:
            r = min(4, (h - top_y))
            out.append(f'<path class="mark" d="M{x:.1f},{h} V{top_y + r:.1f} Q{x:.1f},{top_y:.1f} {x + r:.1f},{top_y:.1f} '
                       f'H{x + bar - r:.1f} Q{x + bar:.1f},{top_y:.1f} {x + bar:.1f},{top_y + r:.1f} V{h} Z"/>')
            if i == best:
                out.append(f'<text class="ink" x="{x + bar / 2:.1f}" y="{max(9, top_y - 5):.1f}" text-anchor="middle">{v:.1f}h</text>')
        out.append(f'<rect class="hit" x="{left + i * band:.1f}" y="0" width="{band:.1f}" height="{h}" data-tip="{tip}"/>')
        if (count - 1 - i) % 7 == 0:
            at, anchor = (w, "end") if i == count - 1 else (x + bar / 2, "middle")
            out.append(f'<text x="{at:.1f}" y="{h + 16}" text-anchor="{anchor}">{d.day} {d:%b}</text>')
    if goal:
        out.append(f'<line class="goal" x1="{left}" x2="{w}" y1="{y(goal):.1f}" y2="{y(goal):.1f}"/>'
                   f'<text x="{left + 4}" y="{y(goal) - 5:.1f}">Goal {goal:g}h</text>')
    return "".join(out) + "</svg>"


def _heat(grid):
    """Weekday by hour of day; one hue, light to dark."""
    top = max(grid.values(), default=0) or 1
    cell_w, cell_h, left = 35, 24, 44
    out = [f'<svg viewBox="0 0 {left + 24 * cell_w} {7 * cell_h + 22}" role="img" aria-label="Hours by weekday and time of day">']
    for d in range(7):
        out.append(f'<text x="{left - 8}" y="{d * cell_h + 16}" text-anchor="end">{DAY_NAMES[d]}</text>')
        for hr in range(24):
            v = grid.get((d, hr), 0)
            step = 0 if v < 60 else 1 + min(4, int(v / top * 5))
            out.append(f'<rect class="h{step}" x="{left + hr * cell_w}" y="{d * cell_h}" width="{cell_w - 2}" '
                       f'height="{cell_h - 2}" rx="3" data-tip="{DAY_NAMES[d]} {hr:02d}:00, {_hm(v)} in total"/>')
    for hr in range(0, 24, 3):
        out.append(f'<text x="{left + hr * cell_w}" y="{7 * cell_h + 14}">{hr:02d}:00</text>')
    return "".join(out) + "</svg>"


def _projects(blocks, default_rate, currency):
    rows = {}
    for b in blocks:
        r = rows.setdefault(b["project"], {"name": b["name"], "client": b["client"], "seconds": 0.0, "days": set(),
                                           "last": "", "rate": default_rate if b["rate"] is None else b["rate"]})
        r["seconds"] += b["seconds"]
        r["days"].add(b["day"])
        r["last"] = max(r["last"], b["day"])
    rows = sorted(rows.values(), key=lambda r: -r["seconds"])
    top = max((r["seconds"] for r in rows), default=0) or 1
    paid = any(r["rate"] for r in rows)
    out = ['<table><thead><tr><th>Project</th><th>Client</th><th class="bar">Hours</th><th></th>'
           '<th class="n">Days</th>' + ('<th class="n">Amount</th>' if paid else '') + '<th class="n">Last worked</th></tr></thead><tbody>']
    for r in rows:
        seconds = max(0.0, r["seconds"])
        amount = f'{escape(currency)}{seconds / 3600 * r["rate"]:,.2f}' if r["rate"] else "–"
        out.append(f'<tr><td>{escape(r["name"])}</td><td>{escape(r["client"])}</td>'
                   f'<td class="bar"><i style="width:{seconds / top * 100:.1f}%"></i></td><td class="n">{_hm(seconds)}</td>'
                   f'<td class="n">{len(r["days"])}</td>' + (f'<td class="n">{amount}</td>' if paid else '')
                   + f'<td class="n">{r["last"]}</td></tr>')
    return "".join(out) + "</tbody></table>"


def _recent(blocks, count=25):
    out = ['<table><thead><tr><th>Date</th><th>Time</th><th>Project</th><th>Task</th><th class="n">Worked</th></tr></thead><tbody>']
    for b in reversed(blocks[-count:]):
        span = "added by hand" if b["kind"] == "manual" else f'{_local(b["start"]):%H:%M}–{_local(b["end"]):%H:%M}'
        sign = "−" if b["seconds"] < 0 else ""
        out.append(f'<tr><td>{b["day"]}</td><td>{span}</td><td>{escape(b["name"])}</td><td>{escape(b["task"])}</td>'
                   f'<td class="n">{sign}{_hm(abs(b["seconds"]))}</td></tr>')
    return "".join(out) + "</tbody></table>"


def html(blocks, rate=0.0, currency="$", goal=0.0, game=True, now=None):
    now = now or datetime.datetime.now()
    today = now.date()
    days = {}
    for b in blocks:
        days[b["day"]] = days.get(b["day"], 0.0) + b["seconds"]
    total = sum(days.values())
    month = sum(v for d, v in days.items() if d.startswith(f"{today:%Y-%m}"))
    earned = sum(b["seconds"] / 3600 * (rate if b["rate"] is None else b["rate"])
                 for b in blocks if b["day"].startswith(f"{today:%Y-%m}"))
    tiles = [("All time", _hm(total)), ("This month", _hm(month))]
    if earned > 0:
        tiles.append(("Earned in month", f"{currency}{earned:,.0f}"))
    if days:
        tiles.append(("Average day", _hm(total / len(days))))
    if game and days:
        best = max(days, key=days.get)
        tiles.append(("Best day", _hm(days[best])))
        if goal:
            run = streak(days, goal * 3600, today)
            tiles.append(("Streak", f"{run} day{'s' * (run != 1)}"))
        n, title, _progress, _left = level(total / 3600)
        tiles.append((title, f"Level {n}"))
    body = "".join(f'<div class="tile"><span>{escape(k)}</span><b>{escape(v)}</b></div>' for k, v in tiles)
    if not blocks:
        body += "<p>No work logged yet.</p>"
    return (_PAGE.replace("@TILES@", body).replace("@DAYS@", _columns(days, today, goal))
            .replace("@HEAT@", _heat(_by_hour(blocks))).replace("@PROJECTS@", _projects(blocks, rate, currency))
            .replace("@RECENT@", _recent(blocks)).replace("@NOW@", f"{now:%d %b %Y, %H:%M}"))


def write_html(path, blocks, **options):
    with open(path, "w", encoding="utf-8") as f:
        f.write(html(blocks, **options))


_PAGE = """<!DOCTYPE html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TimeLender report</title>
<style>
:root{color-scheme:light dark;--page:#f9f9f9;--card:#fff;--ink:#191919;--dim:#666;--grid:#e7e7e7;--axis:#c2c2c2;
--mark:#257de0;--h0:#efefef;--h1:#cce3fd;--h2:#9dc8f7;--h3:#519ced;--h4:#2370cd;--h5:#0f4a96}
@media(prefers-color-scheme:dark){:root{--page:#0b0b0b;--card:#191919;--ink:#efefef;--dim:#9c9c9c;--grid:#303030;--axis:#474747;
--mark:#338ced;--h0:#262626;--h1:#0e3d7e;--h2:#1757ac;--h3:#257de0;--h4:#6aabf1;--h5:#b6d5f8}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1000px;margin:0 auto;padding:32px 20px 64px}h1{font-size:22px;margin:0}h2{font-size:15px;margin:0 0 14px}
header p{margin:2px 0 22px;color:var(--dim)}section{background:var(--card);border-radius:10px;padding:20px;margin-top:16px;overflow-x:auto}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:12px}
.tile{background:var(--card);border-radius:10px;padding:14px 12px}.tile span{display:block;color:var(--dim);font-size:12px}.tile b{font-size:20px;font-weight:600;white-space:nowrap}
svg{display:block;width:100%;min-width:640px;height:auto}svg text{font-size:11px;fill:var(--dim)}svg text.ink{fill:var(--ink)}
.grid{stroke:var(--grid)}.axis{stroke:var(--axis)}.goal{stroke:var(--dim);stroke-width:1.5;stroke-dasharray:6 4}
.mark{fill:var(--mark)}.hit{fill:transparent}.hit:hover{fill:var(--ink);fill-opacity:.06}
.h0{fill:var(--h0)}.h1{fill:var(--h1)}.h2{fill:var(--h2)}.h3{fill:var(--h3)}.h4{fill:var(--h4)}.h5{fill:var(--h5)}
table{border-collapse:collapse;width:100%}th{text-align:left;font-weight:500;color:var(--dim);font-size:12px}
th,td{padding:7px 10px 7px 0;border-bottom:1px solid var(--grid)}.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.bar{width:28%}td.bar i{display:block;height:12px;min-width:2px;background:var(--mark);border-radius:0 4px 4px 0}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--card);padding:5px 9px;border-radius:6px;font-size:12px;opacity:0}
</style>
<main><header><h1>TimeLender report</h1><p>@NOW@. Made on this computer; nothing was sent anywhere.</p></header>
<div class="tiles">@TILES@</div>
<section><h2>Hours per day, last 30 days</h2>@DAYS@</section>
<section><h2>Projects</h2>@PROJECTS@</section>
<section><h2>When you work: hours by weekday and time of day</h2>@HEAT@</section>
<section><h2>Latest blocks of work</h2>@RECENT@</section>
</main><div id="tip"></div>
<script>
const tip=document.getElementById('tip');
addEventListener('pointermove',e=>{const t=e.target.dataset&&e.target.dataset.tip;tip.style.opacity=t?1:0;
if(t){tip.textContent=t;tip.style.left=Math.min(e.clientX+12,innerWidth-tip.offsetWidth-8)+'px';tip.style.top=e.clientY+14+'px'}});
</script></html>
"""
