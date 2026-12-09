"""Extra frames (fps_max), offline: smooth_motion.py loaded by SBPE's real
manager over the fake game (fakegame.Game: the stock Stage::Run, doTimePasses'
step rule and its usleep, Stage::doDraw), with fakegame.FakeNative standing in
for the two game calls the plugin takes on Windows.

The game's side is compared run for run against the same game without the
plugin's frames: every step (when TimePasses goes out, and its elapsed time)
must be identical. Timer model: Windows ticks every 1 ms; Sleep(ms) and a
timer of ms both end on the first tick at or after ms from the call. Nothing
here ran in the game."""
import collections
import os
import statistics
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402

PX = 256
RUN = 0.457 * PX


class Run(object):
    """One game with the plugin; `frames` attaches FakeNative (extra frames)."""

    def __init__(self, config='', frames=True, probe=False, extra_plugins=None):
        self.game = game = fakegame.Game(fakegame.build_ffi())
        fakegame.populate(game, server=60, players=2, per_player=4, mine=0)
        self.player = game.add(game.mine, 1, 1000 * PX, 500 * PX, RUN, 0)
        self.sbpe = fakegame.Sbpe(game, config='[plugin_smooth_motion]\n' + config, probe=probe,
                                  extra_plugins=extra_plugins)
        p = self.p = self.sbpe.plugin()
        p.clock = lambda: game.now_ms / 1000.0
        p.module_check = lambda: False
        p.stats = type(p.stats)(p.clock())
        p._defer_at = p._module_at = p._settings_at = -1e9
        self.native = fakegame.FakeNative(game)
        if frames:
            p.attach_frames(self.native)
        self.drawn = []               # (drawn at, x, extra?)

    def frames(self, n, **kw):
        kw.setdefault('tick_ms', 1.0)
        kw.setdefault('present_ms', 0.1)
        on_draw = kw.pop('on_draw', None)

        def record(g, t):
            self.drawn.append((t, self.player.props.xmp, self.p.extra_frame))
            if on_draw:
                on_draw(g, t)
        for _ in range(n):
            self.game.frame(self.sbpe.mgr, on_draw=record, **kw)
        return self

    def close(self):
        self.sbpe.close()


def summary(run, skip=500):
    """fps, steps/s, smoothness over everything after the first `skip` Runs' frames."""
    g = run.game
    first = len(g.shown) - len(run.drawn) + skip if len(run.drawn) > skip else 0
    shown = g.shown[first:]
    xs = [x for _, x, _ in run.drawn[first:]]
    span = (shown[-1] - shown[0]) / 1000.0
    pairs = list(zip(shown, xs))
    lag = statistics.median(t - x / RUN for t, x in pairs)
    return {'fps': (len(shown) - 1) / span,
            'max px off steady motion': max(abs(x - RUN * (t - lag)) for t, x in pairs) / PX,
            'repeats': sum(1 for a, b in zip(xs, xs[1:]) if a == b) / float(len(xs)),
            'extra': sum(1 for _, _, e in run.drawn[first:] if e)}


