"""A fake StarBreak world in real memory, laid out by SBPE's own cdefs
(internals.h + generated.h) through cffi on this computer, and driven the way
the game and SBPE's remote.py drive plugins:

    Stage::Run (DISASSEMBLED, mvmmoclient.exe 0x465080):
        NowMS, XDL_DoEvents, Stage::doUpdate, Stage::doDraw
    Stage::doDraw 0x465050: XDL_Clear, stage->draw, XDL_Present
    WorldClient::doTimePasses 0x4e09c0: elapsed = NowMS - lastUpdate;
        elapsed <= 9: usleep((10 - elapsed) * 1000), no step;
        else lastUpdate = NowMS, step, and send TimePasses (MT15) per substep
    remote.py: hook_DoEvents -> runCallbacks('beforeUpdate');
        hook_Clear -> runCallbacks('afterUpdate'); hook_Present -> runCallbacks('onPresent')

The layout is this computer's (64-bit here), not the game's 32-bit one; the
32-bit offsets are checked separately (test_native.py)."""
import configparser
import math
import os
import shutil
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import load  # noqa: E402

_FFI = None


def build_ffi():
    global _FFI
    if _FFI is None:
        import cffi
        cdefs = os.environ.get('SM_SBPE_CDEFS', os.path.join(load.SBPE_DIR, 'cdefs'))
        src = ''
        for name in ('internals.h', 'generated.h', 'XDL.h'):
            with open(os.path.join(cdefs, name), encoding='utf-8', errors='replace') as f:
                src += f.read() + '\n'
        ffi = cffi.FFI()
        ffi.cdef(src)
        _FFI = ffi
    return _FFI


def have_cffi():
    try:
        import cffi  # noqa: F401
    except ImportError:
        return False
    return os.path.isfile(os.path.join(os.environ.get('SM_SBPE_CDEFS', os.path.join(load.SBPE_DIR, 'cdefs')), 'generated.h'))


