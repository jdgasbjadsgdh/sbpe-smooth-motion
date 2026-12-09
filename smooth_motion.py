"""Smooth Motion for Windows SBPE 1.7.0: BarSteak's Smooth Motion, as a plugin.

INSTALL: put this one file, named exactly smooth_motion.py, in your SBPE
folder's `plugins` folder (SBPE skips names like "smooth_motion (1).py"). SBPE
loads it within a few seconds, even while the game runs: the top of the screen
says "Smooth Motion 1.3 loaded", and remote.log "loaded plugin_smooth_motion".
In a world, that line says what it does (on, or nothing to smooth with VSync
on). On a BarSteak server with the BarSteak client it shows nothing: BarSteak's
own Smooth Motion is used (its Graphics menu row), unless the BarSteak module's
frame pacing is missing, then this plugin smooths. Remove the file to uninstall.

WHAT IT DOES: StarBreak moves the world in steps. When the game draws a frame
between two steps, that frame normally shows the last step again. With this
plugin, each object in that frame is drawn where it was at that moment:
    between  drawn between its last two step positions, one step behind (default)
    ahead    drawn along its last step's motion (no delay; overshoots on stops)
    off      the game as shipped
The camera, names and bars follow the drawn positions. Objects that are new,
were moved by an update since the newest step, or jumped more than `snap` px
in one step are drawn where they are.

WHEN IT HELPS: only when the game draws frames between steps, that is with VSync
unticked, or with a display of 120 Hz or more. With VSync on a 60 Hz display
every frame is a step; the plugin then waits and changes nothing.

EXTRA FRAMES (fps_max, default 300): with VSync unticked the game draws about
165 frames a second; most of a step's 12 ms is spent in its own sleep. While
smoothing is on, the plugin draws extra frames inside that sleep, up to fps_max
a second in all. Each is a draw only: no input is read, nothing is updated,
stepped or sent. A Windows timer started at the moment of the game's sleep, for
the same ms, wakes the game; an extra frame is only started when it will be
done 1 ms before then. One that runs long pauses extra frames for 2 s (longer
each time it happens again). No extra frames with VSync on (the game's swap
interval, read from its SDL2.dll), when most Presents wait for the display
(VSync forced by the graphics driver), or while the plugin is waiting.
fps_max = 0: none. remote.log has a frames/extra/steps line 10 s after
smoothing starts, then every log_every s.

DRAW-ONLY: positions are changed only while the game draws a frame (from
XDL_Clear to XDL_Present) and put back before the next frame's input and step.
The plugin sends nothing and never adds, removes or delays a step: the game
sends a TimePasses message to the server on every step, so the steps keep the
game's own timing. In BarSteak sessions run by the BarSteak client module, the
module's own Smooth Motion (Graphics menu) is used instead.

SETTINGS (optional): add a [plugin_smooth_motion] section to config.ini with
any of these (defaults shown); saving config.ini applies them.
    mode = between            snap = 64           fps_max = 300 (0..300)
    defer_to_barsteak = yes   barsteak_servers = 193.122.239.245
    show_status = no          status_y = 44        status_size = 14
    log_every = 60            enabled = yes
    notice_seconds = 15       notice_y = 112  (the line at the top of the screen
                              saying what it does, each time that changes; 0: none)
"""
import collections
import logging
import platform
import struct
import time

from _remote import ffi, lib  # noqa: F401  (lib: SBPE's import contract)
from manager import PluginBase
import util

VERSION = '1.3'
MODES = {'between': 1, 'ahead': 2, 'off': 0}
MP_PER_PX = 256            # position units per drawn pixel (BarSteak module: SMOOTH_SNAP = 64 * 256)
MAX_STEP_MS = 60           # a longer step (a stall) is drawn as is
MAX_OBJECTS = 100000       # a vector longer than this is not a world (read as empty)
HISTORY = 32               # steps looked at to decide whether frames come between steps
ACTIVE_ON, ACTIVE_OFF = 8, 3  # of HISTORY steps with a frame between: start / stop smoothing
CLOCK_RELAX_MS = 0.002     # per step: lets the clock offset follow a slower clock
SHOWN_MAX_MS = 40          # a longer draw-to-screen time (a hitch) is not learned
SHOWN_RATE = 0.25          # how fast the draw-to-screen time follows a change
CONNECTED = 3              # ServerConnection::State CONNECTED
LOCAL_HOSTS = ('127.0.0.1', 'localhost', '::1')
BARSTEAK_MODULE = 'barsteak_client.dll'
# The BarSteak module's frame pacing, which its Smooth Motion runs in, is a
# jmp rel32 into the module at these two entries (barsteak_client.cpp
# stage_run/time_passes; installed only when fps_cap is off and the code is
# this build's). Without them the module does not smooth, so this plugin does.
MODULE_PACING_ENTRIES = (0x465080, 0x4e09c0)   # Stage::Run, WorldClient::doTimePasses
HOOKS_MARK = '_smooth_motion_hooks'

# Extra frames (fps_max): drawn only inside the game's own sleep between steps.
FPS_MAX_LIMIT = 300        # fps_max is clamped to 0..300 (0: no extra frames)
RESERVE_S = 0.001          # an extra frame must be done this long before the game's sleep would end
PRESENT_VSYNC_S = 0.0015   # a Present this long waited for the display
PRESENT_SAMPLES = 60
PRESENT_WAIT_SHARE = 0.1   # more than this share of the last PRESENT_SAMPLES Presents waited: no extra frames
INTERVAL_READ_S = 0.25     # how often the game's swap interval (VSync) is read again
EXPLAIN_GAP_S = 5.0        # the on-screen line is not re-explained more often than this
FIRST_STATS_S = 10.0       # the first frames/steps line in remote.log, this long after smoothing starts
COST_SAMPLES = 16          # recent frames whose longest draw is the next extra frame's estimate
CREDIT_MAX = 2.0           # frames of fps_max budget that can be saved up
PAUSE_S = (2.0, 60.0)      # extra frames pause after one ran late: first, longest (doubles each time)
ACCOUNT_IDLE_S = 0.25      # back to the game's own draw times this long after the last extra frame
NATIVE_KEY = '_smooth_motion_native'


def lround(value):
    """C lround: half away from zero."""
    return int(value + 0.5) if value >= 0 else -int(0.5 - value)


def host_is_barsteak(host, servers):
    if not host:
        return False
    host = host.strip().lower()
    if host in LOCAL_HOSTS:
        return True
    return host in {s.strip().lower() for s in servers.replace(';', ',').replace(' ', ',').split(',') if s.strip()}


