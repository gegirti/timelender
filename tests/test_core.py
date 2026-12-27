"""Clock, ledger and reports. Plain Python: python3 tests/test_core.py"""
import csv
import datetime
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pkg = types.ModuleType("timelender")     # the package without its bpy-importing __init__
pkg.__path__ = [ROOT]
sys.modules.setdefault("timelender", pkg)
from timelender import clock as ck, ledger as lg, report  # noqa: E402

NOON = datetime.datetime(2026, 3, 10, 12).timestamp()
IDLE = 300


class Sim:
    """Drives a Clock second by second."""

    def __init__(self, state=ck.WAITING, wall=NOON):
        self.c, self.t, self.wall0 = ck.Clock(state), 0.0, wall

    wall = property(lambda s: s.wall0 + s.t)

    def run(self, seconds, active, timeout=IDLE):
        for _ in range(int(seconds)):
            self.t += 1
            self.c.tick(self.t, self.wall, active, timeout)

    def counted(self):
        return sum(b.seconds for b in self.c.closed) + (self.c.block.seconds if self.c.block else 0)


class ClockTest(unittest.TestCase):
    def test_waits_for_first_activity(self):
        s = Sim()
        s.run(600, False)
        self.assertEqual((s.c.state, s.counted()), (ck.WAITING, 0))
        s.run(61, True)
        self.assertEqual((s.c.state, s.counted()), (ck.RUNNING, 60))

    def test_short_pause_counts_long_absence_does_not(self):
        s = Sim()
        s.run(61, True)
        s.run(200, False)
        s.run(1, True)
        self.assertEqual(s.counted(), 261)
        s.run(1000, False)
        self.assertEqual((s.c.state, s.counted()), (ck.WAITING, 261))
        s.run(1, True)
        self.assertEqual(s.c.state, ck.RUNNING)
        self.assertEqual((s.c.offer.kind, s.c.offer.seconds), ('AWAY', 1001))
        self.assertEqual(s.counted(), 261)

    def test_live_includes_pending_until_idle(self):
        s = Sim()
        s.run(11, True)
        s.run(100, False)
        self.assertEqual(s.c.live(s.t), 110)
        s.run(300, False)
        self.assertEqual(s.c.live(s.t), 0)

    def test_manual_pause_sticks_and_notices_work(self):
        s = Sim()
        s.run(61, True)
        s.c.pause(s.t, s.wall)
        s.run(200, True)
        self.assertEqual((s.c.state, s.counted(), s.c.nudge()), (ck.PAUSED, 60, False))
        s.run(200, True)
        self.assertTrue(s.c.nudge())
        self.assertEqual((s.c.offer.kind, s.c.offer.seconds), ('PAUSED', 399))

    def test_idle_detection_off(self):
        s = Sim()
        s.run(1, True, 0)
        s.run(5000, False, 0)
        self.assertEqual(s.counted(), 5000)

    def test_sleep_drops_the_tail(self):
        s = Sim()
        s.run(61, True)
        s.run(100, False)
        s.c.suspend()
        s.t += 8 * 3600
        s.run(1, True)
        self.assertEqual(s.counted(), 60)

    def test_long_absence_is_not_offered(self):
        s = Sim()
        s.run(10, True)
        s.run(400, False)
        s.t += 9 * 3600
        s.run(1, True)
        self.assertIsNone(s.c.offer)

    def test_midnight_splits_blocks(self):
        s = Sim(wall=datetime.datetime(2026, 3, 10, 23, 50).timestamp())
        s.run(1200, True)
        days = [lg.day_of(b.start) for b in s.c.closed + [s.c.block]]
        self.assertEqual(days, ["2026-03-10", "2026-03-11"])
        self.assertAlmostEqual(s.counted(), 1199, delta=1)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "sub", "l.sqlite3")
        self.l = self.open()

    def open(self):
        led = lg.Ledger(self.path)
        self.addCleanup(led.close)
        return led

    def block(self, seconds, start=NOON):
        b = ck.Block(start)
        b.seconds, b.end = seconds, start + seconds
        return b

    def test_update_in_place_and_reopen(self):
        p = lg.new_project("a")
        self.l.put_project(p)
        b = self.block(10)
        self.l.write_block(p["id"], b)
        b.seconds = 50
        self.l.write_block(p["id"], b)
        self.assertEqual(self.open().total(p["id"]), 50)
        self.assertEqual(self.l.total(p["id"], skip=b.row), 0)

    def test_two_machines_converge(self):
        other = lg.Ledger(os.path.join(self.dir.name, "other.sqlite3"))
        self.addCleanup(other.close)
        self.l.write_block("p", self.block(100))
        first = self.l.times("p")
        other.merge_times("p", first)
        other.write_block("p", self.block(40))
        back = other.times("p")
        self.l.merge_times("p", back)
        self.assertEqual(self.l.total("p"), 140)
        self.l.merge_times("p", back)                       # same file opened again
        self.assertEqual(self.l.total("p"), 140)
        self.l.merge_times("p", {other.machine: [5, 1.0]})  # an older copy of the file
        self.assertEqual(self.l.total("p"), 140)
        self.assertEqual(other.total("p"), 140)

    def test_locked_by_other_blender_fails_fast(self):
        other = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        t = time.perf_counter()
        with self.assertRaises(sqlite3.OperationalError):
            self.l.write_block("p", self.block(10))
        self.assertLess(time.perf_counter() - t, 0.2)
        self.assertEqual(self.l.total("p"), 0)      # reading still works

    def test_damaged_file_is_kept_aside(self):
        self.l.close()
        for ext in ("-wal", "-shm"):
            if os.path.exists(self.path + ext):
                os.remove(self.path + ext)
        with open(self.path, "wb") as f:
            f.write(b"not a database, sorry" * 500)
        led = self.open()
        self.assertIn("damaged", led.problem)
        self.assertEqual(led.total("p"), 0)
        self.assertTrue(any("damaged" in n for n in os.listdir(os.path.dirname(self.path))))

    def test_streak(self):
        today = datetime.date(2026, 3, 10)
        days = {"2026-03-09": 7200, "2026-03-08": 7200, "2026-03-06": 7200}
        self.assertEqual(lg.streak(days, 7200, today), 2)
        self.assertEqual(lg.streak({**days, "2026-03-10": 7200}, 7200, today), 3)
        self.assertEqual(lg.streak({}, 0, today), 0)
        del days["2026-03-09"]              # yesterday was missed: only today is forgiven
        self.assertEqual((lg.streak(days, 7200, today), lg.streak_before(days, 7200, today)), (0, 0))

    def test_level_and_period(self):
        self.assertEqual(lg.level(0)[:3], (1, "Default Cube", 0))
        self.assertEqual(lg.level(9.0)[0], 4)
        self.assertEqual(lg.level(1e6)[1], "Render Legend")
        self.assertEqual(lg.period('LAST_MONTH', datetime.date(2026, 1, 5)), ("2025-12-01", "2025-12-31"))
        self.assertEqual(lg.period('WEEK', datetime.date(2026, 3, 11)), ("2026-03-09", "2026-03-11"))


