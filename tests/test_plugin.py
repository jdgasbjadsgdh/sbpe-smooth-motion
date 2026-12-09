"""smooth_motion.py loaded by SBPE's real manager.py (the stock 1.7.0 copy,
which never calls onUnload, and the BarSteak checkout's, which does), over a
fake world laid out by SBPE's own cdefs in real memory (cffi), driven frame by
frame the way the game's Stage::Run and SBPE's remote.py drive plugins.

Draw-only is checked byte for byte: everything the plugin can reach is the
same right before XDL_Clear and right before XDL_Present."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402
import load  # noqa: E402

PX = 256


def bind(sbpe, game, module=False):
    p = sbpe.plugin()
    p.clock = lambda: game.now_ms / 1000.0
    p.module_check = lambda: module
    p.stats = type(p.stats)(p.clock())
    p._defer_at = p._module_at = p._settings_at = -1e9
    return p


@unittest.skipUnless(fakegame.have_cffi(), 'cffi or SBPE cdefs missing')
class Glue(unittest.TestCase):
    MANAGER = None        # the checkout's (patched) manager.py

    @classmethod
    def manager_source(cls):
        return None

    def setUp(self):
        self.game = fakegame.Game(fakegame.build_ffi())
        fakegame.populate(self.game, server=40, players=2, per_player=4, mine=2)
        self.sbpe = fakegame.Sbpe(self.game, self.manager_source(), probe=True)
        self.p = bind(self.sbpe, self.game)

    def tearDown(self):
        self.sbpe.close()

    def run_frames(self, n, **kw):
        out = []
        for _ in range(n):
            out.append(self.game.frame(self.sbpe.mgr, **kw))
        return out

    def same(self, before, after):
        self.assertEqual(before, after, 'the world changed between XDL_Clear and XDL_Present')

    # -- loading ------------------------------------------------------------
    def test_loads_and_wraps_run_callbacks(self):
        mgr = self.sbpe.mgr
        self.assertIsNotNone(self.p)
        self.assertTrue(getattr(mgr.__dict__.get('runCallbacks'), '_smooth_motion_hooks', False))
        self.assertIs(mgr.runCallbacks.plugin, self.p)
        cfg = self.sbpe.refs.config['plugin_smooth_motion']
        self.assertEqual(cfg['mode'], 'between')
        self.assertEqual(cfg['snap'], '64')

    # -- draw-only ----------------------------------------------------------
    def test_draw_only_vsync_off(self):
        frames = self.run_frames(300, check=self.same)
        self.assertTrue(self.p.smoother.active)
        steps = sum(1 for s, _ in frames if s)
        self.assertGreater(steps, 100)
        self.assertLess(steps, 200)            # about 2 frames per step, as stock

    def test_other_plugins_see_true_positions_except_while_drawing(self):
        seen = self.sbpe.refs.seen
        game = self.game
        drawn = []
        self.run_frames(60, on_draw=lambda g, t: drawn.append(g.positions()))
        del seen[:]
        for _ in range(40):
            game.frame(self.sbpe.mgr, on_draw=lambda g, t: drawn.append(g.positions()))
        # positions the game holds at each callback, frame by frame
        by_kind = {}
        for kind, pos in seen:
            by_kind.setdefault(kind, []).append(pos)
        after = by_kind['afterUpdate']
        present = by_kind['onPresent']
        before = by_kind['beforeUpdate']
        self.assertEqual(len(after), 40)
        moved_frames = 0
        for i in range(40):
            # onPresent sees what the game drew; afterUpdate (just before) sees the world
            self.assertEqual(present[i], drawn[60 + i])
            if present[i] != after[i]:
                moved_frames += 1
        # every step frame is drawn moved; a frame between steps shown at the
        # end of its step is drawn at the step's own positions
        self.assertGreater(moved_frames, 15)
        # the next frame's beforeUpdate sees the world again
        for i in range(1, 40):
            self.assertEqual(before[i], after[i - 1])

    def test_steps_and_sends_are_the_stock_ones(self):
        # The plugin is not in the loop: same steps, same TimePasses count, same
        # world, with or without it (the fake loop has no plugin cost).
        g2 = fakegame.Game(fakegame.build_ffi())
        fakegame.populate(g2, server=40, players=2, per_player=4, mine=2)

        class NoPlugins:
            def runCallbacks(self, name):
                pass
        a = [self.game.frame(self.sbpe.mgr) for _ in range(500)]
        b = [g2.frame(NoPlugins()) for _ in range(500)]
        self.assertEqual(a, b)
        self.assertEqual(self.game.sent, g2.sent)
        self.assertEqual(self.game.positions().values().__len__(), g2.positions().values().__len__())
        self.assertEqual(sorted(self.game.positions().values()), sorted(g2.positions().values()))

    def test_vsync_60hz_stays_idle_and_writes_nothing(self):
        drawn_moved = []
        self.run_frames(200, vsync_ms=1000 / 60.0, check=self.same,
                        on_draw=lambda g, t: drawn_moved.append(len(self.p.smoother.saved)))
        self.assertFalse(self.p.smoother.active)
        self.assertEqual(self.p.state, 'idle')
        self.assertEqual(sum(drawn_moved), 0)

    def test_vsync_144hz_smooths(self):
        frames = self.run_frames(300, vsync_ms=1000 / 144.0, check=self.same)
        self.assertTrue(self.p.smoother.active)
        self.assertGreater(sum(1 for s, _ in frames if not s), 100)
        # learned draw-to-screen times: a step frame waits most of a refresh, the frame between less
        between, step, _ = self.p.shown
        self.assertGreater(step, 5.0)
        self.assertLess(between, step - 2.0)

    # -- modes and settings ---------------------------------------------------
    def test_mode_off_changes_nothing(self):
        self.sbpe.write_config('[plugin_smooth_motion]\nmode = off\n')
        self.sbpe.mgr.reload()
        p = bind(self.sbpe, self.game)
        drawn = []
        self.run_frames(100, check=self.same, on_draw=lambda g, t: drawn.append(len(p.smoother.saved)))
        self.assertEqual(sum(drawn), 0)
        self.assertEqual(p.state, 'off')

    def test_unknown_mode_falls_back_to_between(self):
        self.sbpe.write_config('[plugin_smooth_motion]\nmode = sideways\n')
        self.sbpe.mgr.reload()
        p = bind(self.sbpe, self.game)
        self.run_frames(60)
        self.assertEqual(p.mode_name, 'between')
        self.assertTrue(p.smoother.active)

    def test_ahead(self):
        self.sbpe.write_config('[plugin_smooth_motion]\nmode = ahead\n')
        self.sbpe.mgr.reload()
        p = bind(self.sbpe, self.game)
        self.run_frames(100, check=self.same)
        self.assertEqual(p.mode, 2)
        self.assertTrue(p.smoother.active)

    # -- BarSteak sessions ----------------------------------------------------
    def test_barsteak_session_with_module_waits(self):
        p = bind(self.sbpe, self.game, module=True)
        self.game.set_host('127.0.0.1')
        drawn = []
        self.run_frames(100, check=self.same, on_draw=lambda g, t: drawn.append(len(p.smoother.saved)))
        self.assertEqual(sum(drawn), 0)
        self.assertEqual(p.state, 'barsteak')

    def test_official_with_module_smooths(self):
        p = bind(self.sbpe, self.game, module=True)
        self.game.set_host('us-east.sbmach.com')
        self.run_frames(100, check=self.same)
        self.assertEqual(p.state, 'active')

    def test_barsteak_server_without_module_smooths(self):
        p = bind(self.sbpe, self.game, module=False)
        self.game.set_host('193.122.239.245')
        self.run_frames(100)
        self.assertEqual(p.state, 'active')

    def test_barsteak_module_without_frame_pacing_smooths(self):
        # USER-REPORTED 2026-12-09: still nothing smoothing on Windows. A module
        # whose frame pacing is not in the game (fps_cap=1, hooks refused) does
        # not smooth, so the plugin does, and says so on screen and in the log.
        p = bind(self.sbpe, self.game, module=False)
        self.game.set_host('193.122.239.245')
        with self.assertLogs(level='INFO') as logs:
            self.run_frames(150)
        self.assertEqual(p.state, 'active')
        self.assertTrue(any("frame pacing is not in the game" in line for line in logs.output), logs.output[-3:])
        self.assertEqual(sum("frame pacing is not in the game" in line for line in logs.output), 1)
        self.assertTrue(p.notice and p.notice[0].startswith('Smooth Motion on'), p.notice)

    def test_no_module_on_barsteak_server_smooths_quietly(self):
        p = bind(self.sbpe, self.game, module=None)
        self.game.set_host('193.122.239.245')
        with self.assertLogs(level='INFO') as logs:
            self.run_frames(150)
        self.assertEqual(p.state, 'active')
        self.assertFalse(any("frame pacing" in line for line in logs.output))

    def test_defer_off(self):
        self.sbpe.write_config('[plugin_smooth_motion]\ndefer_to_barsteak = no\n')
        self.sbpe.mgr.reload()
        p = bind(self.sbpe, self.game, module=True)
        self.game.set_host('127.0.0.1')
        self.run_frames(100)
        self.assertEqual(p.state, 'active')

    # -- world changes ------------------------------------------------------
    def test_objects_added_and_removed_between_steps(self):
        game = self.game
        self.run_frames(60)
        victims = [m[0] for m in list(game.motion.values()) if m[3]][:5]

        def churn(g, t):
            pass
        for i in range(200):
            stepped, _ = game.frame(self.sbpe.mgr, check=self.same)
            if not stepped and victims:
                game.remove(victims.pop())        # removed by the next update, between steps
                game.add(game.server, 90000 + i, 10 * PX, 10 * PX, 2 * PX, 0)
        self.assertTrue(self.p.smoother.active)

    def test_new_world_resets(self):
        self.run_frames(60)
        g2 = fakegame.Game(self.game.ffi)
        fakegame.populate(g2, server=10, players=1, per_player=2, mine=1)
        self.sbpe.refs.WorldClient = g2.wc
        self.sbpe.refs.game = g2
        self.p.clock = lambda: g2.now_ms / 1000.0
        g2.frame(self.sbpe.mgr)
        self.assertFalse(self.p.smoother.active)
        for _ in range(60):
            g2.frame(self.sbpe.mgr, check=self.same)
        self.assertTrue(self.p.smoother.active)

    def test_no_world(self):
        self.sbpe.refs.WorldClient = self.game.ffi.NULL
        for name in ('beforeUpdate', 'afterUpdate', 'onPresent'):
            self.sbpe.mgr.runCallbacks(name)
        self.assertIsNone(self.p.world)

    # -- failure isolation ----------------------------------------------------
    def test_error_stops_smoothing_and_restores(self):
        self.run_frames(60)
        p = self.p

        def boom(cw):
            raise RuntimeError('test')
        p.reader.collect = boom
        self.run_frames(20, check=self.same)
        self.assertTrue(p.failed)

    # -- reload, disable ------------------------------------------------------
    def test_reload_replaces_the_wrapper(self):
        self.run_frames(40)
        old = self.p
        old_hooks = self.sbpe.mgr.runCallbacks
        self.sbpe.touch()
        self.sbpe.mgr.reload()
        new = bind(self.sbpe, self.game)
        self.assertIsNot(new, old)
        hooks = self.sbpe.mgr.runCallbacks
        self.assertIs(hooks.plugin, new)
        self.assertIsNone(old_hooks.plugin)
        # one wrapper, around the manager's own method
        self.assertIs(hooks.inner.__func__, type(self.sbpe.mgr).__dict__['runCallbacks'])
        self.run_frames(100, check=self.same)
        self.assertTrue(new.smoother.active)

    def test_disable_unwraps(self):
        self.run_frames(40)
        self.sbpe.write_config('[plugin_smooth_motion]\nenabled = no\n')
        self.sbpe.mgr.reload()
        self.assertIsNone(self.sbpe.plugin())
        self.run_frames(5, check=self.same)
        self.assertNotIn('runCallbacks', self.sbpe.mgr.__dict__)

    def test_wrapped_again_by_someone_else(self):
        mgr = self.sbpe.mgr
        ours = mgr.runCallbacks
        calls = []

        def theirs(name):
            calls.append(name)
            return ours(name)
        mgr.runCallbacks = theirs
        self.run_frames(60, check=self.same)
        self.assertTrue(self.p.smoother.active)
        self.sbpe.write_config('[plugin_smooth_motion]\nenabled = no\n')
        mgr.reload()
        self.run_frames(5, check=self.same)
        self.assertIs(mgr.runCallbacks, theirs)   # theirs stays; ours passes through
        self.assertIsNone(ours.plugin)

    # -- status -------------------------------------------------------------
    def test_status_line(self):
        self.sbpe.write_config('[plugin_smooth_motion]\nshow_status = yes\n')
        self.sbpe.mgr.reload()
        bind(self.sbpe, self.game)
        self.run_frames(400)
        texts = [t for t, x, y in self.sbpe.labels]
        self.assertTrue(any(t.startswith('smooth between') and 'fps' in t for t in texts), texts[-3:])


@unittest.skipUnless(fakegame.have_cffi() and os.path.isfile(load.STOCK_ZIP), 'cffi, cdefs or the stock SBPE zip missing')
class StockGlue(Glue):
    """The same, under the untouched SBPE 1.7.0 manager (no onUnload)."""

    @classmethod
    def manager_source(cls):
        return load.stock_manager_source()

    def test_stock_manager_has_no_unload(self):
        self.assertFalse(hasattr(self.sbpe.mgr, '_remove'))


@unittest.skipUnless(fakegame.have_cffi(), 'cffi or SBPE cdefs missing')
class Fallback(unittest.TestCase):
    """A manager without runCallbacks to wrap: the plugin's own callbacks."""

    def test_own_callbacks(self):
        game = fakegame.Game(fakegame.build_ffi())
        fakegame.populate(game, server=20, players=1, per_player=2, mine=1)
        sbpe = fakegame.Sbpe(game)
        try:
            mgr = sbpe.mgr
            p = sbpe.plugin()
            p.hooks.release()
            p.hooks = None
            self.assertNotIn('runCallbacks', mgr.__dict__)
            bind(sbpe, game)

            class Driver:
                def runCallbacks(self, name):
                    getattr(p, name)()
            for _ in range(100):
                game.frame(Driver(), check=lambda a, b: self.assertEqual(a, b))
            self.assertTrue(p.smoother.active)
        finally:
            sbpe.close()


if __name__ == '__main__':
    unittest.main()
