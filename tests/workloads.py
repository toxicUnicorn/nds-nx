"""Programs to measure speed with: a known amount of work each, of one kind, made here and not taken from a game.

    python tests/workloads.py [NAME ...] [--out DIR]       are they right? (needs g++ and core/bin/nds-core)
    python tests/workloads.py --write DIR                  the cartridges alone, at their full size, with their SHA-256

tools/benchmark.py measures with them. A program does a number of units of work, counts each at DONE + 4 as it ends,
leaves its result at DONE + 8 and DONE_WORD at DONE, and halts both CPUs: a build that did less is not a faster one.
The number of units is a word of the cartridge's header, so that one build runs any number of them. What each is about (`measures`)
and what it says nothing of (`not`) stands with it in WORKLOADS. All of it is time on this computer: neither the DS's
cycles nor the Switch.

The check: made twice, a cartridge is the same bytes; recompiled, interpreted and compared call by call it gives
the result worked out here in Python, and all its units; recompiled twice, the same picture and memory; twice the
units, twice the count; no units, an end all the same; one unit left out is seen; and the runtime's own counters (not
times) say that it did what it is named for. The division of time is printed, not judged, but for one thing: a
program that only waits for frames must be told apart from those that keep the CPUs busy (FIT)."""
import argparse
import collections
import concurrent.futures
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools")]
import roms                                             # noqa: E402
import build                                            # noqa: E402
import runenv                                           # noqa: E402

VERSION = 1                                             # raised with any change of what a program does: old times no longer compare
DONE, DONE_WORD = 0x02300000, 0x454E4F44                # DONE, then the units done, then the result
BUF = 0x02100000
UNITS = 0x16C                                           # in the header: "reserved, transferred, but not used" (GBATEK), at 0x027FFE00 then
M = 0xFFFFFFFF
UNROLLED = 8                                            # (the runtime's clock counts jumps: long loops leave a frame more to do)
NE = roms.NE


def halt(a):
    a.word(0xEF060000)                                  # swi Halt: until IE & IF, whatever IME says


def stop(a):
    """Never on again: no interrupt is let in."""
    a.put(roms.IE, 0)
    a.label("end")
    halt(a)
    a.b("end")


def program(setup, unit, more=None):
    """The ARM9's: setup, unit over and over (r9: which, from 0; r8: of how many; r4: the result)."""
    a = roms.Prog(roms.BASE9)
    a.put(roms.IME, 0)
    a.put(DONE, 0)
    a.put(DONE + 4, 0)
    setup(a)
    a.li(8, 0x027FFE00 + UNITS)
    a.ldr(8, 8)
    a.dp("mov", 9, 0, imm=0)
    a.dp("cmp", 0, 8, imm=0)
    a.b("done", cond=roms.EQ)
    a.label("unit")
    unit(a)
    a.dp("add", 9, 9, imm=1)
    a.li(0, DONE)
    a.str_(9, 0, 4)
    a.dp("cmp", 0, 9, rm=8)
    a.b("unit", cond=NE)
    a.label("done")
    a.li(0, DONE)
    a.str_(4, 0, 8)
    a.li(1, DONE_WORD)
    a.str_(1, 0)
    stop(a)
    a.pool()
    if more:
        more(a)
    return a


def idle7():
    a = roms.Prog(roms.BASE7)
    a.put(roms.IME, 0)
    stop(a)
    a.pool()
    return a


# ---- the programs, and what each must give, worked out here ----------------------------------------
def seeded(a, r):
    """r = 0x12345678 + (r9 & 63): a unit's own start. It leaves nothing to the next but what it adds to r4, so what
    any number of units gives can be worked out from 64 of them (total)."""
    a.li(r, 0x12345678)
    a.dp("and", 0, 9, imm=63)
    a.dp("add", r, r, rm=0)


