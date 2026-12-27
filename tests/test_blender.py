"""File handling inside Blender, without a window.

    python3 tests/test_blender.py            (with the `bpy` wheel)
    blender -b --factory-startup -P tests/test_blender.py
"""
import os
import sys
import tempfile
import time as real_time
import types
import unittest

import bpy
import addon_utils  # noqa: E402  (importable once bpy is)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.TemporaryDirectory()
os.environ["TIMELENDER_DATA"] = os.path.join(TMP.name, "data")
os.symlink(ROOT, os.path.join(TMP.name, "timelender"), target_is_directory=True)
sys.path.insert(0, TMP.name)
addon_utils.enable("timelender", default_set=True)
from timelender import clock as ck, ledger as lg, tracker as tr, ui  # noqa: E402


class FakeTime:
    """Stands in for the time module inside tracker.py."""
    now = 1000.0
    offset = 1.78e9
    monotonic = classmethod(lambda c: c.now)
    time = classmethod(lambda c: c.offset + c.now)
    process_time = classmethod(lambda c: c.now)
    perf_counter = staticmethod(real_time.perf_counter)
    strftime = staticmethod(real_time.strftime)


tr.time = FakeTime
active = True
tr.Tracker._user_active = lambda self, wm: active


def work(seconds, busy=True):
    """The first tick, or a save, starts the clock; each later second counts."""
    global active
    active = busy
    for _ in range(seconds):
        FakeTime.now += 1
        tr.T.tick(FakeTime.now, FakeTime.time(), FakeTime.now)


def total():
    return round(tr.T.total())


