"""Offline checks against the real Windows game file and SBPE's cdefs in the
game's own 32-bit layout:

- SBPE's cdefs compiled for i686 Windows (MinGW gcc) give the offsets the
  BarSteak Windows module uses (decompiled separately) and the word indexes the
  plugin computes;
- mvmmoclient.exe (DISASSEMBLED with MinGW objdump): every step sends a
  TimePasses (MT15) to the server, a frame between steps sleeps to the 10 ms
  floor, Stage::doDraw is XDL_Clear / draw / XDL_Present;
- SM_SLOW=1: whole-file scans (lastXmp/lastYmp written only by update code;
  no draw function reaches ServerConnection::sendMessage within 4 direct calls).

Set SM_WINDOWS_EXE to the game file (default: the BarSteak checkout's)."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import load  # noqa: E402

M = load.shared()
GCC = shutil.which('i686-w64-mingw32-gcc')
OBJDUMP = shutil.which('i686-w64-mingw32-objdump')
CDEFS = os.environ.get('SM_SBPE_CDEFS', os.path.join(load.SBPE_DIR, 'cdefs'))

FIELDS = [('WorldObject', 'objId'), ('WorldObject', 'props'), ('Properties', 'xmp'), ('Properties', 'ymp'),
          ('WorldClient', 'serverConnection'), ('WorldClient', 'lastUpdate'), ('WorldClient', 'clientWorld'),
          ('ClientWorld', 'serverSubWorld'), ('ClientWorld', 'clientSubWorlds'), ('ClientWorld', 'mySubWorld'),
          ('SubWorldImpl', 'objs'), ('SortedVecMap', 'vec'), ('ServerConnection', 'state'),
          ('ServerConnection', 'hostname'), ('SortedVecElement', 'obj'),
          ('ForeignSubWorld', 'asSubWorldImpl'), ('ClientSubWorld', 'asNativeSubWorld'),
          ('NativeSubWorld', 'asSubWorldImpl'), ('Stage', 'backgroundColor'), ('Stage', 'lastTimeMS')]
SIZES = ['SortedVecElement', 'STDVector']


def layout32():
    src = ['#include <stdint.h>', '#include <stddef.h>',
           '#include "%s"' % os.path.join(CDEFS, 'internals.h'), '#include "%s"' % os.path.join(CDEFS, 'generated.h')]
    for t, f in FIELDS:
        src.append('int off_%s__%s = offsetof(struct %s, %s);' % (t, f, t, f))
    for t in SIZES:
        src.append('int size_%s = sizeof(struct %s);' % (t, t))
    src.append('int size_ptr = sizeof(void *);')
    d = tempfile.mkdtemp()
    try:
        c, s = os.path.join(d, 'l.c'), os.path.join(d, 'l.s')
        with open(c, 'w') as f:
            f.write('\n'.join(src) + '\n')
        subprocess.check_call([GCC, '-std=gnu11', '-w', '-S', '-O0', '-o', s, c])
        out, name = {}, None
        with open(s) as f:
            lines = f.readlines()
        for line in lines:
            m = re.match(r'^_(\w+):', line)
            if m:
                name = m.group(1)
                continue
            m = re.match(r'\s+\.long\s+(\d+)', line)
            if m and name:
                out[name] = int(m.group(1))
                name = None
            elif name and re.match(r'\s+\.space\s+4', line):   # zero-initialised (.bss)
                out[name] = 0
                name = None
        return out
    finally:
        shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(GCC and os.path.isfile(os.path.join(CDEFS, 'generated.h')), 'i686 MinGW gcc or SBPE cdefs missing')
class Layout32(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.L = layout32()

    def off(self, t, f):
        return self.L['off_%s__%s' % (t, f)]

    def test_matches_the_barsteak_module(self):
        # native/client/windows/barsteak_client.cpp: O::obj_id 0x08, xmp 0x10, ymp 0x14,
        # wc_connection 0x3c, wc_last_step 0x44, wc_world 0x48; rapid_skein.py: CW_SUBWORLD
        # 0x2a4, CONN_STATE 0x14, CONN_HOST 0x18
        props = self.off('WorldObject', 'props')
        self.assertEqual(self.off('WorldObject', 'objId'), 0x08)
        self.assertEqual(props + self.off('Properties', 'xmp'), 0x10)
        self.assertEqual(props + self.off('Properties', 'ymp'), 0x14)
        self.assertEqual(self.off('WorldClient', 'serverConnection'), 0x3c)
        self.assertEqual(self.off('WorldClient', 'lastUpdate'), 0x44)
        self.assertEqual(self.off('WorldClient', 'clientWorld'), 0x48)
        self.assertEqual(self.off('ClientWorld', 'mySubWorld'), 0x2a4)
        self.assertEqual(self.off('ServerConnection', 'state'), 0x14)
        self.assertEqual(self.off('ServerConnection', 'hostname'), 0x18)

    def test_stage_fields(self):
        # Stage::doDraw reads backgroundColor at +0x2c; Stage::Run keeps its last frame time at +0x48
        self.assertEqual(self.off('Stage', 'backgroundColor'), 0x2c)
        self.assertEqual(self.off('Stage', 'lastTimeMS'), 0x48)

    def test_subworlds_share_one_header(self):
        self.assertEqual(self.off('ForeignSubWorld', 'asSubWorldImpl'), 0)
        self.assertEqual(self.off('ClientSubWorld', 'asNativeSubWorld'), 0)
        self.assertEqual(self.off('NativeSubWorld', 'asSubWorldImpl'), 0)
        self.assertEqual(self.off('SortedVecMap', 'vec'), 0)

    def test_plugin_layout_in_32_bits(self):
        L = self.L

        class FFI32:
            def offsetof(self, t, f):
                return L['off_%s__%s' % (t.replace('struct ', ''), f)]

            def sizeof(self, t):
                return L['size_ptr'] if t == 'void *' else L['size_' + t.replace('struct ', '')]
        layout = M.Layout(FFI32())
        self.assertEqual((layout.ID, layout.X, layout.Y, layout.pair), (2, 4, 5, 8))


def disasm(start, stop):
    out = subprocess.check_output([OBJDUMP, '-d', '-C', '--no-show-raw-insn', '--start-address=%#x' % start,
                                   '--stop-address=%#x' % stop, load.EXE], stderr=subprocess.DEVNULL)
    return out.decode('utf-8', 'replace')


@unittest.skipUnless(OBJDUMP and os.path.isfile(load.EXE), 'MinGW objdump or mvmmoclient.exe missing')
class Executable(unittest.TestCase):
    def test_every_step_sends_time_passes(self):
        d = disasm(0x4e09c0, 0x4e0b43)
        self.assertIn('<WorldClient::doTimePasses()>:', d)
        self.assertRegex(d, r'call\s+40a290 <TimeUtil::NowMS\(\)>')
        self.assertRegex(d, r'mov\s+0x44\(%eax\),%edx')                 # elapsed = NowMS - lastUpdate
        self.assertRegex(d, r'cmp\s+\$0x9,%ecx\s*\n\s*4e0a4b:\s+jle')    # elapsed <= 9: no step
        self.assertRegex(d, r'mov\s+%ebx,0x44\(%eax\)')                 # lastUpdate = NowMS
        self.assertRegex(d, r'movl\s+\$0xf,\(%esp\)\s*\n\s*\w+:\s+call\s+\w+ <ServerConnection::sendMessage')
        self.assertRegex(d, r'add\s+\$0x2710,%eax\s*\n.*\n\s*\w+:\s+call\s+\w+ <_?usleep>')  # usleep(10000 - 1000 * elapsed)

    def test_stage_frame(self):
        run = disasm(0x465080, 0x4650c5)
        calls = re.findall(r'call\s+\w+ <([^>(]+)', run)
        self.assertEqual(calls, ['TimeUtil::NowMS', 'XDL_DoEvents', 'Stage::doUpdate', 'Stage::doDraw'])
        draw = disasm(0x465050, 0x46507a)
        self.assertEqual(re.findall(r'call\s+(\S+(?: <[^>(]+)?)', draw), ['4e33c0 <XDL_Clear', '*0xc(%eax)', '4e5df0 <XDL_Present'])


def read_va(address, size):
    """Bytes of mvmmoclient.exe as loaded at its image base (PE32 sections)."""
    import struct
    with open(load.EXE, 'rb') as f:
        head = f.read(4096)
        pe = struct.unpack_from('<I', head, 0x3c)[0]
        count, optional = struct.unpack_from('<H', head, pe + 6)[0], struct.unpack_from('<H', head, pe + 20)[0]
        base = struct.unpack_from('<I', head, pe + 24 + 28)[0]
        table = pe + 24 + optional
        for i in range(count):
            vsize, va, rawsize, raw = struct.unpack_from('<IIII', head, table + 40 * i + 8)
            if base + va <= address < base + va + max(vsize, rawsize):
                f.seek(raw + address - base - va)
                return f.read(size)
    raise KeyError(hex(address))


def objdump_binary(code):
    d = tempfile.mkdtemp()
    try:
        path = os.path.join(d, 'code.bin')
        with open(path, 'wb') as f:
            f.write(code)
        out = subprocess.check_output([OBJDUMP, '-D', '-b', 'binary', '-m', 'i386', '--no-show-raw-insn', path])
        return [re.sub(r'\s+', ' ', line.split(':', 1)[1].strip()) for line in out.decode().splitlines()
                if re.match(r'^\s+[0-9a-f]+:', line)]
    finally:
        shutil.rmtree(d, ignore_errors=True)


@unittest.skipUnless(OBJDUMP and os.path.isfile(load.EXE), 'MinGW objdump or mvmmoclient.exe missing')
class ExtraFrameCode(unittest.TestCase):
    """Every byte the plugin checks before taking the game's sleep and draw
    calls is the game file's, and the two x86 adapters are what they say."""

    def test_entry_bytes(self):
        for name, (address, code) in M.ENTRY.items():
            self.assertEqual(read_va(address, len(code) // 2), bytes.fromhex(code), name)

    def test_call_bytes(self):
        for name, (start, code, at) in M.CALLS.items():
            self.assertEqual(read_va(start, len(code) // 2), bytes.fromhex(code), name)

    def test_calls_and_targets(self):
        sleep = disasm(0x4e0b2b, 0x4e0b36)
        self.assertRegex(sleep, r'4e0b2e:\s+call\s+579280 <_?usleep>')
        draw = disasm(0x4650a8, 0x4650b6)
        self.assertRegex(draw, r'4650ae:\s+call\s+465050 <Stage::doDraw\(int\)>')
        # rel32 gives back the game's own operands
        self.assertEqual(M.rel32(0x4e0b2e, M.ENTRY['usleep'][0]), bytes.fromhex('4d870900'))
        self.assertEqual(M.rel32(0x4650ae, M.ENTRY['Stage::doDraw'][0]), bytes.fromhex('9dffffff'))
        self.assertEqual(M.rel32(0x1000, 0x2000), (0x2000 - 0x1005).to_bytes(4, 'little'))
        self.assertEqual(M.rel32(0x2000, 0x1000), (0x1000 - 0x2005 + (1 << 32)).to_bytes(4, 'little'))

    def test_build_addresses(self):
        d = disasm(0x465050, 0x46507a)
        self.assertIn('%x <XDL_Clear' % M.BUILD['XDL_Clear'], d)
        self.assertIn('%x <XDL_Present' % M.BUILD['XDL_Present'], d)
        self.assertIn('<TimeUtil::NowMS()>:', disasm(0x40a290, 0x40a2a0))

    def test_calling_conventions(self):
        # Stage::doDraw pops its int (ret 4) and Stage::Run re-reserves it after the call:
        # the replacement must pop it too (adapter_from_thiscall ends with ret 4).
        self.assertRegex(disasm(0x465050, 0x46507c), r'ret\s+\$0x4')
        self.assertRegex(disasm(0x4650ae, 0x4650b7), r'call.*\n.*mov\s+%edi,0x48\(%ebx\)\s*\n.*push\s+%eax')
        # usleep is cdecl (plain ret) and its caller does not re-reserve: a cdecl callback fits.
        usleep = disasm(0x579280, 0x5792cc)
        self.assertRegex(usleep, r'5792ca:\s+ret\s*\n')
        # MinGW's usleep(us): 0 returns at once, over 999999 is refused, else Sleep((us + 999) / 1000)
        self.assertRegex(usleep, r'cmpl\s+\$0xf423f,0x20\(%esp\)')
        self.assertRegex(usleep, r'add\s+\$0x3e7,%eax[\s\S]{0,300}call\s+583cb8 <Sleep@4>')
        self.assertRegex(disasm(0x40a290, 0x40a340), r'\bret\s*\n')

    def test_adapter_from_thiscall(self):
        self.assertEqual(objdump_binary(M.adapter_from_thiscall(0x12345678)), [
            'push %ebp', 'mov %esp,%ebp', 'and $0xfffffff0,%esp', 'sub $0x10,%esp',
            'mov 0x8(%ebp),%eax', 'mov %eax,0x4(%esp)', 'mov %ecx,(%esp)',
            'mov $0x12345678,%eax', 'call *%eax', 'mov %ebp,%esp', 'pop %ebp', 'ret $0x4'])

    def test_adapter_to_thiscall(self):
        self.assertEqual(objdump_binary(M.adapter_to_thiscall(0x465050)), [
            'push %ebp', 'mov %esp,%ebp', 'and $0xfffffff0,%esp', 'sub $0x10,%esp',
            'mov 0x8(%ebp),%ecx', 'mov 0xc(%ebp),%eax', 'mov %eax,(%esp)',
            'mov $0x465050,%eax', 'call *%eax', 'mov %ebp,%esp', 'pop %ebp', 'ret'])


@unittest.skipUnless(OBJDUMP and os.path.isfile(load.EXE) and os.environ.get('SM_SLOW') == '1',
                     'SM_SLOW=1 to scan the whole game file (about a minute)')
class WholeFile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.check_output([OBJDUMP, '-d', '-C', '--no-show-raw-insn', load.EXE], stderr=subprocess.DEVNULL)
        cls.lines = out.decode('utf-8', 'replace').splitlines()

    def functions(self):
        fn = None
        for line in self.lines:
            m = re.match(r'^[0-9a-f]+ <(.*)>:', line)
            if m:
                fn = m.group(1)
                continue
            yield fn, line.strip()

    def test_last_position_written_only_by_updates(self):
        # WorldObject lastXmp/lastYmp are +0xc4/+0xc8 (32-bit cdefs). No draw
        # code writes them, so drawn positions never reach them.
        w = re.compile(r'mov[lw]?\s+[^,]+,0x(c4|c8)\(%e[a-z]{2}\)$')
        writers = {fn for fn, s in self.functions() if w.search(s)}
        self.assertIn('NativeObject::update(int, int)', writers)
        self.assertFalse([f for f in writers if re.search(r'::draw|Draw|WorldView::(?!WorldView)', f)])

    def test_only_calls(self):
        # the plugin takes the game's only call of usleep and of Stage::doDraw
        sites = {'usleep': [], 'doDraw': []}
        for line in self.lines:
            m = re.match(r'^\s*([0-9a-f]+):\s+call\s+([0-9a-f]+) <', line)
            if m and int(m.group(2), 16) == M.ENTRY['usleep'][0]:
                sites['usleep'].append(int(m.group(1), 16))
            elif m and int(m.group(2), 16) == M.ENTRY['Stage::doDraw'][0]:
                sites['doDraw'].append(int(m.group(1), 16))
        self.assertEqual(sites['usleep'], [M.CALLS['sleep'][0] + M.CALLS['sleep'][2]])
        self.assertEqual(sites['doDraw'], [M.CALLS['draw'][0] + M.CALLS['draw'][2]])

    def test_no_draw_sends(self):
        from collections import defaultdict
        calls = defaultdict(set)
        for fn, s in self.functions():
            m = re.search(r'call\s+[0-9a-f]+ <(.*)>$', s)
            if m and fn:
                calls[fn].add(m.group(1))
        reach = {f for f in calls if 'ServerConnection::sendMessage' in f}
        reach.add('ServerConnection::sendMessage(MessageType, google::protobuf::MessageLite const&)')
        for _ in range(4):
            reach |= {f for f, cs in calls.items() if cs & reach}
        draws = [f for f in calls if re.search(r'::draw\w*\(', f) or f.startswith('WorldView::')]
        self.assertGreater(len(draws), 50)
        self.assertEqual([f for f in draws if f in reach], [])


if __name__ == '__main__':
    unittest.main()