def total(one, units):
    each = [one(0x12345678 + k) for k in range(64)]
    return sum(each) * (units // 64) + sum(each[:units % 64]) & M


def nothing_yet(a):
    a.dp("mov", 4, 0, imm=0)


def compute():
    def unit(a):
        seeded(a, 10)
        a.li(5, 0x9E3779B9)
        a.dp("mov", 7, 0, imm=64 // UNROLLED)
        a.label("arm")
        for _ in range(UNROLLED):
            a.dp("add", 10, 10, rm=5, s=True)
            a.dp("adc", 4, 4, imm=0)
            a.dp("eor", 5, 5, rm=10, shift="lsr", amount=7)
            a.dp("cmp", 0, 10, rm=5)
            a.dp("add", 4, 4, imm=1, cond=8)            # hi
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("arm", cond=NE)
        a.dp("mov", 0, 0, rm=5)
        a.blx_imm("thumb")
        a.dp("eor", 10, 10, rm=0)
        a.dp("add", 4, 4, rm=10)

    def more(a):
        a.label("thumb")
        a.t_movi(2, 64 // UNROLLED)
        a.label("tloop")
        for _ in range(UNROLLED):
            a.half(0x00C1)                              # lsls r1, r0, #3
            a.half(0x1840)                              # adds r0, r0, r1
            a.t_addi(0, 7)
            a.half(0x0B41)                              # lsrs r1, r0, #13
            a.half(0x4048)                              # eors r0, r1
        a.t_subi(2, 1)
        a.t_b("tloop", NE)
        a.t_bx(14)
    return program(nothing_yet, unit, more), idle7()


def compute_gives(units):
    def one(x):
        y, n = 0x9E3779B9, 0
        for _ in range(64):
            x += y
            n += x >> 32
            x &= M
            y ^= x >> 7
            n += x > y
        for _ in range(64):
            y = y * 9 + 7 & M
            y ^= y >> 13
        return n + (x ^ y)
    return total(one, units)


def memory():
    def setup(a):                                       # what is read: 256 words, each the one before + 0x9E3779B9
        a.dp("mov", 4, 0, imm=0)
        a.li(1, BUF), a.li(5, 0x9E3779B9)
        a.dp("mov", 0, 0, imm=0)
        a.dp("mov", 7, 0, imm=256)
        a.label("fill")
        a.word(0xE4810004)                              # str r0, [r1], #4
        a.dp("add", 0, 0, rm=5)
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("fill", cond=NE)

    def unit(a):
        roms.call(a, "work")                            # (a function: what a run compared call by call can compare)
        a.dp("add", 4, 4, rm=0)

    def more(a):
        a.label("work")
        a.push([4, 14])
        seeded(a, 6)
        a.dp("mov", 4, 0, imm=0)
        a.li(1, BUF), a.li(2, BUF), a.li(3, BUF)
        a.li(12, BUF + 0x1000)                          # words here, halfwords 0x1000 on, bytes 0x1000 further
        a.li(14, BUF + 0x2000)
        a.li(5, BUF + 0x3000)
        a.dp("mov", 7, 0, imm=256)
        a.label("each")
        for k in range(UNROLLED):
            a.word(0xE4910004)                          # ldr r0, [r1], #4
            a.dp("add", 0, 0, rm=6, shift="ror", amount=5)
            a.word(0xE48C0004)                          # str r0, [r12], #4
            a.word(0xE0D2A0B2)                          # ldrh r10, [r2], #2
            a.dp("add", 10, 10, rm=0)
            a.word(0xE0CEA0B2)                          # strh r10, [r14], #2
            a.word(0xE4D3B001)                          # ldrb r11, [r3], #1
            a.dp("eor", 11, 11, rm=10)
            a.word(0xE4C5B001)                          # strb r11, [r5], #1
            a.dp("add", 6, 6, rm=11)
            a.dp("sub", 7, 7, imm=1, s=k == UNROLLED - 1)
        a.b("each", cond=NE)
        a.dp("add", 4, 4, rm=6)
        a.li(1, BUF + 0x1000), a.li(2, BUF + 0x4000)    # the words copied on, 8 at a time
        a.dp("mov", 7, 0, imm=32)
        a.label("block")
        a.ldm(True, 1, (0, 3, 5, 6, 10, 11, 12, 14), wb=True)
        a.ldm(False, 2, (0, 3, 5, 6, 10, 11, 12, 14), wb=True)
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("block", cond=NE)
        a.li(2, BUF + 0x4000)                           # and one of each kind read back
        a.ldr(0, 2, 4 * 255)
        a.dp("add", 4, 4, rm=0)
        a.li(2, BUF + 0x2000)
        a.word(0xE1D20FBE)                              # ldrh r0, [r2, #254]
        a.dp("add", 4, 4, rm=0)
        a.li(2, BUF + 0x3000)
        a.word(0xE5D200FF)                              # ldrb r0, [r2, #255]
        a.dp("add", 0, 4, rm=0)
        a.pop([4, 15])
        a.pool()
    return program(setup, unit, more), idle7()


def memory_gives(units):
    src = struct.pack("<256I", *(k * 0x9E3779B9 & M for k in range(256)))
    words, halves = struct.unpack("<256I", src), struct.unpack("<512H", src)

    def one(x):
        h = []
        for k in range(256):
            r0 = words[k] + (x >> 5 | x << 27 & M) & M
            r10 = halves[k] + r0 & M
            h.append(r10 & 0xFFFF)
            r11 = src[k] ^ r10
            x = x + r11 & M
        return x + r0 + h[127] + (r11 & 0xFF)
    return total(one, units)


def calls():
    def setup(a):
        a.dp("mov", 4, 0, imm=0)
        a.li(5, "table")

    def unit(a):
        seeded(a, 6)
        a.dp("mov", 7, 0, imm=64)
        a.label("each")
        a.dp("mov", 0, 0, rm=6)
        roms.call(a, "f")
        a.blx_imm("t")
        a.dp("and", 1, 7, imm=1)
        a.word(0xE7953101)                              # ldr r3, [r5, r1, lsl #2]
        a.bx(3, link=True)
        a.dp("mov", 6, 0, rm=0)
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("each", cond=NE)
        a.dp("add", 4, 4, rm=6)

    def more(a):
        a.label("f")
        a.dp("add", 0, 0, imm=3)
        a.dp("eor", 0, 0, rm=0, shift="lsr", amount=9)
        a.bx(14)
        a.label("g0")
        a.dp("sub", 0, 0, rm=7)
        a.bx(14)
        a.label("table")
        a.word(lambda L, pc: L["g0"])
        a.word(lambda L, pc: L["g1"] | 1)
        a.label("t")
        a.half(0x0081)                                  # lsls r1, r0, #2
        a.half(0x1840)                                  # adds r0, r0, r1
        a.t_addi(0, 1)
        a.t_bx(14)
        a.label("g1")
        a.half(0x43C0)                                  # mvns r0, r0
        a.t_bx(14)
    return program(setup, unit, more), idle7()


def calls_gives(units):
    def one(x):
        for k in range(64, 0, -1):
            x = x + 3 & M
            x ^= x >> 9
            x = x * 5 + 1 & M
            x = ~x & M if k & 1 else x - k & M
        return x
    return total(one, units)


CHANGES = 8                                             # times each of the two is copied, a unit


def changing():
    def setup(a):
        a.dp("mov", 4, 0, imm=0)
        a.li(5, "A"), a.li(6, "B"), a.li(10, "F")

    def unit(a):
        seeded(a, 11)
        a.dp("mov", 7, 0, imm=CHANGES)
        a.label("each")
        for src in (5, 6):                              # A's two words over F, F called; B's, F called
            a.ldm(True, src, (0, 1))
            a.ldm(False, 10, (0, 1))
            a.dp("mov", 0, 0, rm=11)
            roms.call(a, "F")
            a.dp("mov", 11, 0, rm=0)
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("each", cond=NE)
        a.dp("add", 4, 4, rm=11)

    def more(a):
        for name in "FAB":                              # (built as A: A runs recompiled, B is interpreted)
            a.label(name)
            if name == "B":
                a.dp("eor", 0, 0, rm=0, shift="lsl", amount=3)
            else:
                a.dp("add", 0, 0, imm=10)
            a.bx(14)
    return program(setup, unit, more), idle7()


def changing_gives(units):
    def one(x):
        for _ in range(CHANGES):
            x = x + 10 & M
            x ^= x << 3 & M
        return x
    return total(one, units)


def devices():
    fifo, send, recv = 0x04000184, 0x04000188, 0x04100000

    def setup(a):
        a.dp("mov", 4, 0, imm=0)
        a.put(fifo, 0x8008)
        a.put(0x04000100, 0x00C0FF00)                   # timer 0: over every 256 counts, its flag in IF
        a.wait(DONE + 12, M, 1)                         # the ARM7 is ready

    def unit(a):
        a.li(1, BUF)
        a.str_(9, 1)
        a.dp("add", 0, 9, rm=9)
        a.str_(0, 1, 252)
        a.put(0x040000D4, BUF)                          # DMA 3: 64 words, now
        a.put(0x040000D8, BUF + 0x1000)
        a.put(0x040000DC, 0x84000040)
        a.wait(0x040000DC, 0x80000000, 0)
        a.li(1, BUF + 0x1000)
        for o in (0, 252):
            a.ldr(0, 1, o)
            a.dp("add", 4, 4, rm=0)
        a.li(0, send)                                   # to the ARM7 and back, one more
        a.str_(9, 0)
        a.wait(fifo, 0x100, 0)
        a.li(0, recv)
        a.ldr(0, 0)
        a.dp("add", 4, 4, rm=0)
        a.wait(roms.IF, 8, 8)                           # the timer went over
        a.put(roms.IF, 8)
        a.dp("add", 4, 4, imm=1)
    b = roms.Prog(roms.BASE7)
    b.put(roms.IME, 0)
    b.put(fifo, 0x8408)                                 # an interrupt's flag when something comes
    b.put(roms.IE, 1 << 18)
    b.put(DONE + 12, 1)
    b.label("wait")
    b.put(roms.IF, 1 << 18)
    b.li(0, fifo)
    b.ldr(0, 0)
    b.dp("tst", 0, 0, imm=0x100)
    b.b("some", cond=roms.EQ)
    halt(b)
    b.b("wait")
    b.label("some")
    b.li(0, recv)
    b.ldr(1, 0)
    b.dp("add", 1, 1, imm=1)
    b.li(0, send)
    b.str_(1, 0)
    b.b("wait")
    b.pool()
    return program(setup, unit), b


def devices_gives(units):
    return 2 * units * units & M                        # (i + 2i + (i + 1) + 1 of each)


GROUPS, TRIANGLES = 96, 16                              # (of the 2048 polygons and 6144 vertices a scene may have)


def geometry():
    def v10(x, y, z):
        return (int(x * 64) & 0x3FF) | (int(y * 64) & 0x3FF) << 10 | (int(z * 64) & 0x3FF) << 20
    one = roms.fx(1)
    turn = [one, 0, 0, 0, 0, one, 0, 0, 0, 0, one, 0, roms.fx(0.125), 0, 0, one]
    commands = [(0x04000440, 2), (0x04000454, 0), *((0x04000460, w) for w in turn),       # MTX_MODE, MTX_IDENTITY, MTX_MULT_4x4
                (0x040004A4, 0x001F00C0), (0x04000500, 0)]                                # POLYGON_ATTR, BEGIN_VTXS: triangles
    for k in range(TRIANGLES):                          # all of them inside the view: none is cut
        x, y = -0.75 + 0.25 * (k % 4), -0.75 + 0.25 * (k // 4)
        commands += [(0x04000490, v10(*p)) for p in ((x, y, 0), (x + 0.25, y, 0.25), (x, y + 0.25, 0))]
    commands.append((0x04000504, 0))                    # END_VTXS

    def setup(a):
        a.dp("mov", 4, 0, imm=0)
        a.put(0x04000304, 0x820F)                       # POWCNT1: the 3D on
        a.put(0x04000580, 0xBFFF0000)                   # VIEWPORT
        for mode in (0, 2):
            a.put(0x04000440, mode)
            a.put(0x04000454, 0)
        a.put(0x04000004, 8, half=True)                 # DISPSTAT: VBlank sets its flag in IF
        a.put(roms.IE, 1)

    def unit(a):
        a.dp("mov", 7, 0, imm=GROUPS)
        a.label("group")
        a.li(1, "list")
        a.li(6, len(commands))
        a.label("command")
        a.ldm(True, 1, (0, 2), wb=True)
        a.str_(2, 0)
        a.dp("sub", 6, 6, imm=1, s=True)
        a.b("command", cond=NE)
        a.dp("sub", 7, 7, imm=1, s=True)
        a.b("group", cond=NE)
        a.wait(0x04000600, 1 << 27, 0)                  # GXSTAT: all of it taken
        a.li(0, 0x04000604)                             # RAM_COUNT: polygons, vertices << 16
        a.ldr(0, 0)
        a.dp("add", 4, 4, rm=0)
        a.put(0x04000540, 0)                            # SWAP_BUFFERS, and on to the VBlank that does it
        a.put(roms.IF, 1)
        halt(a)

    def more(a):
        a.label("list")
        for port, value in commands:
            a.word(port), a.word(value)
    return program(setup, unit, more), idle7()


def geometry_gives(units):
    return units * (GROUPS * TRIANGLES | 3 * GROUPS * TRIANGLES << 16) & M      # (GBATEK, RAM_COUNT)


def waiting():
    """No workload: nearly nothing but frames waited for. What must be told apart from the others."""
    def setup(a):
        a.dp("mov", 4, 0, imm=0)
        a.put(0x04000004, 8, half=True)
        a.put(roms.IE, 1)

    def unit(a):
        a.put(roms.IF, 1)
        halt(a)
        a.dp("add", 4, 4, imm=1)
    return program(setup, unit), idle7()


# units: its full size; per_frame: units a frame of the DS has time for at least, as this runtime counts time
Workload = collections.namedtuple("Workload", "make gives units per_frame measures not_ shows")
WORKLOADS = {
    "compute": Workload(compute, compute_gives, 8000000, 4300, "loops of arithmetic and flags, ARM and Thumb: the code the recompiler writes",
                        "memory, calls, and how a game's own mix of instructions fares", "native"),
    "memory": Workload(memory, memory_gives, 800000, 1080, "loads and stores of a byte, a halfword, a word and blocks in main RAM",
                       "the ITCM, the DTCM, VRAM, I/O, the DS's own waits for memory", "native"),
    "calls": Workload(calls, calls_gives, 1200000, 270, "direct calls, calls through a register, ARM to Thumb and back",
                      "deep recursion, thread switches, calls to code that is not known beforehand", "native"),
    "changing": Workload(changing, changing_gives, 1600000, 2850, "two functions copied over one place by turns: the guard, the CRC, the interpreter",
                         "overlays of a real size, code in cipher, a profile's copies", "changes"),
    "devices": Workload(devices, devices_gives, 1600000, 2080, "a DMA, a word to the ARM7 and back, a timer: I/O and the turns the CPUs take",
                        "the DS's timing of any of them, the card, sound, interrupts' handlers", "devices"),
    "geometry": Workload(geometry, geometry_gives, 2400, 1, "matrices, vertices and polygons through the geometry engine, a scene a frame",
                         "drawing: headless draws no 3D, and the Switch's GPU is not here", "geometry"),
}


def with_units(rom, units):
    """The same cartridge with another number of units: one word of its header."""
    out = bytearray(rom)
    struct.pack_into("<I", out, UNITS, units)
    return bytes(out)


def cartridge(name, units=None):
    make = waiting if name == "waiting" else WORKLOADS[name].make
    out = bytearray(roms.cartridge("literal_write", *make()))      # (the generator of the ROM tests, then a name of its own)
    out[:16] = name.upper().encode()[:12].ljust(12, b"\0") + b"NXW" + bytes([0x41 + [*WORKLOADS, "waiting"].index(name)])
    struct.pack_into("<H", out, 0x15C, 0xCF56)          # (what tools/rominfo.py knows a cartridge by)
    return with_units(bytes(out), WORKLOADS[name].units if units is None else units)


def frames(name, units=None):
    """How many frames its units take, with some to spare: what is left over only passes, both CPUs halted."""
    w = WORKLOADS[name]
    return int((w.units if units is None else units) / w.per_frame) + 4


PEEK = "%X,%X,%X" % (DONE, DONE + 4, DONE + 8)


def peeked(text):
    """(finished, units done, the result) of a run told to look there (NDS_PEEK=PEEK), or None where it does not say."""
    v = [int(x, 16) for x in re.findall(r"^peek [0-9A-F]{8} ([0-9A-F]{8})$", text, re.M)]
    return (v[0] == DONE_WORD, v[1], v[2]) if len(v) == 3 else None


def wrong(name, units, text, code=0):
    """What is wrong with a run that was to do so many units, or None."""
    got = peeked(text)
    if code != 0:
        return "exit code %s" % code
    if got is None:
        return "it does not say what it did"
    if not got[0]:
        return "not finished: %d units of %d" % (got[1], units)
    if got[1] != units:
        return "%d units, not %d" % (got[1], units)
    if got[2] != WORKLOADS[name].gives(units):
        return "the result %08X, not %08X" % (got[2], WORKLOADS[name].gives(units))
    return None


FIT = 0.3                                               # (not a limit on speed: under it a program mostly waits)


def share(text):
    """Of the time a run took (NDS_PERF's line), the part the CPUs, the interpreter and the geometry had; None unsaid."""
    m = re.search(r"^perf, \d+ frames: emulation ([\d.]+) ms.*?: ARM9 ([\d.]+), ARM7 ([\d.]+), interpreter ([\d.]+) .*? 3D ([\d.]+), .*?outside it ([\d.]+)",
                  text, re.M)
    if not m or float(m[1]) + float(m[6]) <= 0:
        return None
    return sum(float(m[k]) for k in (2, 3, 4, 5)) / (float(m[1]) + float(m[6]))


# ---- are they right? -------------------------------------------------------------------------------
SMALL = 130                                             # units: over the 64 that differ, and no multiple of them


def check(name, exe, folder):
    """[(what, whether it holds)], [KNOWN differences], [what could not be compared], [lines to show]"""
    out, known, half, lines = [], [], [], []
    small = 6 if name == "geometry" else SMALL

    def run(units, frames_=None, **env):
        rom = os.path.join(folder, "run-%s-%d.nds" % ("-".join(env) or "plain", units))
        with open(rom, "wb") as f:
            f.write(cartridge(name, units))
        p = subprocess.run([exe, rom, str(frames_ or frames(name, units))], capture_output=True, text=True, timeout=300,
                           env=runenv.clean(NDS_OUT=folder, NDS_2D_THREADS="0", NDS_PEEK=PEEK, **env))
        sums = re.search(r"2D ([0-9A-F]{8}), RAM ([0-9A-F]{8})", p.stdout)
        return p.stdout, wrong(name, units, p.stdout, p.returncode), sums and sums.groups(), runenv.facts(p.stdout)

    def fact(what, ok, said=""):
        out.append(("%s: %s%s" % (name, what, "" if ok or not said else " (%s)" % said), bool(ok)))
    whole = cartridge(name)
    fact("made twice, the same bytes", whole == cartridge(name) and whole != cartridge(name, small))
    lines.append("%-9s SHA-256 %s  %d units, %d frames, gives %08X" % (
        name, hashlib.sha256(whole).hexdigest(), WORKLOADS[name].units, frames(name), WORKLOADS[name].gives(WORKLOADS[name].units)))
    text, bad, sums, ran = run(small)
    fact("recompiled, all its units and the right result", bad is None, bad)
    fact("... by recompiled code", ran["mode"] == "recompiled" and ran["native"])
    again = run(small)
    fact("... the same picture and memory again", sums and again[1] is None and again[2] == sums)
    _, bad, _, slow = run(small, NDS_INTERP=1)
    fact("interpreted, the same", bad is None, bad)
    fact("... by the interpreter alone", slow["mode"] == "interpreted" and slow["interpreted"] and not slow["native"])
    _, bad, _, both = run(small, NDS_CHECK=1)
    fact("compared call by call, the same", bad is None, bad)
    fact("... none differs", both["mode"] == "checked" and both["differ"] == 0)
    if WORKLOADS[name].shows in ("devices", "geometry"):
        # (all it does is between it and the hardware, which cannot be done twice: the result above has to do)
        half.append("%s: no call to compare in it" % name) if not both["checked"] else None
    else:
        fact("... and calls were compared", both["checked"])
    twice = run(2 * small)
    fact("twice the units, twice the count", twice[1] is None and peeked(twice[0])[1] == 2 * peeked(text)[1], twice[1])
    none = run(0)
    fact("no units: it ends, with nothing done", none[1] is None and peeked(none[0]) == (True, 0, 0), none[1])
    # what must not pass for the whole work
    less = run(small - 1)[0]
    fact("one unit left out is seen", (wrong(name, small, less) or "").startswith("%d units, not" % (small - 1)))
    short = run(WORKLOADS[name].units, 1)[1]
    fact("cut short, it is not taken for finished", (short or "").startswith("not finished"), short)

    # that it does what it is named for, by the runtime's own counters
    told = os.path.join(folder, "io.txt")
    # (geometry: to the frame that shows the last scene and no further, it would be counted again)
    text, _, _, ran = run(small, small + 1 if name == "geometry" else None, NDS_PERF=1, NDS_COVERAGE=told)
    with open(told) as f:
        used = {what: int(n) for n, what in (x.split(None, 1) for x in f.read().splitlines())}
    shows = WORKLOADS[name].shows
    if shows == "native":
        fact("no instruction interpreted", ran["interpreted"] == 0)
    elif shows == "changes":
        m = re.search(r"interpreter entries (\d+) .*?, code writes (\d+), stale (\d+)", text)
        n = CHANGES * small
        fact("each copy written over a function, every other one interpreted (two instructions)",
             m and int(m[2]) == 2 * n and int(m[3]) == n and ran["interpreted"] == 2 * n)
        if m and int(m[1]) == 0:
            # KNOWN: arm_interpret_in (interp.cpp), which runs what lies in a built function's place, is not timed or
            # counted as the interpreter's, unlike arm_interpret_to: NDS_PERF gives its time to the ARM9
            known.append("%s: NDS_PERF says the interpreter was entered 0 times, and it was %d times" % (name, n))
        else:
            fact("KNOWN no more: NDS_PERF counts the interpreter's entries here: take the exception out", False)
    elif shows == "devices":
        fact("a DMA, a word each way and a timer's flag for each unit",
             used.get("dma ARM9 mode 0") == small and used.get("io ARM9 write 04000188") == small and used.get("io ARM7 write 04000188") == small
             and used.get("irq ARM9 3", 0) >= small, str(used))
    else:
        polygons = re.search(r", (\d+) polygons, 3D", text)
        fact("the geometry engine was given all its polygons", polygons and int(polygons[1]) == small * GROUPS * TRIANGLES)
    return out, known, half, lines


def shown(name, exe, folder):
    """The share of a run long enough to say, and the runtime's line of where its time went."""
    units = 100 if name in ("waiting", "geometry") else 60 * WORKLOADS[name].per_frame
    rom = os.path.join(folder, "share.nds")
    with open(rom, "wb") as f:
        f.write(cartridge(name, units))
    p = subprocess.run([exe, rom, str(100 if name == "waiting" else frames(name, units))], capture_output=True, text=True,
                       timeout=300, env=runenv.clean(NDS_OUT=folder, NDS_2D_THREADS="0", NDS_PERF=1))
    part = re.search(r": (ARM9 [\d.]+, ARM7 [\d.]+), .*?(2D [\d.]+) .*?(3D [\d.]+, sound [\d.]+, other [\d.]+; outside it [\d.]+)", p.stdout)
    return share(p.stdout), ", ".join(part.groups()) if part else "it does not say"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", default=list(WORKLOADS))
    ap.add_argument("--out")
    ap.add_argument("--write", metavar="DIR")
    a = ap.parse_args()
    if a.write:
        os.makedirs(a.write, exist_ok=True)
        for name in a.names:
            rom = cartridge(name)
            with open(os.path.join(a.write, name + ".nds"), "wb") as f:
                f.write(rom)
            print("%-9s %s  %d frames" % (name, hashlib.sha256(rom).hexdigest(), frames(name)))
        return 0
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-workloads-"))
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    os.makedirs(out, exist_ok=True)

    def obj(src, folder, opt):
        o = os.path.join(folder, os.path.basename(src)[:-4] + ".o")
        subprocess.run(["g++", opt, "-std=c++20", "-w", "-DNDS_CHECKED", "-DNDS_NO_DEBUG", "-I" + roms.RT, "-c", src, "-o", o], check=True)
        return o
    bad = ran = skipped = partial = 0
    with concurrent.futures.ThreadPoolExecutor(min(6, os.cpu_count() or 2)) as ex:
        runtime = list(ex.map(lambda s: obj(s, out, "-O2"), [os.path.join(roms.RT, s + ".cpp") for s in roms.RUNTIME]
                              + [os.path.join(roms.HOST, "host.cpp"), os.path.join(roms.HOST, "coro_x64.cpp")]))

        def made(name):
            folder = os.path.join(out, name)
            code = os.path.join(folder, "code")
            os.makedirs(folder, exist_ok=True)
            rom = os.path.join(folder, name + ".nds")
            with open(rom, "wb") as f:
                f.write(cartridge(name, 0))
            subprocess.run([core, "recompile", rom, "--out", code, "--jobs", "1"], check=True, stdout=subprocess.DEVNULL)
            exe = os.path.join(folder, "headless")
            mine = [obj(os.path.join(code, x), folder, "-O1") for x in sorted(os.listdir(code)) if x.endswith(".cpp")]
            subprocess.run(["g++", *mine, *runtime, "-lpthread", "-o", exe], check=True)
            return exe, folder
        exes = dict(zip([*a.names, "waiting"], ex.map(made, [*a.names, "waiting"])))
        for facts, known, half, lines in ex.map(lambda n: check(n, *exes[n]), a.names):
            print("\n".join(lines))
            for what, ok in facts:
                ran, bad = ran + 1, bad + (not ok)
                if not ok:
                    print("BAD  " + what)
            for what in known:
                skipped += 1
                print("KNOWN " + what)
            for what in half:
                partial += 1
                print("incomplete: " + what)
    print("-- where a run's time goes (ms a frame), and the part of it the CPUs and the geometry have")
    for name in [*a.names, "waiting"]:                  # (one at a time: these are times)
        part, line = shown(name, *exes[name])
        print("     %-9s %3.0f%%  %s" % (name, 100 * (part or 0), line))
        if name == "waiting":
            ran, bad = ran + 1, bad + (part is None or part >= FIT)
            print("%s a program that only waits is no measure of a CPU" % ("BAD " if part is None or part >= FIT else "ok  "))
    print("cases: %d run, %d failed, %d skipped, %d incomplete (facts of %d workloads; skipped: KNOWN above)" % (ran, bad, skipped, partial, len(a.names)))
    return bad != 0


if __name__ == "__main__":
    sys.exit(main())