# ============================================================================
# Game memory: the world's objects (SBPE cdefs; layout checked at start)
# ============================================================================
class Layout(object):
    """Word indexes of the fields read and written, from SBPE's own cdefs."""

    def __init__(self, ffi):
        word = 4
        props = ffi.offsetof('struct WorldObject', 'props')
        offsets = {'id': ffi.offsetof('struct WorldObject', 'objId'),
                   'x': props + ffi.offsetof('struct Properties', 'xmp'),
                   'y': props + ffi.offsetof('struct Properties', 'ymp')}
        if any(o % word for o in offsets.values()):
            raise ValueError('WorldObject fields are not 4-byte aligned: %r' % offsets)
        self.ID, self.X, self.Y = offsets['id'] // word, offsets['x'] // word, offsets['y'] // word
        ptr = ffi.sizeof('void *')
        if ffi.sizeof('struct SortedVecElement') != 2 * ptr or ffi.offsetof('struct SortedVecElement', 'obj') != ptr:
            raise ValueError('SortedVecElement is not (key, pointer) in two words')
        self.pair = 2 * ptr


class WorldReader(object):
    """The world's objects as one flat list of ints [key, address, key, address...]:
    the server's subworld, the other players' subworlds, then the player's own
    (ClientWorld::getObjs reads the same three). Copied with one ffi.unpack per
    subworld; a pointer-wide int list is cheap to compare from frame to frame."""

    def __init__(self, ffi, layout):
        self.ffi, self.pair = ffi, layout.pair
        self.null = ffi.NULL

    def _vector(self, vec, out):
        ffi = self.ffi
        start, finish = vec.start, vec.finish
        if start == self.null or finish == self.null:
            return
        size = int(ffi.cast('uintptr_t', finish)) - int(ffi.cast('uintptr_t', start))
        if size <= 0 or size % self.pair:
            return
        n = size // self.pair
        if n > MAX_OBJECTS:
            return
        out.extend(ffi.unpack(ffi.cast('uintptr_t *', start), 2 * n))

    def _subworld(self, subworld, out):
        if subworld != self.null:
            self._vector(self.ffi.cast('struct SubWorldImpl *', subworld).objs.vec, out)

    def collect(self, cw):
        out = []
        self._subworld(cw.serverSubWorld, out)
        others = []
        self._vector(cw.clientSubWorlds.vec, others)
        for i in range(1, len(others), 2):
            if others[i]:
                self._subworld(self.ffi.cast('void *', others[i]), out)
        self._subworld(cw.mySubWorld, out)
        return out


# ============================================================================
# Smoothing: the Windows BarSteak module's smooth_record / smooth_apply /
# smooth_restore, on the game's own step timeline (WorldClient.lastUpdate)
# ============================================================================
class Smoother(object):
    """Pure logic over a word-addressed memory view `mem` (mem[i] = the 32-bit
    word at byte address 4 * (i + 1)); nothing here calls the game."""

    def __init__(self, mem, layout):
        self.mem, self.ID, self.X, self.Y = mem, layout.ID, layout.X, layout.Y
        self.saved = []          # (word base, x, y, drawn x, drawn y) put back after the draw
        self.offset = None       # perf-counter ms minus the game's NowMS (calibrated per step)
        self.active = False
        self.history = collections.deque(maxlen=HISTORY)
        self.reset()

    def reset(self):
        """A new world (or none): forget every object."""
        self.restore()
        self.tracks = {}         # address -> (id, x, y) after the newest step
        self.moving = []         # (word base, address, id, x, y, dx, dy) moved in the newest step
        self.raw = None          # the world's [key, address...] at the newest step
        self.step_t = None       # WorldClient.lastUpdate (NowMS) of the newest step
        self.step_dt = 0         # ms from the step before to it; 0 = draw as is
        self.between = 0         # frames drawn since the newest step
        self.history.clear()
        self.active = False

    # -- per frame ----------------------------------------------------------
    def frame(self, last, raw, now_ms, snap_mp):
        """Once per drawn frame, after the game's update: records a step if one
        happened (lastUpdate moved), else counts a frame between steps."""
        if last != self.step_t:
            self._step(last, raw, now_ms, snap_mp)
        else:
            self.between += 1
            if raw != self.raw:
                self._forget_missing(raw)

    def _step(self, last, raw, now_ms, snap_mp):
        dt = last - self.step_t if self.step_t is not None else 0
        if self.step_t is not None:
            self.history.append(self.between > 0)
            frames = sum(self.history)
            if not self.active and frames >= ACTIVE_ON:
                self.active = True
            elif self.active and frames < ACTIVE_OFF:
                self.active = False
        self.between = 0
        continuing = 0 < dt <= MAX_STEP_MS
        old = self.tracks if continuing else {}
        mem, ID, X, Y = self.mem, self.ID, self.X, self.Y
        tracks, moving = {}, []
        for i in range(1, len(raw), 2):
            a = raw[i]
            if not a or a & 3:
                continue
            b = (a >> 2) - 1
            oid, x, y = mem[b + ID], mem[b + X], mem[b + Y]
            tracks[a] = (oid, x, y)
            t = old.get(a)
            if t is not None and t[0] == oid:
                dx, dy = x - t[1], y - t[2]
                if (dx or dy) and -snap_mp <= dx <= snap_mp and -snap_mp <= dy <= snap_mp:
                    moving.append((b, a, oid, x, y, dx, dy))
        self.tracks, self.moving, self.raw = tracks, moving, raw
        self.step_t, self.step_dt = last, dt if continuing else 0
        # The game's clock is NowMS (whole ms of the same performance counter);
        # lastUpdate = NowMS when the step began, so now - last >= the offset:
        # the smallest sample is the offset (plus a fraction of a ms).
        sample = now_ms - last
        if self.offset is None or sample < self.offset + CLOCK_RELAX_MS:
            self.offset = sample
        else:
            self.offset += CLOCK_RELAX_MS

    def _forget_missing(self, raw):
        """Objects added or removed between steps: keep only movers still there."""
        live = set(raw[1::2])
        self.moving = [m for m in self.moving if m[1] in live]
        self.raw = raw

    def alpha(self, now_ms):
        if not self.step_dt or self.offset is None:
            return None
        a = (now_ms - self.offset - self.step_t) / float(self.step_dt)
        return 0.0 if a < 0 else 1.0 if a > 1 else a

    def apply(self, now_ms, ahead):
        """Moves each moving object to its drawn position; returns how many."""
        if self.saved:
            self.restore()
        if not self.active or not self.moving:
            return 0
        alpha = self.alpha(now_ms)
        if alpha is None:
            return 0
        mem, ID, X, Y, saved = self.mem, self.ID, self.X, self.Y, self.saved
        for b, _a, oid, x, y, dx, dy in self.moving:
            # moved by anything since the step (or another object here): as is
            if mem[b + X] != x or mem[b + Y] != y or mem[b + ID] != oid:
                continue
            # lround inlined (half away from zero): this loop is the per-frame cost
            nx, ny = (x, y) if ahead else (x - dx, y - dy)
            if dx:
                t = dx * alpha
                nx += int(t + 0.5) if t >= 0 else -int(0.5 - t)
            if dy:
                t = dy * alpha
                ny += int(t + 0.5) if t >= 0 else -int(0.5 - t)
            if nx == x and ny == y:
                continue
            saved.append((b, x, y, nx, ny))
            mem[b + X] = nx
            mem[b + Y] = ny
        return len(saved)

    def restore(self):
        """Puts back every position apply() changed and nobody changed since."""
        saved = getattr(self, 'saved', None)
        if not saved:
            return
        mem, X, Y = self.mem, self.X, self.Y
        for b, x, y, nx, ny in saved:
            if mem[b + X] == nx and mem[b + Y] == ny:
                mem[b + X] = x
                mem[b + Y] = y
        del saved[:]