class ReportTest(unittest.TestCase):
    def blocks(self):
        led = lg.Ledger(":memory:")
        self.addCleanup(led.close)
        p = {**lg.new_project("<b>Dragon & Co"), "rate": 40.0, "client": "Ünal"}
        led.put_project(p)
        for start, sec, kind in ((NOON, 5400, "work"), (NOON + 9000, -600, "manual")):
            b = ck.Block(start)
            b.seconds, b.end = sec, start + 6000
            led.write_block(p["id"], b, "supports", kind)
        return led.blocks()

    def test_csv(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.csv")
            report.write_csv(path, self.blocks(), 10)
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual((rows[0]["Hours"], rows[0]["Amount"], rows[0]["Client"]), ("1.5", "60.0", "Ünal"))
        self.assertEqual((rows[1]["Start"], rows[1]["Amount"]), ("", "-6.67"))

    def test_html(self):
        page = report.html(self.blocks(), goal=4, now=datetime.datetime(2026, 3, 10, 18))
        self.assertIn("&lt;b&gt;Dragon &amp; Co", page)
        self.assertNotIn("<b>Dragon", page)
        self.assertNotIn("http", page)
        self.assertIn("1h 20m", page)
        report.html([])

    def test_hours_are_conserved(self):
        self.assertAlmostEqual(sum(report._by_hour(self.blocks()).values()), 5400, delta=1)


if __name__ == "__main__":
    unittest.main()