class Game:
    """The world: a server subworld, `players` other players' subworlds and the
    player's own; objects move at constant velocities (units per ms)."""

    def __init__(self, ffi, clock_offset_ms=5000.0):
        self.ffi, self.keep = ffi, []
        self.C = clock_offset_ms          # perf-counter ms minus NowMS
        self.now_ms = 100000.0            # the perf-counter clock, in ms
        new = self._new
        self.wc = new('struct WorldClient *')
        self.cw = new('struct ClientWorld *')
        self.wc.clientWorld = self.cw
        self.conn = new('struct ServerConnection *')
        self.wc.serverConnection = self.conn
        self.server = new('struct ForeignSubWorld *')
        self.mine = new('struct ClientSubWorld *')
        self.cw.serverSubWorld = self.server
        self.cw.mySubWorld = self.mine
        self.others = []
        self.subs = {}                    # subworld address -> [objects]
        self.motion = {}                  # object address -> [obj, fx, fy, vx, vy]
        self.wc.lastUpdate = self.nowms()
        self.stage = new('struct Stage *')
        self.stage.lastTimeMS = self.nowms()
        self.sleep_site = self.usleep     # doTimePasses' call of usleep (the plugin may take it)
        self.draw_site = self.do_draw     # Stage::Run's call of Stage::doDraw (likewise)
        self.oversleep_ms, self.tick_ms = 1.0, None
        self.opts = None
        self.draw_log = []                # (drawn at ms, dt) of every Stage::doDraw
        self.shown = []                   # ms each frame's Present returned
        self.step_log = []                # (NowMS, elapsed) of every step: when TimePasses is sent, and its dt
        self.sent = 0                     # TimePasses messages the game would send
        self.set_host('us-east.sbmach.com')
        self._vector(self.server, [])
        self._vector(self.mine, [])

    def _new(self, ctype, init=None):
        obj = self.ffi.new(ctype, init)
        self.keep.append(obj)
        return obj

    def addr(self, cdata):
        return int(self.ffi.cast('uintptr_t', cdata))

    def nowms(self):
        return int(math.floor(self.now_ms - self.C))

    def set_host(self, host, state=3):
        s = self._new('char[]', host.encode())
        self.conn.hostname.s = s
        self.conn.state = state

    def add_player(self):
        sub = self._new('struct ForeignSubWorld *')
        self.others.append(sub)
        self._vector(sub, [])
        ffi = self.ffi
        pairs = self._new('struct SortedVecElement[]', max(1, len(self.others)))
        for i, s in enumerate(self.others):
            pairs[i].key = 100 + i
            pairs[i].obj = s
        vec = self.cw.clientSubWorlds.vec
        vec.start = ffi.cast('void *', pairs)
        vec.finish = ffi.cast('void *', ffi.cast('char *', pairs) + len(self.others) * ffi.sizeof('struct SortedVecElement'))
        vec.endOfStorage = vec.finish
        return sub

    def _impl(self, sub):
        return self.ffi.cast('struct SubWorldImpl *', sub)

    def _vector(self, sub, objs):
        ffi = self.ffi
        self.subs[self.addr(sub)] = objs
        pairs = self._new('struct SortedVecElement[]', max(1, len(objs)))
        for i, o in enumerate(objs):
            pairs[i].key = o.objId
            pairs[i].obj = o
        vec = self._impl(sub).objs.vec
        vec.start = ffi.cast('void *', pairs)
        vec.finish = ffi.cast('void *', ffi.cast('char *', pairs) + len(objs) * ffi.sizeof('struct SortedVecElement'))
        vec.endOfStorage = vec.finish

    def add(self, sub, oid, x, y=0, vx=0.0, vy=0.0):
        obj = self._new('struct WorldObject *')
        obj.objId = oid
        obj.isLive = True
        obj.props.xmp, obj.props.ymp = x, y
        objs = list(self.subs[self.addr(sub)]) + [obj]
        self._vector(sub, objs)
        self.motion[self.addr(obj)] = [obj, float(x), float(y), vx, vy]
        return obj

    def remove(self, obj):
        a = self.addr(obj)
        for key, objs in self.subs.items():
            if any(self.addr(o) == a for o in objs):
                sub = self.ffi.cast('void *', key)
                self._vector(sub, [o for o in objs if self.addr(o) != a])
        self.motion.pop(a, None)

    def objects(self):
        return [m[0] for m in self.motion.values()]

    def positions(self):
        return {a: (m[0].props.xmp, m[0].props.ymp) for a, m in self.motion.items()}

    def snapshot(self):
        """Every byte of the world the plugin can see."""
        ffi = self.ffi
        parts = [bytes(ffi.buffer(self.wc)), bytes(ffi.buffer(self.cw)), bytes(ffi.buffer(self.conn))]
        for sub in [self.server, self.mine] + self.others:
            parts.append(bytes(ffi.buffer(sub)))
        for m in self.motion.values():
            parts.append(bytes(ffi.buffer(m[0])))
        return b''.join(parts)

    def step(self, dt):
        for m in self.motion.values():
            obj = m[0]
            m[1] += m[3] * dt
            m[2] += m[4] * dt
            obj.props.xmp, obj.props.ymp = int(round(m[1])), int(round(m[2]))

    # -- the game's frame -----------------------------------------------------
    def frame(self, mgr, draw_ms=1.5, update_ms=0.2, oversleep_ms=1.0, vsync_ms=None, on_draw=None, check=None,
              present_ms=0.0, tick_ms=None):
        """One Stage::Run as the stock client does it. Returns (stepped, draw time ms).
        Sleeps: usleep(us) sleeps ceil(us / 1000) ms (MinGW's usleep is Sleep(ms))
        plus oversleep_ms, or with tick_ms until the first timer tick at or after
        that (ticks at TICK_PHASE + k * tick_ms) plus a 0.05 ms wake-up."""
        self.opts = dict(mgr=mgr, draw_ms=draw_ms, vsync_ms=vsync_ms, on_draw=on_draw, check=check,
                         present_ms=present_ms)
        self.oversleep_ms, self.tick_ms = oversleep_ms, tick_ms
        run_start = self.nowms()
        dt = run_start - self.stage.lastTimeMS
        mgr.runCallbacks('beforeUpdate')
        elapsed = self.nowms() - self.wc.lastUpdate
        stepped = elapsed > 9
        if stepped:
            n = -(-elapsed // 40)
            self.wc.lastUpdate = self.nowms()
            self.step(elapsed)
            self.sent += n
            self.step_log.append((self.nowms(), elapsed))
        else:
            self.sleep_site((10 - elapsed) * 1000)
        self.now_ms += update_ms
        self._drawn_at = None
        self.draw_site(self.stage, dt)
        self.stage.lastTimeMS = run_start
        return stepped, self._drawn_at

    TICK_PHASE = 0.37

    def wake(self, ms):
        """When Sleep(ms) (or a timer of ms) started now ends."""
        if self.tick_ms:
            due = self.now_ms + ms - self.TICK_PHASE
            return math.ceil(due / self.tick_ms) * self.tick_ms + self.TICK_PHASE + 0.05
        return self.now_ms + ms + self.oversleep_ms

    def usleep(self, us):
        if us == 0 or us > 999999:
            return 0 if us == 0 else 22
        self.now_ms = self.wake((us + 999) // 1000)
        return 0

    def do_draw(self, stage, dt):
        """Stage::doDraw: XDL_Clear (SBPE: afterUpdate), the stage's draw, XDL_Present (SBPE: onPresent)."""
        o = self.opts
        mgr = o['mgr']
        before = self.snapshot() if o['check'] else None
        mgr.runCallbacks('afterUpdate')
        drawn_at = self._drawn_at = self.now_ms
        self.draw_log.append((drawn_at, dt))
        if o['on_draw']:
            o['on_draw'](self, drawn_at)
        d = o['draw_ms']
        self.now_ms += d() if callable(d) else d
        mgr.runCallbacks('onPresent')
        if o['check']:
            o['check'](before, self.snapshot())
        if o['vsync_ms']:
            self.now_ms = math.ceil(self.now_ms / o['vsync_ms']) * o['vsync_ms']
        else:
            pm = o['present_ms']
            self.now_ms += pm() if callable(pm) else pm
        self.shown.append(self.now_ms)


class FakeNative:
    """The plugin's Native (Windows) over a Game: takes the game's sleep and
    draw calls through the same hand-over Native's process callbacks do."""

    def __init__(self, game):
        self.game = game
        self.box = None

    def attach(self, owner, on_sleep, on_draw):
        game, box = self.game, {'owner': owner, 'on_sleep': on_sleep, 'on_draw': on_draw}
        self.box = box

        def sleep_hook(us):
            handler = box['on_sleep']
            if handler is not None:
                try:
                    return handler(us)
                except BaseException:
                    box['on_sleep'] = None
            return game.usleep(us)

        def draw_hook(stage, dt):
            handler = box['on_draw']
            if handler is not None:
                try:
                    handler(stage, dt)
                    return
                except BaseException:
                    box['on_draw'] = None
            game.do_draw(stage, dt)
        game.sleep_site, game.draw_site = sleep_hook, draw_hook

    def detach(self, owner):
        if self.box is None or self.box['owner'] is not owner:
            return
        self.box['owner'] = self.box['on_sleep'] = self.box['on_draw'] = None
        self.game.sleep_site, self.game.draw_site = self.game.usleep, self.game.do_draw

    def attached(self):
        return self.game.sleep_site != self.game.usleep

    def usleep(self, us):
        return self.game.usleep(us)

    def timer_start(self, ms):
        self.due = self.game.wake(ms)
        return True

    def timer_wait(self):
        self.game.now_ms = max(self.game.now_ms, self.due)

    hires = True          # Windows 10 1803+: a high-resolution timer for pacing
    interval = None       # SDL_GL_GetSwapInterval(); None: SDL could not be asked (Present times decide)

    def swap_interval(self):
        return self.interval

    def yield_cpu(self):
        self.game.now_ms += 0.05

    def nap(self, seconds):
        if not self.hires:
            return False
        self.game.now_ms += seconds * 1000.0 + 0.3       # timer slack
        return True

    def now_ms(self):
        return self.game.nowms()

    def draw(self, stage, dt):
        self.game.do_draw(stage, dt)

    def last_time(self, stage):
        return stage.lastTimeMS


class dotdict(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__
    __delattr__ = dict.__delitem__


PROBE = '''
from manager import PluginBase
class Plugin(PluginBase):
    def beforeUpdate(self):
        self.refs.seen.append(('beforeUpdate', self.refs.game.positions()))
    def afterUpdate(self):
        self.refs.seen.append(('afterUpdate', self.refs.game.positions()))
    def onPresent(self):
        self.refs.seen.append(('onPresent', self.refs.game.positions()))
'''


class Sbpe:
    """SBPE's manager over a temporary plugins folder holding smooth_motion.py
    (and optionally a probe plugin), with SBPE's modules stubbed in sys.modules
    while it runs."""

    def __init__(self, game, manager_source=None, config='', probe=False, extra_plugins=None):
        self.dir = tempfile.mkdtemp(prefix='smooth-motion-test-')
        self.plugins = os.path.join(self.dir, 'plugins')
        os.mkdir(self.plugins)
        shutil.copy(load.FILE, os.path.join(self.plugins, 'smooth_motion.py'))
        if probe:
            with open(os.path.join(self.plugins, 'aprobe.py'), 'w') as f:
                f.write(PROBE)
        for name, text in (extra_plugins or {}).items():
            with open(os.path.join(self.plugins, name), 'w') as f:
                f.write(text)
        self.config_path = os.path.join(self.dir, 'config.ini')
        with open(self.config_path, 'w') as f:
            f.write(config)
        self.manager_module = load.manager_module(manager_source)
        self.labels = []
        util = types.SimpleNamespace(PlainText=self._text)
        self.modules = {'_remote': types.SimpleNamespace(ffi=game.ffi, lib=types.SimpleNamespace()),
                        'manager': self.manager_module, 'util': util}
        self.saved = {k: sys.modules.get(k) for k in self.modules}
        sys.modules.update(self.modules)
        cfg = configparser.ConfigParser()
        cfg.optionxform = str
        self.refs = dotdict(config=cfg, CONFIGFILE=self.config_path, WorldClient=game.wc, windowW=1280,
                            game=game, seen=[])
        self.mgr = self.manager_module.Manager(path=self.plugins, refs=self.refs)
        self.refs.manager = self.mgr
        self.mgr.reload()

    def _text(self, **kw):
        sbpe = self

        class Text:
            def __init__(self):
                self.__dict__.update(kw)

            def draw(self, x, y, anchorX=0, anchorY=0):
                sbpe.labels.append((self.text, x, y))
        return Text()

    def plugin(self):
        return self.mgr._active.get('plugin_smooth_motion')

    def touch(self, name='smooth_motion.py'):
        path = os.path.join(self.plugins, name)
        st = os.stat(path)
        os.utime(path, (st.st_atime + 5, st.st_mtime + 5))

    def write_config(self, text):
        with open(self.config_path, 'w') as f:
            f.write(text)
        st = os.stat(self.config_path)
        os.utime(self.config_path, (st.st_atime + 5, st.st_mtime + 5))

    def close(self):
        for k, v in self.saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)


def populate(game, server=200, players=2, per_player=8, mine=4, moving=0.3, speed=1.8):
    """A busy room: `server` server objects (`moving` of them moving), other
    players' characters and shots, the player's own. speed in px per ms."""
    import random
    rnd = random.Random(1)
    oid = 1000
    px = 256
    for i in range(server):
        oid += 1
        v = (rnd.uniform(-speed, speed) * px, rnd.uniform(-speed, speed) * px) if rnd.random() < moving else (0, 0)
        game.add(game.server, oid, rnd.randint(0, 4000) * px, rnd.randint(0, 2000) * px, *v)
    for _ in range(players):
        sub = game.add_player()
        for _ in range(per_player):
            oid += 1
            game.add(sub, oid, rnd.randint(0, 4000) * px, rnd.randint(0, 2000) * px, rnd.uniform(-speed, speed) * px, 0)
    for _ in range(mine):
        oid += 1
        game.add(game.mine, oid, 1000 * px, 500 * px, 0.457 * px, 0)   # run speed 457 px/s