# ============================================================================
# The draw window: SBPE's runCallbacks, wrapped on the manager instance
# ============================================================================
class Hooks(object):
    """SBPE calls runCallbacks('afterUpdate') right before XDL_Clear and
    runCallbacks('onPresent') right before XDL_Present (remote.py), and the
    game's Stage::doDraw is exactly Clear, the stage's draw, Present. Wrapping
    runCallbacks on the manager instance puts the positions in place after every
    plugin's afterUpdate (so none of them sees drawn positions) and back after
    every plugin's onPresent (so their overlays line up with what was drawn)."""
    _smooth_motion_hooks = True

    def __init__(self, manager, inner, plugin):
        self.manager, self.inner, self.plugin = manager, inner, plugin

    def __call__(self, cbname):
        plugin = self.plugin
        if plugin is not None and not plugin.alive():
            self.release()
            plugin = None
        if plugin is None:
            return self.inner(cbname)
        if cbname == 'afterUpdate':
            if plugin.extra_frame:      # an extra frame: no update happened, so no afterUpdate
                plugin.draw_begin()
                return None
            result = self.inner(cbname)
            plugin.draw_begin()
            return result
        if cbname == 'onPresent':
            try:
                return self.inner(cbname)
            finally:
                plugin.draw_end()
                plugin.presenting()
        if cbname == 'beforeUpdate':
            plugin.frame_begin()
        return self.inner(cbname)

    def release(self):
        """Positions back, then pass everything straight through; unwrapped
        when nothing has wrapped the manager on top of this."""
        plugin, self.plugin = self.plugin, None
        if plugin is not None:
            plugin.draw_end()
            plugin.stop_frames()
        manager = self.manager
        if manager.__dict__.get('runCallbacks') is self:
            inner = self.inner
            if getattr(inner, '__self__', None) is manager and \
                    getattr(inner, '__func__', None) is type(manager).__dict__.get('runCallbacks'):
                del manager.runCallbacks
            else:
                manager.runCallbacks = inner


def install_hooks(manager, plugin):
    if manager is None or not callable(getattr(manager, 'runCallbacks', None)) \
            or not hasattr(manager, '__dict__'):
        return None
    current = manager.__dict__.get('runCallbacks')
    if current is not None and getattr(current, HOOKS_MARK, False):
        current.release()        # an earlier copy of this plugin (stock SBPE has no onUnload)
    hooks = Hooks(manager, manager.runCallbacks, plugin)
    manager.runCallbacks = hooks
    return hooks


def jumps_into(read_u8, read_i32, entry, lo, hi):
    """Whether the code at `entry` is a jmp rel32 to an address in [lo, hi)."""
    if read_u8(entry) != 0xE9:
        return False
    target = (entry + 5 + read_i32(entry + 1)) & 0xFFFFFFFF
    return lo <= target < hi


def barsteak_module_state(refs=None):
    """None: no BarSteak client module in this process. True: it is loaded
    and its frame pacing is in the game (it smooths BarSteak sessions itself,
    as its Graphics menu row says). False: loaded without its frame pacing
    (fps_cap=1, another game build, or its hooks were refused): it does not
    smooth, and this plugin must not wait for it (USER-REPORTED 2026-12-09:
    still nothing smoothing on Windows)."""
    if platform.system() != 'Windows':
        return None
    try:
        import ctypes
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.GetModuleHandleW.restype = ctypes.c_void_p
        k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        base = k.GetModuleHandleW(BARSTEAK_MODULE)
        if not base:
            return None
        # Only this build's code is read: the module hooks nothing elsewhere.
        if refs is None or any(int(ffi.cast('uintptr_t', refs[name])) != address for name, address in BUILD.items()):
            return False
        size = ctypes.c_uint32.from_address(base + ctypes.c_uint32.from_address(base + 0x3C).value + 0x50).value
        u8 = lambda a: ctypes.c_uint8.from_address(a).value          # noqa: E731
        i32 = lambda a: ctypes.c_int32.from_address(a).value         # noqa: E731
        return all(jumps_into(u8, i32, entry, base, base + size) for entry in MODULE_PACING_ENTRIES)
    except Exception:
        logging.exception('Smooth Motion: reading the BarSteak module failed; not waiting for it')
        return False


