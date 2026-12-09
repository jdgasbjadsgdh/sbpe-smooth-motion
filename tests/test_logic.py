"""Smoother logic on a fake word-addressed memory (no cffi): the BarSteak
module's rules (between/ahead, snap, new objects, moved since the step,
restore) plus the plugin's own (game-clock calibration, idle when no frame
comes between steps, objects removed between steps)."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from load import shared  # noqa: E402

M = shared()
LAYOUT = types.SimpleNamespace(ID=2, X=4, Y=5)   # Windows: objId +0x8, xmp +0x10, ymp +0x14
PX = M.MP_PER_PX
SNAP = 64 * PX


class Mem(dict):
    """mem[i] = word at 4 * (i + 1); unknown words raise (catches stray reads)."""
    writes = 0

    def __setitem__(self, key, value):
        Mem.writes += 1
        dict.__setitem__(self, key, value)


class World:
    def __init__(self):
        self.mem = Mem()
        self.objs = {}
        self.next = 0x10000

    def add(self, oid, x, y=0):
        a = self.next
        self.next += 0x200
        self.objs[a] = oid
        self.put(a, oid, x, y)
        return a

    def put(self, a, oid=None, x=None, y=None):
        b = (a >> 2) - 1
        if oid is not None:
            dict.__setitem__(self.mem, b + LAYOUT.ID, oid)
        if x is not None:
            dict.__setitem__(self.mem, b + LAYOUT.X, x)
        if y is not None:
            dict.__setitem__(self.mem, b + LAYOUT.Y, y)

    def remove(self, a):
        b = (a >> 2) - 1
        del self.objs[a]
        for i in (LAYOUT.ID, LAYOUT.X, LAYOUT.Y):
            dict.__delitem__(self.mem, b + i)

    def x(self, a):
        return self.mem[(a >> 2) - 1 + LAYOUT.X]

    def y(self, a):
        return self.mem[(a >> 2) - 1 + LAYOUT.Y]

    def raw(self):
        out = []
        for a, oid in self.objs.items():
            out += [oid, a]
        return out


def smoother(world):
    return M.Smoother(world.mem, LAYOUT)


def warm(sm, w, a, v, last=1000, steps=10, dt=10, between=True, ahead=False):
    """`steps` steps of `dt` ms moving object `a` by v*dt, each seen 0.25 ms
    after the step, each followed (if `between`) by one frame 5 ms later."""
    for _ in range(steps):
        last += dt
        w.put(a, x=w.x(a) + v * dt)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        sm.apply(last + 0.25, ahead)
        sm.restore()
        if between:
            sm.frame(last, w.raw(), last + 5.25, SNAP)
            sm.apply(last + 5.25, ahead)
            sm.restore()
    return last


class Between(unittest.TestCase):
    def setUp(self):
        self.w = World()
        self.a = self.w.add(7, 100 * PX)
        self.sm = smoother(self.w)
        self.last = warm(self.sm, self.w, self.a, 30 * PX // 10)   # 30 px per 10 ms step

    def test_active_after_frames_between_steps(self):
        self.assertTrue(self.sm.active)
        self.assertAlmostEqual(self.sm.offset, 0.25)

    def test_drawn_one_step_behind(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        self.assertEqual(sm.apply(self.last + 5.25, False), 1)    # alpha 0.5
        self.assertEqual(w.x(a), x - 30 * PX + 15 * PX)
        sm.restore()
        self.assertEqual(w.x(a), x)

    def test_step_frame_starts_at_previous_position(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        sm.apply(self.last + 0.25, False)                          # alpha 0
        self.assertEqual(w.x(a), x - 30 * PX)
        sm.restore()

    def test_alpha_clamped_at_one_draws_as_is(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        self.assertEqual(sm.apply(self.last + 40, False), 0)
        self.assertEqual(w.x(a), x)

    def test_ahead(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        sm.apply(self.last + 5.25, True)
        self.assertEqual(w.x(a), x + 15 * PX)
        sm.restore()
        self.assertEqual(w.x(a), x)

    def test_vertical(self):
        w, sm = self.w, self.sm
        b = w.add(8, 0, 500 * PX)
        last = self.last + 10
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        w.put(b, y=480 * PX)
        last += 10
        w.put(self.a, x=w.x(self.a) + 30 * PX)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        sm.apply(last + 5.25, False)
        self.assertEqual(w.y(b), 490 * PX)
        sm.restore()
        self.assertEqual(w.y(b), 480 * PX)

    def test_restore_leaves_a_position_someone_else_changed(self):
        w, a, sm = self.w, self.a, self.sm
        sm.apply(self.last + 5.25, False)
        w.put(a, x=12345)
        sm.restore()
        self.assertEqual(w.x(a), 12345)

    def test_apply_twice_never_stacks(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        sm.apply(self.last + 5.25, False)
        sm.apply(self.last + 5.25, False)
        self.assertEqual(w.x(a), x - 15 * PX)
        sm.restore()
        self.assertEqual(w.x(a), x)

    def test_moved_since_the_step_drawn_as_is(self):
        w, a, sm = self.w, self.a, self.sm
        w.put(a, x=w.x(a) + PX)        # e.g. a server update between steps
        x = w.x(a)
        sm.frame(self.last, w.raw(), self.last + 5.25, SNAP)
        self.assertEqual(sm.apply(self.last + 5.25, False), 0)
        self.assertEqual(w.x(a), x)

    def test_other_object_at_the_same_address_drawn_as_is(self):
        w, a, sm = self.w, self.a, self.sm
        w.put(a, oid=99)
        w.objs[a] = 99
        sm.frame(self.last, w.raw(), self.last + 5.25, SNAP)
        self.assertEqual(sm.apply(self.last + 5.25, False), 0)

    def test_new_object_drawn_as_is(self):
        w, sm = self.w, self.sm
        last = self.last + 10
        w.put(self.a, x=w.x(self.a) + 30 * PX)
        b = w.add(9, 0)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        sm.apply(last + 5.25, False)
        self.assertEqual(w.x(b), 0)
        sm.restore()

    def test_removed_between_steps_is_not_touched(self):
        w, sm = self.w, self.sm
        b = w.add(9, 0)
        last = warm(sm, w, b, 20, last=self.last, steps=2)
        w.remove(b)                    # its words are gone: any read raises KeyError
        sm.frame(last, w.raw(), last + 5.25, SNAP)
        sm.apply(last + 5.25, False)   # must not read b
        sm.restore()

    def test_jump_over_snap_drawn_as_is(self):
        w, a, sm = self.w, self.a, self.sm
        last = self.last + 10
        w.put(a, x=w.x(a) + SNAP + 1)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        x = w.x(a)
        self.assertEqual(sm.apply(last + 5.25, False), 0)
        self.assertEqual(w.x(a), x)

    def test_jump_of_exactly_snap_is_smoothed(self):
        w, a, sm = self.w, self.a, self.sm
        last = self.last + 10
        w.put(a, x=w.x(a) + SNAP)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        self.assertEqual(sm.apply(last + 5.25, False), 1)
        sm.restore()

    def test_stall_drawn_as_is(self):
        w, a, sm = self.w, self.a, self.sm
        last = self.last + 61
        w.put(a, x=w.x(a) + 10 * PX)
        sm.frame(last, w.raw(), last + 0.25, SNAP)
        self.assertEqual(sm.apply(last + 5.25, False), 0)

    def test_reset_forgets_and_restores(self):
        w, a, sm = self.w, self.a, self.sm
        x = w.x(a)
        sm.apply(self.last + 5.25, False)
        sm.reset()
        self.assertEqual(w.x(a), x)
        self.assertFalse(sm.active)
        self.assertEqual(sm.tracks, {})


class Pacing(unittest.TestCase):
    def test_every_frame_a_step_stays_idle(self):
        w = World()
        a = w.add(1, 0)
        sm = smoother(w)
        Mem.writes = 0
        warm(sm, w, a, 50, steps=100, dt=16, between=False)
        self.assertFalse(sm.active)
        self.assertEqual(Mem.writes, 0)          # the plugin wrote nothing

    def test_turns_idle_when_frames_between_stop(self):
        w = World()
        a = w.add(1, 0)
        sm = smoother(w)
        last = warm(sm, w, a, 50, steps=40)
        self.assertTrue(sm.active)
        last = warm(sm, w, a, 50, last=last, steps=28, between=False)
        self.assertTrue(sm.active)               # 4 of the last 32 still had one
        warm(sm, w, a, 50, last=last, steps=4, between=False)
        self.assertFalse(sm.active)

    def test_needs_some_steps_before_starting(self):
        w = World()
        a = w.add(1, 0)
        sm = smoother(w)
        warm(sm, w, a, 50, steps=8)
        self.assertFalse(sm.active)              # 7 step-to-step intervals seen
        warm(sm, w, a, 50, last=1080, steps=1)
        self.assertTrue(sm.active)


class Clock(unittest.TestCase):
    def test_offset_is_the_smallest_sample(self):
        w = World()
        a = w.add(1, 0)
        sm = smoother(w)
        last = 1000
        for late in (3.0, 0.7, 1.9, 0.4, 2.2):
            last += 14
            w.put(a, x=w.x(a) + 100)
            sm.frame(last, w.raw(), 5000 + last + late, SNAP)
        self.assertAlmostEqual(sm.offset, 5000.4 + M.CLOCK_RELAX_MS)   # one step after the smallest

    def test_offset_follows_a_slower_clock_slowly(self):
        w = World()
        w.add(1, 0)
        sm = smoother(w)
        sm.frame(1000, w.raw(), 1000.0, SNAP)
        for i in range(1, 101):
            sm.frame(1000 + 10 * i, w.raw(), 1000 + 10 * i + 1.0, SNAP)
        self.assertAlmostEqual(sm.offset, 100 * M.CLOCK_RELAX_MS)

    def test_uneven_steps(self):
        # VSync off: steps of 14 ms, a frame between drawn 10.5 ms after the step
        w = World()
        a = w.add(1, 0)
        sm = smoother(w)
        last = 1000
        v = 4    # units per ms
        for _ in range(12):
            last += 14
            w.put(a, x=w.x(a) + v * 14)
            sm.frame(last, w.raw(), last + 0.5, SNAP)
            sm.frame(last, w.raw(), last + 10.5, SNAP)
        x = w.x(a)
        sm.apply(last + 10.5, False)
        self.assertEqual(w.x(a), x - v * 14 + lround(v * 14 * 10.0 / 14))
        sm.restore()


def lround(v):
    return M.lround(v)


class Helpers(unittest.TestCase):
    def test_lround(self):
        self.assertEqual([M.lround(v) for v in (0.5, 1.5, -0.5, -1.5, 2.4, -2.6)], [1, 2, -1, -2, 2, -3])

    def test_barsteak_hosts(self):
        servers = '193.122.239.245'
        self.assertTrue(M.host_is_barsteak('127.0.0.1', servers))
        self.assertTrue(M.host_is_barsteak('193.122.239.245', servers))
        self.assertTrue(M.host_is_barsteak('Example.Org', 'example.org, 10.0.0.2'))
        self.assertFalse(M.host_is_barsteak('us-east.sbmach.com', servers))
        self.assertFalse(M.host_is_barsteak(None, servers))
        self.assertFalse(M.host_is_barsteak('', servers))

    def test_python36_syntax(self):
        # SBPE 1.7.0 runs PyPy 3.6 (its rectbinpack\_rbp.pypy36-pp73-win32.pyd)
        import ast
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'smooth_motion.py')
        with open(path) as f:
            ast.parse(f.read(), path, feature_version=(3, 6))


class ModulePacing(unittest.TestCase):
    """The BarSteak module counts as smoothing only with its jmp into itself at
    both frame-pacing entries."""

    def check(self, code, lo=0x10000000, hi=0x10100000, entry=0x465080):
        mem = {entry + i: b for i, b in enumerate(code)}
        u8 = lambda a: mem[a]                                              # noqa: E731
        i32 = lambda a: int.from_bytes(bytes(mem[a + i] for i in range(4)), 'little', signed=True)  # noqa: E731
        return M.jumps_into(u8, i32, entry, lo, hi)

    def jmp(self, target, entry=0x465080):
        return b'\xe9' + ((target - (entry + 5)) & 0xFFFFFFFF).to_bytes(4, 'little')

    def test_jmp_into_the_module(self):
        self.assertTrue(self.check(self.jmp(0x10001234)))

    def test_jmp_elsewhere(self):
        self.assertFalse(self.check(self.jmp(0x20001234)))
        self.assertFalse(self.check(self.jmp(0x10100000)))

    def test_stock_entry(self):
        self.assertFalse(self.check(bytes.fromhex('5589e557565383ec1c')))

    def test_entries_are_the_hooked_ones(self):
        self.assertEqual(M.MODULE_PACING_ENTRIES, (0x465080, 0x4e09c0))

    def test_not_windows_no_module(self):
        self.assertIsNone(M.barsteak_module_state())


if __name__ == '__main__':
    unittest.main()
