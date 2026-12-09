"""Offline simulation of the stock client loop (fakegame.Game.frame: the step
rule of WorldClient::doTimePasses, usleep to the 10 ms floor, draw, present,
optional VSync) with the plugin loaded by SBPE's manager. Measures how evenly
the player's character moves from one drawn frame to the next, with the plugin
off (the game as shipped) and on. Nothing here ran in the game."""
import os
import statistics
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402

PX = 256
RUN = 0.457 * PX          # units per ms (457 px/s, the measured run speed)


def simulate(mode, frames=1500, vsync_ms=None, draw_ms=1.5, oversleep_ms=1.0, config_extra=''):
    game = fakegame.Game(fakegame.build_ffi())
    fakegame.populate(game, server=60, players=2, per_player=4, mine=0)
    player = game.add(game.mine, 1, 1000 * PX, 500 * PX, RUN, 0)
    sbpe = fakegame.Sbpe(game, config='[plugin_smooth_motion]\nmode = %s\n%s' % (mode, config_extra))
    try:
        p = sbpe.plugin()
        p.clock = lambda: game.now_ms / 1000.0
        p.module_check = lambda: False
        p._settings_at = p._defer_at = -1e9
        drawn, steps, x = [], 0, []
        for i in range(frames):
            stepped, _ = game.frame(sbpe.mgr, draw_ms=draw_ms, oversleep_ms=oversleep_ms, vsync_ms=vsync_ms,
                                    on_draw=lambda g, t: x.append(player.props.xmp))
            drawn.append((game.now_ms, x.pop()))     # on screen when Present returns
            steps += stepped
        return measure(drawn[300:], steps / (game.now_ms - 100000.0) * 1000.0, len(drawn) / (game.now_ms - 100000.0) * 1000.0)
    finally:
        sbpe.close()


def measure(drawn, steps_per_s, frames_per_s):
    """Each frame's character position against the time the frame is on
    screen (Present returns): deviation from steady motion (px) and its speed
    from one shown frame to the next, in run speeds (1 = perfectly even)."""
    lag = statistics.median(t - x / RUN for t, x in drawn)
    dev = max(abs(x - RUN * (t - lag)) for t, x in drawn) / PX
    speeds = [(x1 - x0) / (t1 - t0) / RUN for (t0, x0), (t1, x1) in zip(drawn, drawn[1:])]
    return {'steps/s': steps_per_s, 'frames/s': frames_per_s, 'max px off steady motion': dev,
            'speed per frame min..max (x run speed)': (min(speeds), max(speeds)),
            'frames that repeat the last position': sum(1 for s in speeds if s == 0) / len(speeds)}


@unittest.skipUnless(fakegame.have_cffi(), 'cffi or SBPE cdefs missing')
class Smoothness(unittest.TestCase):
    def check(self, vsync_ms):
        off = simulate('off', vsync_ms=vsync_ms)
        on = simulate('between', vsync_ms=vsync_ms)
        if os.environ.get('SM_VERBOSE'):
            print('\nvsync %s ms\n  off: %s\n  between: %s' % (vsync_ms, off, on))
        self.assertAlmostEqual(off['steps/s'], on['steps/s'], places=6)   # same loop
        self.assertGreater(off['max px off steady motion'], 1.5)
        self.assertLess(on['max px off steady motion'], 0.6)
        self.assertGreater(off['frames that repeat the last position'], 0.4)
        self.assertEqual(on['frames that repeat the last position'], 0)
        if vsync_ms:
            # frames shown a refresh apart: the speed from one to the next stays near run speed
            lo, hi = on['speed per frame min..max (x run speed)']
            self.assertGreater(lo, 0.7)
            self.assertLess(hi, 1.3)
        return off, on

    def test_vsync_off(self):
        self.check(None)

    def test_144hz(self):
        self.check(1000 / 144.0)

    def test_60hz_untouched(self):
        off = simulate('off', vsync_ms=1000 / 60.0)
        on = simulate('between', vsync_ms=1000 / 60.0)
        self.assertEqual(off, on)          # idle: every frame drawn exactly as shipped


if __name__ == '__main__':
    unittest.main()