@unittest.skipUnless(fakegame.have_cffi(), 'cffi or SBPE cdefs missing')
class ExtraFrames(unittest.TestCase):
    def pair(self, config='', n=3000, **kw):
        """The same game without and with extra frames."""
        stock = Run(config, frames=False)
        ours = Run(config)
        try:
            stock.frames(n, **kw)
            ours.frames(n, **kw)
            return stock, ours
        finally:
            stock.close()
            ours.close()

    def same_traffic(self, stock, ours):
        self.assertEqual(stock.game.step_log, ours.game.step_log)   # every TimePasses: same moment, same dt
        self.assertEqual(stock.game.sent, ours.game.sent)

    def test_300_by_default_vsync_off(self):
        for hires in (True, False):        # pacing on the high-resolution timer, or Sleep(1) and yields
            fakegame.FakeNative.hires = hires
            try:
                stock, ours = self.pair()
            finally:
                fakegame.FakeNative.hires = True
            self.same_traffic(stock, ours)
            a, b = summary(stock), summary(ours)
            self.assertEqual(ours.p.fps_max, 300)
            self.assertAlmostEqual(b['fps'], 300.0, delta=3.0)
            self.assertLess(a['fps'], 170)
            self.assertEqual(b['repeats'], 0)
            self.assertLess(b['max px off steady motion'], 0.6)
            self.assertEqual(ours.p.frames.late_total, 0)
            if os.environ.get('SM_VERBOSE'):
                print('\nhigh-resolution timer: %s\nstock' % hires, a, '\nfps_max 300', b)

    def test_lower_caps(self):
        for cap in (240, 200):
            stock, ours = self.pair('fps_max = %d\n' % cap)
            self.same_traffic(stock, ours)
            self.assertAlmostEqual(summary(ours)['fps'], cap, delta=cap * 0.01)

    def test_zero_is_the_plain_plugin(self):
        stock, ours = self.pair('fps_max = 0\n')
        self.same_traffic(stock, ours)
        self.assertEqual(summary(ours)['extra'], 0)
        self.assertEqual(stock.drawn, ours.drawn)

    def test_out_of_range_is_clamped(self):
        for value, used in (('500', 300), ('-5', 0), ('300', 300), ('120', 120)):
            run = Run('fps_max = %s\n' % value)
            try:
                run.p._bad_fps = None
                if used == int(value):
                    run.p.read_settings(run.p.clock())
                else:
                    with self.assertLogs(level='WARNING') as logs:
                        run.p.read_settings(run.p.clock())
                    self.assertIn('outside 0..300', '\n'.join(logs.output))
                self.assertEqual(run.p.fps_max, used)
                self.assertEqual(run.p.frames.fps_max, used)
            finally:
                run.close()

    def test_slow_drawing(self):
        # 3 ms frames still fit the ~6 ms sleep; 4.5 ms frames (+1 ms reserve) do not and are not started
        for draw_ms, fits in ((3.0, True), (4.5, False)):
            stock, ours = self.pair(draw_ms=draw_ms)
            self.same_traffic(stock, ours)
            self.assertEqual(summary(ours)['extra'] > 0, fits)
            self.assertEqual(ours.p.frames.late, 0)

    def test_vsync_144hz_no_extra_frames(self):
        stock, ours = self.pair(vsync_ms=1000 / 144.0)
        self.same_traffic(stock, ours)
        self.assertEqual(summary(ours)['extra'], 0)
        self.assertEqual(stock.drawn, ours.drawn)

    def test_vsync_60hz_no_extra_frames(self):
        stock, ours = self.pair(vsync_ms=1000 / 60.0)
        self.same_traffic(stock, ours)
        self.assertEqual(stock.drawn, ours.drawn)

    def test_mode_off_no_extra_frames(self):
        stock, ours = self.pair('mode = off\n')
        self.same_traffic(stock, ours)
        self.assertEqual(stock.drawn, ours.drawn)

    def test_draw_time_shared_out(self):
        # Stage::doDraw's dt drives the camera and animations: every frame gets
        # the time since the frame before, never less than 0, and the total is
        # the game's own (the stock dts over the same Runs).
        stock, ours = self.pair()
        g, s = ours.game, stock.game
        dts = [dt for _, dt in g.draw_log]
        self.assertGreaterEqual(min(dts), 0)
        self.assertLessEqual(abs(sum(dts) - sum(dt for _, dt in s.draw_log)), 2)
        extra_dts = [dt for (_, dt), (_, _, e) in zip(g.draw_log, ours.drawn) if e]
        self.assertGreater(min(extra_dts), 0)
        self.assertLessEqual(max(dts), max(dt for _, dt in s.draw_log))

    def test_back_to_the_games_draw_times(self):
        stock, ours = Run(frames=False), Run()
        try:
            stock.frames(1000)
            ours.frames(800)
            self.assertIsNotNone(ours.p.frames.given)
            ours.sbpe.write_config('[plugin_smooth_motion]\nfps_max = 0\n')
            ours.sbpe.mgr.reload()            # SBPE re-reads config.ini; the plugin reads it within 0.5 s
            ours.p._settings_at = -1e9
            ours.frames(200)
            self.assertEqual(ours.p.frames.fps_max, 0)
            self.assertIsNone(ours.p.frames.given)
            self.assertEqual(stock.game.draw_log[-150:], ours.game.draw_log[-150:])
        finally:
            stock.close()
            ours.close()

    def test_late_frames_pause_and_steps_stay(self):
        # 2 % of draws take 9 ms out of the blue. An extra frame that runs
        # into the game's wake-up time pauses extra frames (2 s, then longer).
        import random

        def spikes():
            rnd = random.Random(5)
            return lambda: 9.0 if rnd.random() < 0.02 else 1.5
        stock = Run(frames=False)
        ours = Run()
        try:
            stock.frames(3000, draw_ms=spikes())
            ours.frames(3000, draw_ms=spikes())
            # A spike in any frame (the game's own too) lengthens a step; the two
            # runs' spikes fall on different frames, so compare how many steps
            # came late: at most one more per late extra frame.
            late = ours.p.frames.late_total
            dts1 = [e for _, e in stock.game.step_log]
            dts2 = [e for _, e in ours.game.step_log]
            usual = collections.Counter(dts1).most_common(1)[0][0]
            long1 = sum(1 for e in dts1 if e > usual)
            long2 = sum(1 for e in dts2 if e > usual)
            if os.environ.get('SM_VERBOSE'):
                print('\nspikes: late extra frames %d; steps longer than %d ms: %d of %d stock, %d of %d with extra frames'
                      % (late, usual, long1, len(dts1), long2, len(dts2)))
            self.assertGreater(late, 0)
            self.assertGreater(ours.p.frames.pause_s, 2.0)
            self.assertLessEqual(long2, long1 + late + 2)
            self.assertAlmostEqual(len(dts2) / float(len(dts1)), 1.0, delta=0.01)
        finally:
            stock.close()
            ours.close()

    def test_other_plugins_get_no_update_callbacks_in_extra_frames(self):
        run = Run(probe=True)
        try:
            run.frames(600)
            seen = collections.Counter(name for name, _ in run.sbpe.refs.seen)
            runs, frames = 600, len(run.drawn)
            self.assertGreater(frames, runs * 1.5)
            self.assertEqual(seen['beforeUpdate'], runs)
            self.assertEqual(seen['afterUpdate'], runs)
            self.assertEqual(seen['onPresent'], frames)     # overlays are drawn on every frame
        finally:
            run.close()

    def test_draw_only_in_extra_frames(self):
        run = Run()
        try:
            def same(before, after):
                self.assertEqual(before, after)
            run.frames(600, check=same)
            self.assertGreater(summary(run, skip=100)['extra'], 0)
        finally:
            run.close()

    def test_barsteak_session_no_extra_frames(self):
        run = Run()
        try:
            run.p.module_check = lambda: True
            run.game.set_host('193.122.239.245')
            run.frames(600)
            self.assertEqual(run.p.state, 'barsteak')
            self.assertEqual(summary(run, skip=100)['extra'], 0)
        finally:
            run.close()

    def test_unload_gives_the_calls_back(self):
        run = Run()
        try:
            run.frames(300)
            self.assertTrue(run.native.attached())
            run.sbpe.write_config('[plugin_smooth_motion]\nenabled = no\n')
            run.sbpe.mgr.reload()
            run.frames(5)
            self.assertFalse(run.native.attached())
            self.assertIsNone(run.sbpe.plugin())
        finally:
            run.close()

    def test_error_in_an_extra_frame(self):
        stock = Run(frames=False)
        ours = Run()
        try:
            stock.frames(1500)
            ours.frames(700)
            original = ours.p.extra_begin

            def broken():
                raise RuntimeError('test')
            ours.p.extra_begin = broken
            with self.assertLogs(level='ERROR'):
                ours.frames(800)
            ours.p.extra_begin = original
            self.assertEqual(ours.p.frames.fps_max, 0)
            self.assertEqual(stock.game.step_log, ours.game.step_log)
        finally:
            stock.close()
            ours.close()


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(fakegame.have_cffi(), 'cffi or SBPE cdefs missing')
class VsyncDecision(unittest.TestCase):
    """USER-REPORTED 2026-12-09 ("the fg doesnt work for windows still"; the
    player's remote.log: 1.2 on, extra frames hooked, nothing after): 1.2 took
    any one Present of 1.5 ms in the last 60 as VSync on. VSync is now the
    game's own swap interval (SDL_GL_GetSwapInterval, as the Mac plugin reads
    it); Presents that mostly wait still stop extra frames."""

    def run_game(self, interval, n=4000, hitches=None, **kw):
        """hitches=(every, slow_ms): every n-th of the game's own frames, a slow Present."""
        run = Run()
        self.addCleanup(run.close)
        run.native.interval = interval
        stock = Run(frames=False)
        self.addCleanup(stock.close)
        with self.assertLogs(level='INFO') as logs:
            run.frames(n, **dict(kw, **self.slow(run, hitches)))
        stock.frames(n, **dict(kw, **self.slow(stock, hitches)))
        self.elapsed_s = (run.game.now_ms - run.game.shown[0]) / 1000.0
        self.assertEqual(stock.game.step_log, run.game.step_log)
        self.assertEqual(stock.game.sent, run.game.sent)
        return run, stock, [r.getMessage() for r in logs.records]

    @staticmethod
    def slow(run, hitches):
        """Only the game's own frames hitch, so both runs hitch on the same frames."""
        if hitches is None:
            return {}
        every, slow_ms = hitches
        count = [0]

        def present():
            if run.p.extra_frame:
                return 0.1
            count[0] += 1
            return slow_ms if count[0] % every == 0 else 0.1
        return {'present_ms': present}

    def test_a_stray_slow_present_keeps_extra_frames(self):
        for interval in (0, None):          # SDL asked, or not (Present times alone)
            run, stock, logs = self.run_game(interval, hitches=(40, 2.0))
            self.assertEqual(run.p.state, 'active')
            self.assertIsNone(run.p.extras_key())
            self.assertGreater(summary(run)['extra'], 500)
            self.assertGreater(summary(run)['fps'], summary(stock)['fps'] + 50)
            self.assertIn('up to 300 fps', run.p.notice[0])

    def test_vsync_on_in_the_game(self):
        run, stock, logs = self.run_game(1, present_ms=0.1)
        self.assertEqual(run.p.extras_key(), 'vsync')
        self.assertEqual(summary(run)['extra'], 0)
        self.assertIn('Smooth Motion: on screen: Smooth Motion on (between; VSync is on, so no extra frames)', logs)

    def test_driver_vsync_is_named(self):
        run, stock, logs = self.run_game(0, vsync_ms=1000 / 60.0)
        self.assertEqual(run.p.extras_key(), 'driver')
        self.assertEqual(summary(run, skip=0)['extra'], 0)
        self.assertEqual(stock.drawn, run.drawn)

    def test_flapping_is_not_reexplained_each_frame(self):
        run, stock, logs = self.run_game(0, hitches=(5, 2.0))   # 20 %: waits
        on_screen = [m for m in logs if m.startswith('Smooth Motion: on screen')]
        self.assertLessEqual(len(on_screen), 1 + self.elapsed_s / 5.0)

    def test_first_stats_line_soon_after_smoothing_starts(self):
        run, stock, logs = self.run_game(0, n=2000, present_ms=0.1)
        self.assertLess(self.elapsed_s, 30)     # 1.2's first line came after 60 s
        stats = [m for m in logs if m.startswith('Smooth Motion: active:')]
        self.assertTrue(stats, logs)
        self.assertIn('extra', stats[0])