# ============================================================================
# Extra frames (fps_max): the game's own sleep between steps, filled with frames
# ============================================================================
class Frames(object):
    """WorldClient::doTimePasses sleeps (10 - elapsed) ms when no step is due;
    that is the game's only usleep call, and MinGW's usleep is Sleep(ms). In
    its place a Windows timer is started for the same ms at the same moment,
    frames are drawn while one fits (each must be done RESERVE_S before the
    sleep would end), then the timer is waited for: the game wakes, steps and
    sends when Sleep would have woken it. An extra frame is only a draw: no
    input, no update, no step, no other plugin's beforeUpdate/afterUpdate
    (their onPresent still draws).
    Stage::doDraw's dt (the camera's and animations' time) is shared out: each
    frame gets the time since the frame before, and the total is the game's own.
    `native` is the game side (Native on Windows, a fake in the tests)."""

    def __init__(self, plugin, native):
        self.plugin, self.native = plugin, native
        self.fps_max = FPS_MAX_LIMIT
        self.costs = collections.deque(maxlen=COST_SAMPLES)       # s, draw call to Present returned
        self.presents = collections.deque(maxlen=PRESENT_SAMPLES)  # s in XDL_Present
        self.naps = collections.deque([0.002], maxlen=COST_SAMPLES)  # s a usleep(1000) took
        self.stage = None
        self.last_start = None      # perf s the newest frame (any kind) began drawing
        self.last_extra = -1e9
        self.credit = 0.0           # frames of fps_max budget saved up
        self.credit_at = None
        self.pause_until = -1e9
        self.pause_s = PAUSE_S[0]
        self.given = None           # NowMS the draws have been given time up to (None: the game's own dt)
        self.draw_from = None
        self.present_from = None
        self.extra = 0              # extra frames drawn (Stats takes and clears these)
        self.late = 0
        self.late_total = 0
        self.last_late = -1e9

    def clock(self):
        return self.plugin.clock()

    def _earn(self, now):
        if self.credit_at is not None:
            self.credit = min(CREDIT_MAX, self.credit + (now - self.credit_at) * self.fps_max)
        self.credit_at = now

    def _spend(self, now):
        self._earn(now)
        self.credit = max(-CREDIT_MAX, self.credit - 1.0)
        self.last_start = now

    def extras_why(self):
        """None when extra frames may run, else why not: 'vsync' (the game's
        VSync is on), 'driver' (VSync is off in the game but Presents wait for
        the display: the graphics driver's VSync?) or 'measuring'. VSync is the
        game's own swap interval, as on the Mac (USER-REPORTED 2026-12-09: 1.2
        decided by Present times alone, and any one Present of 1.5 ms in the
        last 60 counted as VSync on)."""
        interval = self.native.swap_interval()
        if interval:                        # 1, or -1 (adaptive)
            return 'vsync'
        p = self.presents
        if len(p) < PRESENT_SAMPLES // 2:
            return 'measuring'
        waited = sum(1 for s in p if s >= PRESENT_VSYNC_S)
        if waited > len(p) * PRESENT_WAIT_SHARE:
            return 'vsync' if interval is None else 'driver'
        return None

    def vsync_off(self):
        return self.extras_why() is None

    def wanted(self, now):
        return (self.fps_max > 0 and now >= self.pause_until and self.stage is not None
                and self.costs and self.vsync_off() and self.plugin.frames_wanted())

    # -- the game's own frames (Stage::Run's call of Stage::doDraw) ---------------
    def on_draw(self, stage, dt):
        d = dt
        try:
            d = self.stock_dt(stage, dt)
        except Exception:
            self.stop('sharing out the draw time failed')
            d = dt
        self.native.draw(stage, d)
        try:
            self.stock_drawn()
        except Exception:
            pass

    def stock_dt(self, stage, dt):
        """Stage::Run is about to draw with dt ms since its last frame: the dt to use."""
        now = self.clock()
        self.stage = stage
        self._spend(now)
        self.draw_from, self.present_from = now, None
        if self.given is None:
            return dt
        native = self.native
        if now - self.last_extra >= ACCOUNT_IDLE_S:      # no extra frames lately: the game's own times again
            d = max(0, native.last_time(stage) + dt - self.given)
            self.given = None
            return d
        n = native.now_ms()
        d = max(0, n - self.given)
        self.given = max(self.given, n)
        return d

    def stock_drawn(self):
        now = self.clock()
        if self.draw_from is not None:
            self.costs.append(now - self.draw_from)
            if self.present_from is not None:
                self.presents.append(now - self.present_from)
        self.draw_from = self.present_from = None

    def presenting(self):
        """Every plugin's onPresent is done; XDL_Present comes next."""
        self.present_from = self.clock()

    # -- the game's sleep (doTimePasses' usleep call) -------------------------------
    def sleep(self, us):
        native = self.native
        if not 0 < us <= 999999 or not self.wanted(self.clock()):
            return native.usleep(us)          # the game's own usleep, as shipped
        ms = (us + 999) // 1000               # what MinGW's usleep passes to Sleep
        start = self.clock()
        if not native.timer_start(ms):
            return native.usleep(us)
        target = start + ms / 1000.0
        try:
            while self.wanted(self.clock()):
                due = self.plan(self.clock(), target)
                if due is None:
                    break
                self.wait_until(due)
                end = self.draw_extra()
                if end > target - RESERVE_S / 2:
                    self.ran_late(target - end)
                    break
        except Exception:
            self.stop('an extra frame failed')
        native.timer_wait()
        return 0

    def plan(self, now, target):
        """When the next extra frame may start, or None if none fits before the game wakes."""
        self._earn(now)
        due = max(now, self.last_start + 1.0 / self.fps_max)
        if self.credit < 1.0:
            due = max(due, now + (1.0 - self.credit) / self.fps_max)
        if due + max(self.costs) + RESERVE_S > target:
            return None
        return due

    def wait_until(self, t):
        """A high-resolution timer when Windows has one (10 1803 and later);
        else 1 ms sleeps while they cannot overshoot, then yields (Sleep(0))."""
        native = self.native
        left = t - self.clock()
        if left > 0.0007:
            native.nap(left - 0.0005)          # timers wake a little late: the rest is yields
        while True:
            left = t - self.clock()
            if left <= 0:
                return
            if left > max(self.naps):
                t0 = self.clock()
                native.usleep(1000)
                self.naps.append(self.clock() - t0)
            else:
                native.yield_cpu()

    def draw_extra(self):
        native, plugin, stage = self.native, self.plugin, self.stage
        n = native.now_ms()
        if self.given is None:
            self.given = native.last_time(stage)    # Stage::Run's frames have had time up to here
        dt = max(0, n - self.given)
        self.given = max(self.given, n)
        t0 = self.clock()
        self._spend(t0)
        self.last_extra, self.present_from = t0, None
        plugin.extra_begin()
        try:
            native.draw(stage, dt)
        finally:
            t1 = self.clock()
            plugin.extra_end(t1)
        self.costs.append(t1 - t0)
        if self.present_from is not None:
            self.presents.append(t1 - self.present_from)
        self.present_from = None
        self.extra += 1
        return t1

    def ran_late(self, left_s):
        now = self.clock()
        if now - self.last_late > PAUSE_S[1]:
            self.pause_s = PAUSE_S[0]       # a minute without one: start again from the short pause
        self.late += 1
        self.late_total += 1
        self.last_late = now
        self.pause_until = now + self.pause_s
        logging.info('Smooth Motion: an extra frame ended %.2f ms before the game would wake (wanted %.1f ms); '
                     'extra frames pause %.0f s', left_s * 1000.0, RESERVE_S * 1000.0, self.pause_s)
        self.pause_s = min(PAUSE_S[1], self.pause_s * 2)

    def stop(self, why):
        self.fps_max = 0
        self.plugin.fps_stopped = True
        logging.exception('Smooth Motion: no more extra frames until it reloads (%s)', why)


# mvmmoclient.exe, the StarBreak for Windows build SBPE 1.7.0 runs. Nothing is
# read or written unless SBPE's own XDL_Clear/XDL_Present are these addresses
# and every byte listed here is as shown.
BUILD = {'XDL_Clear': 0x4e33c0, 'XDL_Present': 0x4e5df0}
ENTRY = {
    'usleep': (0x579280, '83ec1c837c2420007507b800000000eb36'),
    'Stage::doDraw': (0x465050, '5589e583ec188b412c890424894df4e85ce30700'),
    'TimeUtil::NowMS': (0x40a290, '5589e557565383ec2c8d45d8890424e88c991700'),
}
# (first byte, bytes, offset of the call): the game's only call of each
CALLS = {
    # WorldClient::doTimePasses, no step due: mov [esp],eax; call usleep; lea eax,[ebp-0x4c]
    'sleep': (0x4e0b2b, '890424e84d8709008d45b4', 3),
    # Stage::Run: mov ecx,ebx; push eax; mov [esp],esi; call Stage::doDraw; mov [ebx+0x48],edi
    'draw': (0x4650a8, '89d950893424e89dffffff897b48', 6),
}


