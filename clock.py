# SPDX-License-Identifier: GPL-3.0-or-later
"""The timing state machine. Pure Python: no bpy, no I/O, no hidden clocks.

Time is only *confirmed* when activity follows it within the idle timeout. The
stretch since the last activity is *pending*: it is shown live, but it reaches
the ledger only once the next activity proves you were still there. Going idle
simply drops it, so there is nothing to refund afterwards.

This is the heartbeat/"pulsetime" merge used by ActivityWatch
(aw-core, aw_transform/heartbeats.py, MPL-2.0), restated as an online algorithm.
"""

import datetime

PAUSED = 'PAUSED'      # by the user; stays until they press start
WAITING = 'WAITING'    # armed: the next activity starts a new block
RUNNING = 'RUNNING'

MAX_OFFER = 4 * 3600   # an absence longer than this is not "forgot to track"
MIN_OFFER = 60
NUDGE_AFTER = 5 * 60   # work done while paused before we say something


def _day(wall):
    return datetime.date.fromtimestamp(wall)


class Block:
    """One contiguous stretch of work."""
    __slots__ = ("start", "end", "seconds", "row")

    def __init__(self, wall):
        self.start = self.end = wall
        self.seconds = 0.0
        self.row = None     # ledger row id, set once written


class Offer:
    """Uncounted time the user may want back."""
    __slots__ = ("start", "seconds", "kind")

    def __init__(self, start, seconds, kind):
        self.start, self.seconds, self.kind = start, seconds, kind


class Clock:
    def __init__(self, state=WAITING):
        self.state = state
        self.block = None       # current Block while RUNNING
        self.closed = []        # finished blocks the owner still has to store
        self.offer = None       # Offer or None
        self._anchor = 0.0      # monotonic time of the last confirmed activity
        self._away = None       # (monotonic, wall) when idling began
        self._paused_from = None

    # -- reading ----------------------------------------------------------

    def pending(self, mono):
        return max(0.0, mono - self._anchor) if self.state == RUNNING else 0.0

    def live(self, mono):
        """Seconds in the current block, including the unconfirmed tail."""
        return self.block.seconds + self.pending(mono) if self.block else 0.0

    def nudge(self):
        return (self.state == PAUSED and self.offer is not None
                and self.offer.seconds >= NUDGE_AFTER)

    # -- transitions ------------------------------------------------------

    def start(self, mono, wall):
        if self.state == RUNNING:
            return
        self.state = RUNNING
        self.block = Block(wall)
        self._anchor = mono
        self._paused_from = None
        if self._away is not None:
            gap = mono - self._away[0]
            if MIN_OFFER <= gap <= MAX_OFFER:
                self.offer = Offer(self._away[1], gap, 'AWAY')
            self._away = None

    def pause(self, mono, wall):
        if self.state == RUNNING:
            self._confirm(mono, wall)
            self._close()
        self.state = PAUSED
        self.offer = self._away = None
        self._paused_from = None

    def finish(self):
        """Close the block at the last confirmed activity (file change, exit)."""
        if self.state == RUNNING:
            self._close()
            self.state = WAITING
        self._away = None

    def suspend(self):
        """The machine slept: nothing after the last activity is real."""
        self.finish()

    def touch(self, mono, wall):
        """Something happened that proves the user is working right now."""
        if self.state == RUNNING:
            self._confirm(mono, wall)
            if _day(wall) != _day(self.block.start):
                # One block never spans two days, so daily totals stay exact.
                self._close()
                self.block = Block(wall)
        elif self.state == WAITING:
            self.start(mono, wall)

    def tick(self, mono, wall, active, timeout):
        """Advance. `timeout` in seconds; 0 disables idle detection."""
        if self.state == PAUSED:
            if active:
                self._work_while_paused(mono, wall, timeout or 300)
        elif active or (self.state == RUNNING and not timeout):
            self.touch(mono, wall)
        elif self.state == RUNNING and mono - self._anchor > timeout:
            self._away = (self._anchor, self.block.end)
            self._close()
            self.state = WAITING

    # -- internals --------------------------------------------------------

    def _confirm(self, mono, wall):
        self.block.seconds += max(0.0, mono - self._anchor)
        self.block.end = max(wall, self.block.start)
        self._anchor = mono

    def _close(self):
        if self.block.seconds >= 1.0:
            self.closed.append(self.block)
        self.block = None

    def _work_while_paused(self, mono, wall, timeout):
        last, self._paused_from = self._paused_from, mono
        if last is None or mono - last > timeout:
            return
        if self.offer is None:
            self.offer = Offer(wall - (mono - last), 0.0, 'PAUSED')
        self.offer.seconds += mono - last
