"""Native (the Windows game side of extra frames) over emulated 32-bit memory.
Not Windows: the bytes at every address Native reads are mvmmoclient.exe's own
(read from the game file), and kernel32 and ctypes are stand-ins that record
what they are asked. Checks what Native writes into the game's code, what makes
it refuse, the hand-over in its process callbacks, and the timer it sets."""
import ctypes as real_ctypes
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fakegame  # noqa: E402
import load  # noqa: E402
from test_native import read_va  # noqa: E402

GAME = os.path.isfile(load.EXE)


class Memory(object):
    def __init__(self):
        self.bytes = {}
        self.writes = []

    def load(self, address, data):
        for i, b in enumerate(data):
            self.bytes[address + i] = b

    def read(self, address, size):
        try:
            return bytes(self.bytes[address + i] for i in range(size))
        except KeyError:
            raise AssertionError('read of unmapped memory at %#x' % address)

    def write(self, address, data):
        self.read(address, len(data))       # must be mapped
        self.writes.append((address, bytes(data)))
        self.load(address, data)


class Fn(object):
    """A kernel32 function: records calls; restype/argtypes can be set."""

    def __init__(self, impl):
        self.impl, self.calls = impl, []

    def __call__(self, *args):
        self.calls.append(args)
        return self.impl(*args)


class Kernel(object):
    def __init__(self, mem):
        self.mem, self.next, self.protect = mem, 0x10000000, {}

        def alloc(_, size, kind, protect):
            address, self.next = self.next, self.next + 0x10000
            mem.load(address, b'\0' * size)
            self.protect[address] = protect
            return address

        def virtual_protect(address, size, protect, old):
            old._obj.value = self.protect.get(address, 0x20)
            self.protect[address] = protect
            return 1

        def set_timer(handle, due, period, routine, arg, resume):
            return 1
        self.VirtualAlloc = Fn(alloc)
        self.VirtualProtect = Fn(virtual_protect)
        self.FlushInstructionCache = Fn(lambda *a: 1)
        self.CreateWaitableTimerW = Fn(lambda *a: 0x44)
        self.CreateWaitableTimerExW = Fn(lambda *a: 0x48)
        self.SetWaitableTimer = Fn(set_timer)
        self.WaitForSingleObject = Fn(lambda *a: 0)
        self.Sleep = Fn(lambda ms: None)
        self.sdl = 0x6c000000          # SDL2.dll, loaded by the game
        self.GetModuleHandleW = Fn(lambda name: self.sdl if name == 'SDL2.dll' else 0)
        self.GetProcAddress = Fn(lambda module, name: 0x6c012340 if name == b'SDL_GL_GetSwapInterval' else 0)


class Ctypes(object):
    """What Native uses of ctypes, over Memory."""

    def __init__(self, mem):
        self.mem, self.kernel = mem, Kernel(mem)
        for name in ('c_void_p', 'c_int', 'c_ulong', 'c_long', 'c_longlong', 'c_size_t', 'c_wchar_p', 'c_char_p', 'POINTER', 'byref'):
            setattr(self, name, getattr(real_ctypes, name))

    def string_at(self, address, size):
        return self.mem.read(address, size)

    def memmove(self, dst, src, size):
        self.mem.write(dst, bytes(src)[:size])

    def WinDLL(self, name, use_last_error=False):
        assert name == 'kernel32'
        return self.kernel

    def get_last_error(self):
        return 5

    def WinError(self, code=None):
        return OSError('fake WinError')


class Callback(object):
    def __init__(self, sig, fn, address):
        self.sig, self.fn, self.address = sig, fn, address


class Pointer(object):
    """A C function pointer: records its calls."""

    def __init__(self, ctype, address, log):
        self.ctype, self.address, self.log = ctype, address, log

    def __call__(self, *args):
        self.log.append((self.address, args))
        return 0


class FFI32(object):
    """The plugin's ffi as 32-bit PyPy would answer, enough for Native."""

    def __init__(self, real):
        self.real, self.next, self.calls = real, 0x20000000, []
        self.NULL = real.NULL

    def sizeof(self, t):
        return 4 if t == 'void *' else self.real.sizeof(t)

    def callback(self, sig, fn):
        cb, self.next = Callback(sig, fn, self.next), self.next + 0x100
        return cb

    def cast(self, t, v):
        if t == 'uintptr_t' and isinstance(v, (Callback, Pointer)):
            return v.address
        if '(*)' in t:
            return Pointer(t, int(v), self.calls)
        return self.real.cast(t, v)