def rel32(call_at, target):
    """E8 operand: target relative to the end of the 5-byte call at call_at."""
    return struct.pack('<i', ((target - (call_at + 5) + 0x80000000) & 0xffffffff) - 0x80000000)


def adapter_from_thiscall(callback):
    """thiscall f(ECX=this, int) that pops its argument (RET 4), as Stage::Run
    calls Stage::doDraw -> cdecl callback(this, int)."""
    return (b'\x55\x89\xe5\x83\xe4\xf0\x83\xec\x10'      # push ebp; mov ebp,esp; and esp,-16; sub esp,16
            b'\x8b\x45\x08\x89\x44\x24\x04\x89\x0c\x24'  # mov eax,[ebp+8]; mov [esp+4],eax; mov [esp],ecx
            b'\xb8' + struct.pack('<I', callback) +       # mov eax,callback
            b'\xff\xd0\x89\xec\x5d\xc2\x04\x00')          # call eax; mov esp,ebp; pop ebp; ret 4


def adapter_to_thiscall(target):
    """cdecl f(this, int) -> thiscall target(ECX=this, int); ESP comes back from
    EBP, so the target's RET 4 does not matter (Rapid Skein's call_thunk)."""
    return (b'\x55\x89\xe5\x83\xe4\xf0\x83\xec\x10'      # push ebp; mov ebp,esp; and esp,-16; sub esp,16
            b'\x8b\x4d\x08\x8b\x45\x0c\x89\x04\x24'      # mov ecx,[ebp+8]; mov eax,[ebp+12]; mov [esp],eax
            b'\xb8' + struct.pack('<I', target) +         # mov eax,target
            b'\xff\xd0\x89\xec\x5d\xc3')                  # call eax; mov esp,ebp; pop ebp; ret