class FileTest(unittest.TestCase):
    n = 0

    def setUp(self):
        FileTest.n += 1
        self.dir = os.path.join(TMP.name, f"t{self.n}")
        os.makedirs(self.dir)
        os.environ["TIMELENDER_DATA"] = os.path.join(self.dir, "data")
        tr.enable()
        self.addCleanup(tr.disable)
        self.new()
        self.assertTrue(tr.T.opened)

    def path(self, name):
        return os.path.join(self.dir, name)

    def save(self, name, **kw):
        bpy.ops.wm.save_as_mainfile(filepath=self.path(name), **kw)

    def open(self, name):
        bpy.ops.wm.open_mainfile(filepath=self.path(name))

    def new(self):
        bpy.ops.wm.read_homefile()

    def crash(self):
        """Blender dies: nothing gets to clean up."""
        tr.T.ledger.close()
        tr.T.__init__()

    def test_save_and_reopen(self):
        work(61)
        self.save("bracket_v02.blend")
        self.assertEqual(tr.T.project["name"], "bracket")
        self.new()
        self.assertEqual(total(), 0)
        self.open("bracket_v02.blend")
        self.assertEqual(total(), 60)
        work(31)
        self.assertEqual(total(), 90)

    def test_quit_without_saving_keeps_time(self):
        self.save("a.blend")
        work(100)
        self.new()
        self.open("a.blend")
        self.assertEqual(total(), 100)

    def test_crash_costs_at_most_one_flush(self):
        self.save("a.blend")
        work(301)
        self.crash()
        self.open("a.blend")
        self.assertGreaterEqual(total(), 270)

    def test_file_never_saved_since_install(self):
        # A file from before the add-on, worked on and closed without saving.
        tr.disable()
        self.save("old.blend")
        tr.enable()
        self.open("old.blend")
        work(61)
        self.open("old.blend")
        self.assertEqual(total(), 60)

    def test_idle_time_never_reaches_the_ledger(self):
        self.save("a.blend")
        work(60)
        work(1000, busy=False)
        self.assertEqual(tr.T.clock.state, ck.WAITING)
        self.assertEqual(total(), 60)
        work(1)
        self.assertEqual(tr.T.clock.offer.kind, 'AWAY')
        bpy.ops.timelender.offer(accept=True)
        self.assertEqual(total(), 60 + 1001)

    def test_versions_share_a_project_and_unrelated_files_do_not(self):
        work(61)
        self.save("a_v1.blend")
        self.save("a_v2.blend")
        work(60)
        self.save("a_v2.blend")
        self.open("a_v1.blend")
        self.assertEqual(total(), 120)
        self.new()
        self.save("b.blend")
        self.assertEqual(total(), 0)

    def test_restart(self):
        work(61)
        self.save("t.blend")
        old = tr.T.project["id"]
        bpy.ops.timelender.restart()
        self.assertEqual((total(), tr.T.clock.state), (0, ck.PAUSED))
        self.open("t.blend")            # not saved after the restart: still restarted
        self.assertEqual(total(), 0)
        work(11)
        self.save("t.blend")
        self.new()
        self.open("t.blend")
        self.assertEqual(total(), 10)
        self.assertEqual(round(tr.T.ledger.total(old)), 60)

    def test_legacy_file(self):
        tr.disable()
        bpy.context.scene.tl_elapsed = 5000
        self.save("legacy.blend")
        tr.enable()
        self.open("legacy.blend")
        self.assertEqual(total(), 5000)
        work(11)
        self.save("legacy.blend")
        self.open("legacy.blend")
        self.assertEqual(total(), 5010)

    def test_other_machine(self):
        work(61)
        self.save("a.blend")
        os.environ["TIMELENDER_DATA"] = self.path("machine2")
        self.crash()
        self.open("a.blend")
        self.assertEqual(total(), 60)
        work(31)
        self.save("a.blend")
        os.environ["TIMELENDER_DATA"] = self.path("data")
        self.crash()
        self.open("a.blend")
        self.assertEqual(total(), 90)

    def test_startup_file_does_not_infect_new_files(self):
        work(61)
        self.save("a.blend")
        self.assertTrue(bpy.context.scene.tl_data)
        text = bpy.context.scene.tl_data
        self.new()
        bpy.context.scene.tl_data = text        # as if stored in startup.blend
        tr.T.open_file()
        self.assertEqual(total(), 0)

    def test_every_scene_and_hostile_data(self):
        bpy.data.scenes.new("Two")
        work(61)
        self.save("a.blend")
        self.assertEqual(len({s.tl_data for s in bpy.data.scenes}), 1)
        self.assertEqual({s.tl_elapsed for s in bpy.data.scenes}, {60})
        for bad in ("{", "[]", '{"project": 5}', '{"project":"x","time":{"m":"no"}}', '{"project":"x","time":3}'):
            self.assertEqual(tr._parse(bad), {}, bad)

    def test_save_works_when_ledger_is_locked(self):
        import sqlite3
        work(61)
        self.save("a.blend")
        other = sqlite3.connect(tr.T.ledger.path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        work(20)
        self.save("a.blend")
        self.assertIn(tr.T.project["id"], bpy.context.scene.tl_data)
        other.execute("ROLLBACK")
        other.close()
        work(31)
        self.assertEqual(total(), 111)

    def test_unwritable_history(self):
        blocker = self.path("file")
        open(blocker, "w").close()
        os.environ["TIMELENDER_DATA"] = os.path.join(blocker, "nope")
        self.crash()
        self.new()
        self.assertIn("not saved", tr.T.problem)
        work(31)
        self.save("a.blend")
        self.new()
        self.open("a.blend")
        self.assertEqual(total(), 30)

    def test_sleep_and_blocking_work(self):
        self.save("a.blend")
        work(10)
        FakeTime.now += 600                     # main loop held, CPU busy: a render
        tr.T.tick(FakeTime.now, FakeTime.time(), FakeTime.now)
        self.assertEqual(total(), 610)
        cpu = FakeTime.now
        FakeTime.now += 7200                    # nothing happened at all: asleep
        global active
        active = False
        tr.T.tick(FakeTime.now, FakeTime.time(), cpu)
        self.assertEqual((total(), tr.T.clock.state), (610, ck.WAITING))
        tr.T._cpu = FakeTime.now

    def test_tasks_adjust_export(self):
        self.save("a.blend")
        work(60)
        bpy.context.window_manager.timelender_task = "supports"
        work(60)
        bpy.ops.timelender.adjust('EXEC_DEFAULT', minutes=10, task="call")
        self.assertEqual(total(), 720)
        bpy.ops.timelender.adjust('EXEC_DEFAULT', minutes=-500, task="")
        self.assertEqual(total(), 0)
        blocks = tr.T.ledger.blocks()
        self.assertEqual([(b["task"], b["kind"], round(b["seconds"])) for b in blocks],
                         [("", "work", 60), ("supports", "work", 60), ("call", "manual", 600), ("", "manual", -720)])
        out = self.path("o.csv")
        self.assertEqual(bpy.ops.timelender.export('EXEC_DEFAULT', filepath=out, scope='ALL'), {'FINISHED'})
        self.assertTrue(os.path.getsize(out))

    def test_changing_the_history_folder_keeps_the_total(self):
        self.save("a.blend")
        work(60)
        os.environ["TIMELENDER_DATA"] = self.path("elsewhere")
        tr.reconnect()
        self.assertEqual(total(), 60)
        work(11)
        self.assertEqual(total(), 70)

    def test_register_cycle(self):
        for _ in range(3):
            addon_utils.disable("timelender")
            addon_utils.enable("timelender")
        self.assertFalse(hasattr(bpy.types.Scene, "tl_log"))
        tr.enable()


if __name__ == "__main__":
    result = unittest.main(argv=["x"], exit=False).result
    TMP.cleanup()
    sys.stdout.flush()
    os._exit(not result.wasSuccessful())