@unittest.skipUnless(GAME and fakegame.have_cffi(), 'mvmmoclient.exe, cffi or SBPE cdefs missing')
class NativeOnWindowsMemory(unittest.TestCase):
    def setUp(self):
        self.ffi = FFI32(fakegame.build_ffi())
        self.M = load.load(remote=types.SimpleNamespace(ffi=self.ffi, lib=None), name='plugin_smooth_motion_win')
        self.M.platform = types.SimpleNamespace(system=lambda: 'Windows')
        self.mem = Memory()
        self.code = {}
        for address, code in self.M.ENTRY.values():
            self.code[address] = read_va(address, len(code) // 2)
        for start, code, _ in self.M.CALLS.values():
            self.code[start] = read_va(start, len(code) // 2)
        for address, data in self.code.items():
            self.mem.load(address, data)
        self.ct = Ctypes(self.mem)
        self.refs = fakegame.dotdict(XDL_Clear=Pointer('', 0x4e33c0, []), XDL_Present=Pointer('', 0x4e5df0, []))

    def native(self):
        return self.M.Native(self.refs, ctypes=self.ct)

    def game_code(self):
        return {address: self.mem.read(address, len(data)) for address, data in self.code.items()}

    def test_takes_and_gives_back_the_two_calls(self):
        n = self.native()
        self.assertEqual(self.mem.writes and [a for a, _ in self.mem.writes if a < 0x10000000], [])
        n.attach('a', lambda us: 0, lambda stage, dt: None)
        box, M = n.box, self.M
        game_writes = [(a, d) for a, d in self.mem.writes if a < 0x10000000]
        expect = []
        for name, (start, code, at) in M.CALLS.items():
            expect.append((start + at + 1, M.rel32(start + at, box['targets'][name])))
            self.assertEqual(n.site(name), 'ours')
        self.assertEqual(sorted(game_writes), sorted(expect))
        # writable only while written, then the page's own protection again; caches flushed
        protects = self.ct.kernel.VirtualProtect.calls
        self.assertEqual([c[2] for c in protects if c[0] < 0x10000000], [0x40, 0x20, 0x40, 0x20])
        flushed = {c[1] for c in self.ct.kernel.FlushInstructionCache.calls}
        self.assertTrue({a for a, _ in expect} <= flushed)
        n.detach('someone else')
        self.assertNotEqual(self.game_code(), self.code)      # not the owner: left alone
        n.detach('a')
        self.assertEqual(self.game_code(), self.code)
        for name in M.CALLS:
            self.assertEqual(n.site(name), 'game')
        self.assertIsNone(box['on_sleep'])

    def test_adapters_and_targets(self):
        n = self.native()
        box, M = n.box, self.M
        sleep_cb, draw_cb = box['sleep_cb'], box['draw_cb']
        self.assertEqual(sleep_cb.sig, 'int(unsigned int)')
        self.assertEqual(draw_cb.sig, 'void(void *, int)')
        self.assertEqual(box['targets']['sleep'], sleep_cb.address)       # cdecl: called directly
        entry = box['targets']['draw']
        code = M.adapter_from_thiscall(draw_cb.address)
        self.assertEqual(self.mem.read(entry, len(code)), code)
        self.assertEqual(self.ct.kernel.protect[entry], 0x20)              # PAGE_EXECUTE_READ
        call = box['draw'].address
        code = M.adapter_to_thiscall(M.ENTRY['Stage::doDraw'][0])
        self.assertEqual(self.mem.read(call, len(code)), code)
        self.assertEqual(box['usleep'].address, M.ENTRY['usleep'][0])
        self.assertEqual(box['now'].address, M.ENTRY['TimeUtil::NowMS'][0])

    def test_reload_reuses_everything(self):
        first = self.native()
        first.attach('old', lambda us: 1, lambda stage, dt: None)
        allocations = len(self.ct.kernel.VirtualAlloc.calls)
        writes = len(self.mem.writes)
        again = self.native()                     # a reloaded plugin while the calls are ours
        self.assertIs(again.box, first.box)
        again.attach('new', lambda us: 2, lambda stage, dt: None)
        first.detach('old')                       # the old copy's late clean-up changes nothing
        self.assertEqual(again.site('draw'), 'ours')
        self.assertEqual(len(self.ct.kernel.VirtualAlloc.calls), allocations)
        self.assertEqual(len(self.mem.writes), writes)
        self.assertEqual(again.box['sleep_cb'].fn(1000), 2)

    def test_hand_over(self):
        n = self.native()
        box = n.box
        sleep, draw = box['sleep_cb'].fn, box['draw_cb'].fn
        # no plugin: straight to the game's own functions
        sleep(3000)
        draw('stage', 7)
        self.assertEqual(self.ffi.calls[-2:], [(self.M.ENTRY['usleep'][0], (3000,)), (box['draw'].address, ('stage', 7))])
        # a handler that raises is dropped and the game's call still happens, once
        n.attach('a', lambda us: 1 / 0, lambda stage, dt: 1 / 0)
        mark = len(self.ffi.calls)
        self.assertEqual(sleep(4000), 0)
        draw('stage', 8)
        self.assertEqual(self.ffi.calls[mark:], [(self.M.ENTRY['usleep'][0], (4000,)), (box['draw'].address, ('stage', 8))])
        self.assertIsNone(box['on_sleep'])
        self.assertIsNone(box['on_draw'])

    def test_timer_is_the_sleeps_twin(self):
        n = self.native()
        self.assertEqual(self.ct.kernel.CreateWaitableTimerW.calls, [(None, 1, None)])   # plain, manual reset
        n.timer_start(6)
        handle, due, period, routine, arg, resume = self.ct.kernel.SetWaitableTimer.calls[-1]
        self.assertEqual((handle, due._obj.value, period, resume), (0x44, -60000, 0, 0))  # 6 ms from now
        n.timer_wait()
        self.assertEqual(self.ct.kernel.WaitForSingleObject.calls[-1], (0x44, 0xffffffff))
        # pacing: the high-resolution timer (flag 2, TIMER_ALL_ACCESS), relative 100 ns units
        self.assertEqual(self.ct.kernel.CreateWaitableTimerExW.calls, [(None, None, 0x2, 0x1f0003)])
        self.assertTrue(n.nap(0.0015))
        handle, due = self.ct.kernel.SetWaitableTimer.calls[-1][:2]
        self.assertEqual((handle, due._obj.value), (0x48, -15000))
        n.box['nap'] = 0
        self.assertFalse(n.nap(0.0015))

    def test_vsync_is_sdls_swap_interval(self):
        """VSync as the game set it: SDL_GL_GetSwapInterval of the SDL2.dll already
        loaded (nothing is loaded), read at most every INTERVAL_READ_S."""
        n = self.native()
        self.assertEqual(n.swap_interval(), 0)          # the fake pointer answers 0
        k = self.ct.kernel
        self.assertEqual(k.GetModuleHandleW.calls, [('SDL2.dll',)])
        self.assertEqual(k.GetProcAddress.calls, [(0x6c000000, b'SDL_GL_GetSwapInterval')])
        self.assertEqual([c for c in self.ffi.calls if c[0] == 0x6c012340], [(0x6c012340, ())])
        n.swap_interval()
        self.assertEqual(len([c for c in self.ffi.calls if c[0] == 0x6c012340]), 1)   # cached
        n._interval_at = -1e9
        n.swap_interval()
        self.assertEqual(len([c for c in self.ffi.calls if c[0] == 0x6c012340]), 2)
        self.assertEqual(len(k.GetProcAddress.calls), 1)                              # found once

    def test_no_sdl_means_present_times_decide(self):
        self.ct.kernel.sdl = 0
        n = self.native()
        self.assertIsNone(n.swap_interval())
        self.assertEqual(self.ct.kernel.GetProcAddress.calls, [])

    def test_refuses_another_build(self):
        self.refs['XDL_Clear'] = Pointer('', 0x4e3400, [])
        with self.assertRaises(RuntimeError):
            self.native()
        self.assertEqual(self.mem.writes, [])

    def test_refuses_changed_code(self):
        for address in list(self.code):
            mem = dict(self.mem.bytes)
            self.mem.bytes[address + 1] ^= 0xff
            if address == self.M.CALLS['sleep'][0] or address == self.M.CALLS['draw'][0]:
                self.ct.kernel.VirtualAlloc.calls[:] = []
            with self.assertRaises(RuntimeError):
                self.native()
            self.assertEqual([a for a, _ in self.mem.writes if a < 0x10000000], [])
            self.mem.bytes = mem
            self.refs.pop(self.M.NATIVE_KEY, None)

    def test_refuses_a_call_someone_else_took(self):
        start, code, at = self.M.CALLS['draw']
        self.mem.load(start + at + 1, self.M.rel32(start + at, 0x30000000))
        with self.assertRaises(RuntimeError):
            self.native()
        self.assertEqual([a for a, _ in self.mem.writes if a < 0x10000000], [])

    def test_not_windows_or_not_32_bit(self):
        self.M.platform = types.SimpleNamespace(system=lambda: 'Darwin')
        with self.assertRaises(RuntimeError):
            self.native()
        self.M.platform = types.SimpleNamespace(system=lambda: 'Windows')
        self.ffi.sizeof = lambda t: 8
        with self.assertRaises(RuntimeError):
            self.native()


if __name__ == '__main__':
    unittest.main()