class Native(object):
    """The game side of extra frames on Windows: the two calls in CALLS are
    pointed at this plugin (and back when it unloads). The callbacks and the two
    adapters are made once per game process and kept in SBPE's refs, so a
    reloaded plugin reuses them; they hand each call to the loaded plugin, or
    straight to the game when there is none."""

    def __init__(self, refs, ctypes=None):
        if platform.system() != 'Windows' or ffi.sizeof('void *') != 4:
            raise RuntimeError('needs Windows SBPE and its 32-bit PyPy')
        for name, address in BUILD.items():
            live = refs.get(name)
            if live is None or int(ffi.cast('uintptr_t', live)) != address:
                raise RuntimeError('not the StarBreak build this was made for (%s)' % name)
        if ctypes is None:
            import ctypes
        self.ctypes, self.refs = ctypes, refs
        for name, (address, code) in ENTRY.items():
            if ctypes.string_at(address, len(code) // 2) != bytes.fromhex(code):
                raise RuntimeError('%s is not the expected code' % name)
        k = self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        k.VirtualAlloc.restype = ctypes.c_void_p
        k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong, ctypes.c_ulong]
        k.VirtualProtect.restype = ctypes.c_int
        k.VirtualProtect.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        k.FlushInstructionCache.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        k.CreateWaitableTimerW.restype = ctypes.c_void_p
        k.CreateWaitableTimerW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k.SetWaitableTimer.restype = ctypes.c_int
        k.SetWaitableTimer.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_longlong), ctypes.c_long,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        k.WaitForSingleObject.restype = ctypes.c_ulong
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k.Sleep.argtypes = [ctypes.c_ulong]
        k.CreateWaitableTimerExW.restype = ctypes.c_void_p
        k.CreateWaitableTimerExW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
        box = refs.get(NATIVE_KEY)
        if box is None:
            box = self._make_box()
        self.box = box
        for name in CALLS:
            self.site(name)         # the game's call or ours; anything else raises
        self._get_interval, self._interval, self._interval_at = False, None, -1e9

    def _make_box(self):
        box = {'on_sleep': None, 'on_draw': None}
        # A plain (not high-resolution) timer: due when Sleep(ms) started at the same moment would end.
        box['timer'] = self.kernel.CreateWaitableTimerW(None, 1, None)
        if not box['timer']:
            raise self.ctypes.WinError(self.ctypes.get_last_error())
        # For pacing extra frames only (CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS); 0 if none.
        box['nap'] = self.kernel.CreateWaitableTimerExW(None, None, 0x2, 0x1f0003) or 0
        box['usleep'] = ffi.cast('int(*)(unsigned int)', ENTRY['usleep'][0])
        box['now'] = ffi.cast('int(*)(void)', ENTRY['TimeUtil::NowMS'][0])
        box['draw'] = ffi.cast('void(*)(void *, int)', self._allocate(adapter_to_thiscall(ENTRY['Stage::doDraw'][0])))

        def sleep_hook(us):       # kept for the whole process: only hands over
            handler = box['on_sleep']
            if handler is not None:
                try:
                    return handler(us)
                except BaseException:
                    box['on_sleep'] = None
            return box['usleep'](us)

        def draw_hook(stage, dt):
            handler = box['on_draw']
            if handler is not None:
                try:
                    handler(stage, dt)
                    return
                except BaseException:
                    box['on_draw'] = None
            box['draw'](stage, dt)
        box['sleep_cb'] = ffi.callback('int(unsigned int)', sleep_hook)
        box['draw_cb'] = ffi.callback('void(void *, int)', draw_hook)
        box['targets'] = {
            'sleep': int(ffi.cast('uintptr_t', box['sleep_cb'])),
            'draw': self._allocate(adapter_from_thiscall(int(ffi.cast('uintptr_t', box['draw_cb'])))),
        }
        self.refs[NATIVE_KEY] = box
        return box

    def _allocate(self, code):
        ctypes, k = self.ctypes, self.kernel
        address = k.VirtualAlloc(None, len(code), 0x3000, 0x04)
        if not address:
            raise ctypes.WinError(ctypes.get_last_error())
        ctypes.memmove(address, code, len(code))
        old = ctypes.c_ulong()
        if not k.VirtualProtect(address, len(code), 0x20, ctypes.byref(old)):
            raise ctypes.WinError(ctypes.get_last_error())
        k.FlushInstructionCache(ctypes.c_void_p(-1), address, len(code))
        return address

    def _write(self, address, data):
        ctypes, k = self.ctypes, self.kernel
        old = ctypes.c_ulong()
        if not k.VirtualProtect(address, len(data), 0x40, ctypes.byref(old)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            ctypes.memmove(address, data, len(data))
        finally:
            k.VirtualProtect(address, len(data), old.value, ctypes.byref(ctypes.c_ulong()))
            k.FlushInstructionCache(ctypes.c_void_p(-1), address, len(data))

    def site(self, name):
        """'game' (as shipped) or 'ours' (pointed at this plugin's callback)."""
        start, code, at = CALLS[name]
        code = bytes.fromhex(code)
        live = self.ctypes.string_at(start, len(code))
        if live == code:
            return 'game'
        box = self.refs.get(NATIVE_KEY)
        if box is not None and live[:at + 1] == code[:at + 1] and live[at + 5:] == code[at + 5:] \
                and live[at + 1:at + 5] == rel32(start + at, box['targets'][name]):
            return 'ours'
        raise RuntimeError('the game\'s %s call is not the expected code' % name)

    def attach(self, owner, on_sleep, on_draw):
        box = self.box
        box['owner'], box['on_sleep'], box['on_draw'] = owner, on_sleep, on_draw
        for name, (start, code, at) in CALLS.items():
            if self.site(name) == 'game':
                self._write(start + at + 1, rel32(start + at, box['targets'][name]))

    def detach(self, owner):
        """Gives the calls back, unless a newer copy of the plugin has them now."""
        box = self.box
        if box.get('owner') is not owner:
            return
        box['owner'] = box['on_sleep'] = box['on_draw'] = None
        for name, (start, code, at) in CALLS.items():
            if self.site(name) == 'ours':
                self._write(start + at + 1, bytes.fromhex(code)[at + 1:at + 5])

    def usleep(self, us):
        return self.box['usleep'](us)

    def timer_start(self, ms):
        due = self.ctypes.c_longlong(-10000 * ms)     # relative, 100 ns units
        return bool(self.kernel.SetWaitableTimer(self.box['timer'], self.ctypes.byref(due), 0, None, None, 0))

    def timer_wait(self):
        self.kernel.WaitForSingleObject(self.box['timer'], 0xffffffff)

    def yield_cpu(self):
        self.kernel.Sleep(0)

    def nap(self, seconds):
        """Sleeps about `seconds` on the high-resolution timer; False if there is none."""
        timer = self.box.get('nap')
        if not timer:
            return False
        due = self.ctypes.c_longlong(-max(1, int(seconds * 1e7)))
        if not self.kernel.SetWaitableTimer(timer, self.ctypes.byref(due), 0, None, None, 0):
            return False
        self.kernel.WaitForSingleObject(timer, 0xffffffff)
        return True

    def now_ms(self):
        return self.box['now']()

    def _find_interval(self):
        """SDL_GL_GetSwapInterval of the SDL2.dll the game has loaded (nothing is loaded here)."""
        try:
            ctypes, k = self.ctypes, self.kernel
            k.GetModuleHandleW.restype = ctypes.c_void_p
            k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            k.GetProcAddress.restype = ctypes.c_void_p
            k.GetProcAddress.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            sdl = k.GetModuleHandleW('SDL2.dll')
            address = k.GetProcAddress(sdl, b'SDL_GL_GetSwapInterval') if sdl else None
            return ffi.cast('int(*)(void)', address) if address else None
        except Exception:
            logging.exception('Smooth Motion: reading VSync from SDL2.dll failed; Present times decide')
            return None

    def swap_interval(self):
        """The game's VSync: 0 off, 1 on, -1 adaptive; None if SDL could not be asked."""
        now = time.perf_counter()
        if now - self._interval_at < INTERVAL_READ_S:
            return self._interval
        self._interval_at = now
        if self._get_interval is False:
            self._get_interval = self._find_interval()
        if self._get_interval is None:
            self._interval = None
        else:
            try:
                self._interval = int(self._get_interval())
            except Exception:
                self._interval, self._get_interval = None, None
        return self._interval

    def draw(self, stage, dt):
        self.box['draw'](stage, dt)

    def last_time(self, stage):
        return ffi.cast('struct Stage *', stage).lastTimeMS


# ============================================================================
# SBPE plugin
# ============================================================================
class Plugin(PluginBase):
    def onInit(self):
        c = self.config
        c.option('mode', 'between')
        c.option('barsteak_servers', '193.122.239.245')
        c.options('int', {'snap': 64, 'fps_max': FPS_MAX_LIMIT, 'status_y': 44, 'status_size': 14,
                          'log_every': 60, 'notice_seconds': 15, 'notice_y': 112})
        c.options('bool', {'defer_to_barsteak': True, 'show_status': False})
        layout = Layout(ffi)
        self.layout = layout
        self.reader = WorldReader(ffi, layout)
        # One int32 pointer for all memory: mem[i] is the word at 4 * (i + 1).
        self.smoother = Smoother(ffi.cast('int32_t *', 4), layout)
        self.clock = time.perf_counter
        self.module_check = lambda: barsteak_module_state(self.refs)
        self.world = None
        self.new_frame = True
        self.failed = False
        self.state = None
        self.label = None
        self._settings_at = -1e9
        self._defer_at = -1e9
        self._deferred = False
        self._module = None
        self._module_at = -1e9
        self._module_noted = False
        self.shown = [None, None, None]  # ms from draw to on screen: frame between steps, step frame, extra frame
        self.frames = None           # extra frames (Frames), when the game's two calls could be taken
        self.extra_frame = False
        self.fps_stopped = False
        self._native_tried = False
        self.pending = None
        self.shown_ms = 0.0
        self.stats = Stats(self.clock())
        self.notice = None            # (text, color) shown at the top of the screen until notice_until
        self.notice_until = -1e9
        self.notice_label = None
        self.frames_why = None        # why there are no extra frames, for the notice
        self.explained_extras = self._explained_at = None
        self._stats_first = True
        self.read_settings(self.clock())
        self.hooks = install_hooks(getattr(self.refs, 'manager', None), self)
        logging.info('Smooth Motion %s ready: mode %s, fps_max %d%s', VERSION, c.mode, self.fps_max,
                     '' if self.hooks else ' (fallback: own callbacks; another plugin may see drawn positions)')
        self.update_frames()
        # Seen on the title screen too: the plugin is installed and loaded.
        self.announce(0xffffff, 'Smooth Motion %s loaded: it starts when you are in a world' % VERSION)

    # -- settings, gating ---------------------------------------------------
    def read_settings(self, now):
        self._settings_at = now
        c = self.config
        mode = str(c.mode).strip().lower()
        if mode not in MODES:
            if getattr(self, '_bad_mode', None) != mode:
                logging.warning('Smooth Motion: mode "%s" unknown (between, ahead, off); using between', mode)
            self._bad_mode = mode
            mode = 'between'
        self.mode = MODES[mode]
        self.mode_name = mode
        self.snap_mp = max(0, c.snap) * MP_PER_PX
        fps = c.fps_max
        if not 0 <= fps <= FPS_MAX_LIMIT:
            if getattr(self, '_bad_fps', None) != fps:
                logging.warning('Smooth Motion: fps_max = %d is outside 0..%d; using %d',
                                fps, FPS_MAX_LIMIT, max(0, min(FPS_MAX_LIMIT, fps)))
            self._bad_fps = fps
        self.fps_max = max(0, min(FPS_MAX_LIMIT, fps))
        if getattr(self, 'frames', None) is not None and not self.fps_stopped:
            self.frames.fps_max = self.fps_max
        if getattr(self, 'hooks', None) is not None:
            self.update_frames()
        self.defer = c.defer_to_barsteak
        self.servers = c.barsteak_servers

    def alive(self):
        active = getattr(getattr(self.refs, 'manager', None), '_active', None)
        return active is None or any(p is self for p in active.values())

    def host(self, wc):
        conn = wc.serverConnection
        if conn == ffi.NULL or int(conn.state) != CONNECTED or conn.hostname.s == ffi.NULL:
            return None
        return ffi.string(conn.hostname.s, 256).decode('utf-8', 'replace')

    def deferred(self, wc, now):
        """BarSteak session with the BarSteak module loaded: it smooths itself."""
        if now - self._defer_at < 1.0:
            return self._deferred
        self._defer_at = now
        result = False
        if self.defer:
            if now - self._module_at >= 5.0:
                self._module_at = now
                self._module = self.module_check()
            barsteak = host_is_barsteak(self.host(wc), self.servers)
            result = bool(self._module) and barsteak
            note = barsteak and self._module is False
            if note and not self._module_noted:
                logging.info('Smooth Motion: BarSteak session, but the BarSteak module\'s frame pacing is not in the '
                             'game (fps_cap=1, or its hooks were refused: see BarSteak\'s client.log); this plugin smooths')
            self._module_noted = note
        self._deferred = result
        return result

    # -- extra frames ---------------------------------------------------------
    def update_frames(self):
        """Takes the game's sleep and draw calls the first time fps_max is above 0."""
        if self.frames is not None or self._native_tried or self.fps_max <= 0 or self.hooks is None:
            return
        self._native_tried = True
        try:
            native = Native(self.refs)
        except Exception as e:
            self.frames_why = str(e)
            logging.info('Smooth Motion: no extra frames: %s', e)
            return
        try:
            self.attach_frames(native)
        except Exception:
            self.frames_why = 'taking the game\'s calls failed (remote.log)'
            logging.exception('Smooth Motion: no extra frames: taking the game\'s calls failed')
            try:
                native.detach(None)
            except Exception:
                logging.exception('Smooth Motion: putting the game\'s calls back failed')

    def attach_frames(self, native):
        frames = Frames(self, native)
        frames.fps_max = self.fps_max
        native.attach(frames, frames.sleep, frames.on_draw)
        self.frames = frames
        logging.info('Smooth Motion: extra frames up to %d a second when VSync is off', self.fps_max)

    def stop_frames(self):
        frames, self.frames = self.frames, None
        self.extra_frame = False
        if frames is not None:
            try:
                frames.native.detach(frames)
            except Exception:
                logging.exception('Smooth Motion: putting the game\'s calls back failed')

    def frames_wanted(self):
        return self.hooks is not None and not self.failed and self.mode != 0 and self.state == 'active'

    def extra_begin(self):
        self.extra_frame = True
        self.new_frame = True

    def extra_end(self, now):
        self.extra_frame = False
        self.learn_shown(now)
        self.draw_end()
        self.new_frame = True       # the game's own frame comes next, without a beforeUpdate

    def presenting(self):
        if self.frames is not None:
            self.frames.presenting()

    def set_state(self, state, why):
        if state != self.state:
            self.state = state
            logging.info('Smooth Motion: %s', why)
            self.explain(state)

    # -- what the player sees (USER-REPORTED 2026-12-08: "the smoothing plugin
    # didn't work"; every waiting state was only in remote.log) ---------------
    def announce(self, color, text):
        seconds = self.config.notice_seconds
        if seconds <= 0:
            self.notice = None
            return
        self.notice = (text, color)
        self.notice_until = self.clock() + seconds

    def extras_key(self):
        """Why there are no extra frames ('none', 'fps_max', 'vsync', 'driver'), or None: up to fps_max."""
        f = self.frames
        if f is None or self.fps_stopped:
            return 'none'
        if self.fps_max <= 0:
            return 'fps_max'
        why = f.extras_why()
        return None if why == 'measuring' else why

    def extras_now(self):
        return self.extras_key() is None

    def explain(self, state):
        if state == 'active':
            key = self.explained_extras = self.extras_key()
            self._explained_at = self.clock()
            if key == 'none':
                extra = '; no extra frames: %s' % (self.frames_why or 'stopped (remote.log)')
            elif key == 'fps_max':
                extra = '; fps_max = 0, so no extra frames'
            elif key == 'vsync':
                extra = '; VSync is on, so no extra frames'
            elif key == 'driver':
                extra = '; no extra frames: VSync is off, but frames wait for the display (graphics driver VSync?)'
            else:
                extra = ', up to %d fps' % self.fps_max
            logging.info('Smooth Motion: on screen: Smooth Motion on (%s%s)', self.mode_name, extra)
            self.announce(0x80ff80, 'Smooth Motion on (%s%s)' % (self.mode_name, extra))
        elif state == 'idle':
            self.announce(0xffd080, 'Smooth Motion: nothing to smooth, every frame is already a step (VSync on?). '
                                    'Untick VSync in Graphics to use it.')
        elif state == 'barsteak':
            self.notice = None      # BarSteak's own Smooth Motion: no line, remote.log says so
        elif state == 'off':
            self.announce(0xc0c0c0, 'Smooth Motion off (mode = off in config.ini)')

    def draw_notice(self, now):
        if self.state == 'active' and self._explained_at is not None and \
                now - self._explained_at >= EXPLAIN_GAP_S and self.extras_key() != self.explained_extras:
            self.explain('active')      # VSync ticked or unticked, or extra frames stopped
        if self.notice is None or now >= self.notice_until:
            return
        if self.notice_label is None:
            self.notice_label = util.PlainText(font=b'HemiHeadBold')
        text, color = self.notice
        self.notice_label.size = 16
        self.notice_label.color = color
        self.notice_label.text = text
        self.notice_label.draw(self.refs.windowW // 2, self.config.notice_y, anchorX=0.5)

    # -- the draw window ----------------------------------------------------
    def frame_begin(self):
        """Start of a frame (SBPE beforeUpdate, before input and the step):
        the previous frame's Present has just returned, so that frame is on
        screen now (VSync) or about to be (no VSync). How long that took after
        its draw began is learned per kind of frame (a step's, or one between
        steps): with VSync they differ a lot (144 Hz: a step frame is drawn at
        once and waits ~7 ms; the frame between waits for the 10 ms floor first,
        then ~3 ms)."""
        self.learn_shown(self.clock())
        self.draw_end()
        self.new_frame = True

    def learn_shown(self, now):
        pending, self.pending = self.pending, None
        if pending is not None:
            kind, began = pending
            sample = now * 1000.0 - began
            if 0 <= sample <= SHOWN_MAX_MS:
                known = self.shown[kind]
                self.shown[kind] = sample if known is None else known + (sample - known) * SHOWN_RATE

    def draw_begin(self):
        """After every plugin's afterUpdate, just before XDL_Clear."""
        sm = self.smoother
        if sm.saved:
            self.draw_end()
        if self.failed:
            return
        t0 = self.clock()
        try:
            self._draw_begin(t0)
        except Exception:
            self.failed = True
            self.draw_end()
            logging.exception('Smooth Motion stopped after an error; frames are drawn as shipped until it reloads')
            self.announce(0xffa060, 'Smooth Motion stopped after an error (see remote.log); frames are drawn as shipped')
        self.stats.cost += self.clock() - t0

    def _draw_begin(self, t0):
        if t0 - self._settings_at >= 0.5:
            self.read_settings(t0)
        new_frame, self.new_frame = self.new_frame, False
        sm, stats = self.smoother, self.stats
        wc = self.refs.WorldClient
        cw = wc.clientWorld if wc is not None and wc != ffi.NULL else ffi.NULL
        if new_frame:
            stats.frames += 1
            if cw != ffi.NULL:
                last = wc.lastUpdate
                if last != stats.last_step:
                    stats.last_step = last
                    stats.steps += 1
        if cw == ffi.NULL or self.mode == 0:
            if self.world is not None:
                sm.reset()
                self.world = None
            if self.mode == 0:
                self.set_state('off', 'off (mode = off)')
            return
        world = (int(ffi.cast('uintptr_t', wc)), int(ffi.cast('uintptr_t', cw)))
        if world != self.world:
            sm.reset()
            self.world = world
        if self.deferred(wc, t0):
            if sm.tracks:
                sm.reset()
            self.set_state('barsteak', 'BarSteak session with the BarSteak module: its own Smooth Motion '
                                       '(Graphics menu) is used, this plugin waits')
            return
        if not new_frame:            # a second Clear in one frame: draw again, count nothing
            sm.apply(self.shown_ms, self.mode == 2)
            return
        raw = self.reader.collect(cw)
        now_ms = t0 * 1000.0
        last = wc.lastUpdate
        kind = 2 if self.extra_frame else 1 if last != sm.step_t else 0
        sm.frame(last, raw, now_ms, self.snap_mp)
        # Drawn for the moment the frame will be on screen, not the moment it is drawn.
        self.pending = (kind, now_ms)
        self.shown_ms = now_ms + (self.shown[kind] or 0.0)
        moved = sm.apply(self.shown_ms, self.mode == 2)
        stats.objects = len(raw) // 2
        stats.moved = max(stats.moved, moved)
        if sm.active:
            self.set_state('active', 'drawing %s steps (frames come between steps)' % self.mode_name)
        elif len(sm.history) >= ACTIVE_ON:
            self.set_state('idle', 'waiting: every frame is a step (VSync on a 60 Hz display?), nothing changed')

    def draw_end(self):
        """After every plugin's onPresent, just before XDL_Present."""
        sm = getattr(self, 'smoother', None)
        if sm is None or not sm.saved:
            return
        t0 = self.clock()
        try:
            sm.restore()
        except Exception:
            self.failed = True
            logging.exception('Smooth Motion: putting positions back failed')
        self.stats.cost += self.clock() - t0

    # -- SBPE callbacks -----------------------------------------------------
    def beforeUpdate(self):
        if self.hooks is None:
            self.frame_begin()

    def afterUpdate(self):
        if self.hooks is None:
            self.draw_begin()

    def onPresent(self):
        now = self.clock()
        line = self.stats.roll(now, self)
        gap = self.config.log_every
        if self._stats_first and self.state == 'active':
            gap = min(gap, FIRST_STATS_S)
        if line and self.config.log_every > 0 and now - self.stats.logged >= gap:
            self.stats.logged = now
            self._stats_first = self._stats_first and self.state != 'active'
            logging.info('Smooth Motion: %s', line)
        if self.config.show_status:
            self.draw_status()
        try:
            self.draw_notice(now)
        except Exception:
            logging.exception('Smooth Motion: drawing its notice failed')
            self.notice = None
        if self.hooks is None:
            self.draw_end()

    def draw_status(self):
        if self.label is None:
            self.label = util.PlainText(font=b'HemiHeadBold')
        self.label.size = max(6, min(60, self.config.status_size))
        self.label.color = 0x80ff80 if self.state == 'active' else 0xc0c0c0
        self.label.text = self.stats.text or 'smooth motion: %s' % (self.state or 'starting')
        self.label.draw(self.refs.windowW - 4, self.config.status_y, anchorX=1)

    def onUnload(self):
        self.detach()

    def detach(self):
        hooks, self.hooks = getattr(self, 'hooks', None), None
        if hooks is not None and hooks.plugin is self:
            hooks.release()
        else:
            self.draw_end()
            self.stop_frames()

    def __del__(self):
        # stock SBPE drops a reloaded plugin without onUnload: pass through only
        # (the wrapper itself puts positions back on its next call)
        hooks = getattr(self, 'hooks', None)
        if hooks is not None and hooks.plugin is self:
            hooks.plugin = None


class Stats(object):
    """Per-second numbers: frames, steps, Python time per frame."""

    def __init__(self, now):
        self.start = now
        self.logged = now
        self.frames = self.steps = self.objects = self.moved = 0
        self.cost = 0.0
        self.text = ''
        self.last = None
        self.last_step = None

    def roll(self, now, plugin):
        span = now - self.start
        if span < 1.0:
            return None
        frames, steps = self.frames, self.steps
        extra = late = 0
        if plugin.frames is not None:
            extra, late = plugin.frames.extra, plugin.frames.late
            plugin.frames.extra = plugin.frames.late = 0
        per_frame = 1000.0 * self.cost / frames if frames else 0.0
        self.last = {'fps': frames / span, 'steps': steps / span, 'cost_ms': per_frame, 'extra': extra / span,
                     'late': late, 'objects': self.objects, 'moved': self.moved, 'state': plugin.state}
        self.text = 'smooth %s  %.0f fps  %.0f steps/s  %.2f ms' % (
            plugin.mode_name if plugin.state == 'active' else (plugin.state or 'starting'),
            frames / span, steps / span, per_frame)
        line = '%s: %.1f frames/s (%.1f extra), %.1f steps/s, %d objects (%d drawn moved), %.3f ms Python per frame' % (
            plugin.state or 'starting', frames / span, extra / span, steps / span, self.objects, self.moved, per_frame)
        if late:
            line += ', %d extra frames ran late' % late
        self.start, self.frames, self.steps, self.cost, self.moved = now, 0, 0, 0.0, 0
        return line
