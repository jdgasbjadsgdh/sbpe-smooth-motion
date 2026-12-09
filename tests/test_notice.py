"""What a player sees (USER-REPORTED 2026-12-08: "A windows player said that
the smoothing plugin didn't work. It also didn't work for me"): every state
the plugin can be in, including each one where it changes nothing, is a line
at the top of the screen, drawn through SBPE's util.PlainText. Loaded the way
a player installs it: the file in a plugins folder, under SBPE 1.7.0's own
untouched manager.py."""
import os
import shutil
import sys
import tempfile
import types
import configparser
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402
import load  # noqa: E402
from test_plugin import bind  # noqa: E402

READY = fakegame.have_cffi() and os.path.isfile(load.STOCK_ZIP)


@unittest.skipUnless(READY, 'cffi, cdefs or the stock SBPE zip missing')
class Notice(unittest.TestCase):
    def setUp(self):
        self.game = fakegame.Game(fakegame.build_ffi())
        fakegame.populate(self.game, server=40, players=2, per_player=4, mine=2)

    def start(self, config=''):
        self.sbpe = fakegame.Sbpe(self.game, load.stock_manager_source(), config=config)
        self.addCleanup(self.sbpe.close)
        return self.sbpe.plugin()

    def bind(self, p, module=False):
        """The game's clock in place of perf_counter (the loaded line keeps its 15 s)."""
        bind(self.sbpe, self.game, module)
        if p.notice is not None:
            p.notice_until = p.clock() + p.config.notice_seconds

    def frames(self, n, **kw):
        for _ in range(n):
            self.game.frame(self.sbpe.mgr, **kw)

    def shown(self):
        return [t for t, x, y in self.sbpe.labels if t.startswith('Smooth Motion')]

    def test_loaded_line_on_install(self):
        p = self.start()
        self.assertIsNotNone(p, 'SBPE 1.7.0 did not load plugins/smooth_motion.py')
        self.assertEqual(p.notice[0], 'Smooth Motion %s loaded: it starts when you are in a world' % type(p).onInit.__globals__['VERSION'])
        p.onPresent()   # the title screen: SBPE calls onPresent every frame
        self.assertIn('Smooth Motion %s loaded: it starts when you are in a world' % type(p).onInit.__globals__['VERSION'], self.shown())

    def test_on_says_so_and_why_no_extra_frames(self):
        p = self.start()
        self.bind(p)
        self.frames(300)
        self.assertEqual(p.state, 'active')
        # Not Windows here: no extra frames, and the line says why.
        self.assertIn('Smooth Motion on (between; no extra frames: needs Windows SBPE and its 32-bit PyPy)',
                      self.shown())
        x = [x for t, x, y in self.sbpe.labels if t.startswith('Smooth Motion on')][-1]
        self.assertEqual(x, 1280 // 2)

    def test_vsync_60hz_says_untick_vsync(self):
        p = self.start()
        self.bind(p)
        self.frames(200, vsync_ms=1000 / 60.0)
        self.assertEqual(p.state, 'idle')
        self.assertTrue(any('Untick VSync in Graphics' in t for t in self.shown()), self.shown()[-2:])

    def test_barsteak_server_shows_no_line(self):
        p = self.start()
        self.bind(p, module=True)
        self.game.set_host('193.122.239.245')
        self.frames(100)
        self.assertEqual(p.state, 'barsteak')
        self.sbpe.labels.clear()
        self.frames(50)
        self.assertEqual(self.shown(), [])

    def test_error_says_stopped(self):
        p = self.start()
        self.bind(p)
        self.frames(60)

        def boom(cw):
            raise RuntimeError('test')
        p.reader.collect = boom
        self.frames(5)
        self.assertTrue(p.failed)
        self.assertIn('Smooth Motion stopped after an error (see remote.log); frames are drawn as shipped',
                      self.shown())

    def test_line_goes_after_notice_seconds_and_can_be_off(self):
        p = self.start()
        self.bind(p)
        self.frames(300)
        n = len(self.shown())
        self.frames(int(16 / 0.006))        # 16 s at ~165 frames/s
        late = self.shown()[n:]
        self.assertLess(len(late), n + 2700, 'the line should stop after 15 s')
        self.sbpe.labels.clear()
        self.frames(200)
        self.assertEqual(self.shown(), [])
        p2 = self.start('[plugin_smooth_motion]\nnotice_seconds = 0\n')
        self.bind(p2)
        self.sbpe.labels.clear()
        self.frames(300)
        self.assertEqual(self.shown(), [])
        self.assertEqual(p2.state, 'active')


@unittest.skipUnless(os.path.isfile(load.STOCK_ZIP), 'the stock SBPE zip missing')
class InstallNames(unittest.TestCase):
    """SBPE 1.7.0 loads plugins/<name>.py only for names of letters, digits and
    _ (VALID_NAME): a second browser download saved as "smooth_motion (1).py"
    is skipped without a word in remote.log."""

    def load_as(self, name):
        folder = tempfile.mkdtemp(prefix='sm-install-')
        self.addCleanup(shutil.rmtree, folder, True)
        plugins = os.path.join(folder, 'plugins')
        os.mkdir(plugins)
        shutil.copy(load.FILE, os.path.join(plugins, name))
        manager = load.manager_module(load.stock_manager_source())
        cfg = configparser.ConfigParser()
        cfg.optionxform = str
        refs = fakegame.dotdict(config=cfg, CONFIGFILE=os.path.join(folder, 'config.ini'))
        mgr = manager.Manager(path=plugins, refs=refs)
        imported = []

        def spec_from_file_location(mname, fpath):   # what the real _reload goes on to import
            imported.append(os.path.basename(fpath))
            raise ImportError('not importing in this test')
        manager.importlib = types.SimpleNamespace(util=types.SimpleNamespace(
            spec_from_file_location=spec_from_file_location))
        manager.logging = types.SimpleNamespace(error=lambda *a: None, info=lambda *a: None)
        mgr.reload()
        return imported

    def test_exact_name_is_loaded(self):
        self.assertEqual(self.load_as('smooth_motion.py'), ['smooth_motion.py'])

    def test_renamed_downloads_are_skipped(self):
        for name in ('smooth_motion (1).py', 'smooth_motion.py.txt', 'smooth-motion.py'):
            self.assertEqual(self.load_as(name), [], name)


if __name__ == '__main__':
    unittest.main()
