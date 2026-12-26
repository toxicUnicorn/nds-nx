"""Code and constants that change in memory: what a recompiled function does once they are not those it was built from.

    python tests/code_changes.py [DIR]          (needs g++ and core/bin/nds-core; Linux or WSL)

A cartridge is made of a small program (ARM and Thumb, an ITCM part, three overlays over one address, a program
of the ARM7) and recompiled as any game is. Then tests/code_changes.cpp writes over parts of it, by either CPU
and through the repetitions of main RAM, and calls it: the answers must be the ones of what lies in memory now,
recompiled, recompiled with every literal read as it runs, and with everything interpreted.

A second cartridge has overlays by the dozen, and a script of what is stored where and what each call must give
then (steps(), below; the numbers are worked out here, from what lies in memory, not taken from a run):
  order      three overlays of one address in every order of two, stored in four ways, called in three
  overlap    an overlay over half of another, and one that begins where another ends, in every order of three
  equal      overlays with the same function that calls another one; the same all through; a difference in a
             function the runtime does not look at to tell which of the two is there
  chain      program -> A -> B -> C -> D and back, by bl (C is Thumb), through a register and by jumps, B, C and D
             changed for others; with --rounds 1, which does not find the bl's C and D, the interpreter runs them
  under      the overlay a call will return to changed while the call runs
  bounds     one store at the last byte before a function, at its first, its last and the first after it: only
             the middle two may be taken for a change of it, and none may leave the old result
  copies     functions copied over each other, without a profile and with one that has the code of a copy
  decipher   an overlay that deciphers itself is left to the interpreter, those that nearly look so are not
It runs recompiled, with literals read, interpreted, with --rounds 1 and with a profile. Each step, what was wanted
and what came is in DIR/steps-*.log. Last, the runtime with a fault put into a copy of it must fail: CONTROLS."""
import concurrent.futures
import hashlib
import itertools
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import build                                            # noqa: E402
from ndskit.recomp.selftest import Asm                  # noqa: E402

BASE, ITCM, OV, BASE7 = 0x02000000, 0x01FF8000, 0x02010000, 0x03800000


def words(*w):
    return b"".join(struct.pack("<I", x) for x in w)


def bl(at, to, link=True):
    return (0xEB000000 if link else 0xEA000000) | ((to - at - 8) >> 2 & 0xFFFFFF)


def ret(n):                                             # mov r0, #n; bx lr
    return words(0xE3A00000 | n, 0xE12FFF1E)


def image(parts, size):
    b = bytearray(size)
    for at, data in parts.items():
        b[at:at + len(data)] = data
    return bytes(b)


PUSH, POP = 0xE52DE004, 0xE49DF004                      # push {lr}; pop {pc}
FUNCS = [0x100, 0x120, 0x140, 0x160, 0x180, 0x210, 0x240, 0x260, 0x280, 0x2C0, 0x2E0, 0x300, 0x320, 0x340, 0x380, 0x3A0,
         0x3C0, 0x3E0, 0x400]
WORD = 0x44332211
VRAM = 0x06800000
vram = ret(60) + b"\0" * 8
main = image({
    # the start, never run here: how the functions are found
    0x000: words(PUSH, *(bl(BASE + 4 + 4 * k, BASE + f) for k, f in enumerate(FUNCS)), POP),
    0x100: ret(1),                                      # A
    0x120: words(PUSH, bl(BASE + 0x124, BASE + 0x100), POP),            # calls A
    0x140: words(bl(BASE + 0x140, BASE + 0x100, False)),                # jumps to A
    0x160: words(PUSH, 0xE59F3004, 0xE12FFF33, POP, BASE + 0x100),      # ldr r3, =A; blx r3
    0x180: words(0xE59F0000, 0xE12FFF1E, 0x1234),       # ldr r0, =0x1234; bx lr
    0x200: struct.pack("<2H", 0x2005, 0x4770),          # Thumb: movs r0, #5; bx lr
    0x210: words(PUSH, 0xFA000000 | ((BASE + 0x200 - (BASE + 0x214) - 8) >> 2 & 0xFFFFFF), POP),    # blx the Thumb one
    # writes over the function it calls: str r1, [r2]; bl A2; pop {pc}
    0x240: words(PUSH, 0xE5821000, bl(BASE + 0x248, BASE + 0x260), POP),
    0x260: ret(6),
    # a loop that a store of its own changes: r0 = 0, then add r0, r0, #1 until r3 is 0 (str r1, [r2] in it)
    0x280: words(0xE3A00000, 0xE2800001, 0xE5821000, 0xE2533001, 0x1AFFFFFB, 0xE12FFF1E),
    # calls the writer at 0x2E0 (str r1, [r2]; bx lr), then goes on with what the writer changed below it
    0x2C0: words(PUSH, bl(BASE + 0x2C4, BASE + 0x2E0), 0xE3A00007, POP),
    0x2E0: words(0xE5821000, 0xE12FFF1E),
    0x300: words(PUSH, bl(BASE + 0x304, ITCM + 0x20), POP),             # calls the ITCM
    0x320: words(PUSH, 0xE59F3004, 0xE12FFF33, POP, OV + 0x40),         # calls the overlay's function through a pointer
    0x340: words(0xE3A00003, 0xE2800004, 0xE12FFF1E),   # mov r0, #3; add r0, r0, #4; bx lr
    # a literal written just before it is read: str r1, [r2]; ldr r0, =7; bx lr
    0x380: words(0xE5821000, 0xE59F0000, 0xE12FFF1E, 7),
    # literals read across their alignment: ldr r0, [pc, #1]; ldrh r0, [pc, #1]
    0x3A0: words(0xE59F0001, 0xE12FFF1E, WORD, 0x55),
    0x3C0: words(0xE1DF00B1, 0xE12FFF1E, WORD),
    # one written further on in the loop that reads it: ldr r0, =7; str r1, [r2]; subs r3, r3, #1; bne; bx lr
    0x3E0: words(0xE59F000C, 0xE5821000, 0xE2533001, 0x1AFFFFFB, 0xE12FFF1E, 7),
    # into VRAM: ldr r12, =VRAM; bx r12
    0x400: words(0xE59FC000, 0xE12FFF1C, VRAM),
    0xF00: words(BASE + 0x1110, BASE + 0x1128, BASE + 0x1000, 0, 0, 0, 0x04000000, 0, 0),    # the SDK's module parameters
}, 0x1000)
itcm = image({0x20: ret(30)}, 0x100)
main7 = image({
    0x00: ret(70), 0x20: words(PUSH, bl(BASE7 + 0x24, BASE7 + 0x00), POP),
    0x40: words(PUSH, bl(BASE7 + 0x44, BASE7 + 0x20), bl(BASE7 + 0x48, BASE7 + 0x60), bl(BASE7 + 0x4C, BASE7 + 0x80), POP),
    0x60: words(0xE1DF00B1, 0xE12FFF1E, WORD),          # ldrh r0, [pc, #1]: rotated on this CPU
    0x80: words(0xE1DF00F1, 0xE12FFF1E, 0x44338011),    # ldrsh r0, [pc, #1]: the byte
}, 0x100)


def overlay(n):                                         # f: calls g beside it, adds the overlay's number
    return image({0x00: ret(n), 0x40: words(PUSH, bl(OV + 0x44, OV), 0xE2800000 | 100, POP),
                  0x80: words(OV, OV + 0x40)}, 0x100)      # (its static initialisers: how the two are found)


def cartridge(arm9, main7, entry7, overlays9, overlays7=()):
    """A cartridge of the two programs and the overlays: (id, address, bytes, where its static initialisers are)."""
    parts, at = {}, 0x4000

    def put(data):
        nonlocal at
        parts[at] = data
        at += len(data) + 0x3F & ~0x3F
        return at - (len(data) + 0x3F & ~0x3F)
    o9, o7 = put(arm9), put(main7)
    size9 = len(arm9) - 12 if arm9[-12:-8] == words(0xDEC00621) else len(arm9)
    files, tables = [], []
    for list_ in (overlays9, overlays7):
        t = b""
        for n, ram, data, (lo, hi) in list_:
            t += words(n, ram, len(data), 0, lo, hi, len(files), 0)
            files.append((put(data), len(data)))
        tables.append((put(t) if t else 0, len(t)))
    fat = put(b"".join(words(f, f + n) for f, n in files))
    header = bytearray(0x200)
    header[:16] = b"CODECHANGES\0TEST"
    header[0x20:0x40] = words(o9, BASE, BASE, size9, o7, entry7, BASE7, len(main7))
    header[0x40:0x60] = words(0, 0, fat, 8 * len(files), *tables[0], *tables[1])
    parts[0] = bytes(header)
    return image(parts, at)


def first():
    """The first cartridge: the ARM9's program with its ITCM part behind it, to be copied by its start."""
    arm9 = main + itcm + vram + words(ITCM, len(itcm), 0, VRAM, len(vram), 0) + words(0xDEC00621, 0xF00, 0)
    return cartridge(arm9, main7, BASE7 + 0x40, [(n, OV, overlay(n), (OV + 0x80, OV + 0x88)) for n in (1, 2, 3)])


# ---- the second cartridge ------------------------------------------------------------------------
MIRROR = 0x400000                                       # main RAM again
SWAP, SAME, LAP, MANY = 0x02010000, 0x02011000, 0x02012000, 0x02014000
CHAIN = dict(zip("ABCD", (0x02020000, 0x02021000, 0x02022000, 0x02023000)))
MUTUAL_M, MUTUAL_N = 0x02024000, 0x02025000
UNDER, OUTER, MIDDLE, UNDER_T = 0x02026000, 0x02027000, 0x02028000, 0x02029000
CIPHER, COPY, ICOPY = 0x0202A000, 0x02030000, 0x01FFA000
BOUNDS, BOUNDS_OV, BOUNDS_ITCM, BOUNDS_WRAM, BOUNDS_SWRAM = BASE + 0x800, 0x0202C000, 0x01FF8000, 0x03806000, 0x037F8000
SWAP7, RAM7 = 0x03804000, 0x02300000                    # the ARM7's overlays: in its own RAM, in main RAM
IMAGES = 0x02200000                                     # where the program finds what it loads itself
STYLES = {"bl": 0x20, "pointer": 0xA0, "jump": 0x120, "bx": 0x160}     # the chain's ways, and where each function of them is
LAPS = {"A": LAP, "B": LAP + 0x80, "C": LAP + 0x100}
NEAR = ("shift", "bl", "pop", "b")                      # what differs from an overlay that deciphers itself


class Code(Asm):
    """Asm with the addresses of what lies elsewhere, and gaps."""

    def __init__(self, base, **elsewhere):
        super().__init__(base)
        self.labels.update(elsewhere)

    def to(self, offset, fill=0xFFFFFFFF):
        while self.pc < self.base + offset:
            self.word(fill)
        assert self.pc == self.base + offset

    def add(self, n):
        self.dp("add", 0, 0, imm=n)

    def mov(self, n, rd=0):
        self.dp("mov", rd, 0, imm=n)

    def ret(self, n):
        self.mov(n)
        self.bx(14)

    def mark(self, n):                                  # r5 = r5 * 16 + n: the order things ran in
        self.mov(n, 12)
        self.dp("add", 5, 12, rm=5, shift="lsl", amount=4)

    def t_mark(self, n):
        self.half(0x012D)                               # lsls r5, r5, #4
        self.t_addi(5, n)


# every place the program calls: its name and key
TARGETS = {"swap": SWAP + 0x40, "same": SAME, "many": MANY + 0x200, "under": UNDER, "under-t": UNDER_T | 1, "outer": OUTER, "copy": COPY,
           "icopy": ICOPY, **{"lap%X" % o: LAP + o for o in (0, 0x70, 0x80, 0x90, 0x100, 0x140, 0x180)},
           **{"A-" + s: CHAIN["A"] + o for s, o in STYLES.items()}}
TARGETS7 = {"swap7": SWAP7 + 0x40, "ram7": RAM7 + 0x40}


def callers(a, targets, arm9):
    """bl, b and a call through a register to each: {(name, way): address}."""
    at = {}
    for name, key in targets.items():
        a.labels["to"] = key & ~1
        at[name, "bl"] = a.pc
        a.push([4, 14])
        disp = (key & ~1) - a.pc - 8 >> 2 & 0xFFFFFF
        a.word(0xFA000000 | disp if key & 1 else 0xEB000000 | disp)
        a.pop([4, 15])
        if not key & 1:
            at[name, "b"] = a.pc
            a.word(0xEA000000 | (key - a.pc - 8 >> 2 & 0xFFFFFF))
        at[name, "pointer"] = a.pc
        a.push([4, 14])
        a.word(0xE59F2008 if arm9 else 0xE59F200C)      # ldr r2, =key (r2 is no argument of what is called this way)
        if arm9:
            a.bx(2, link=True)
        else:
            a.word(0xE1A0E00F)                          # mov lr, pc
            a.bx(2)
        a.pop([4, 15])
        a.word(0)
        a.word(key)
    return at


def bounds(base):
    """Functions with nothing of another one beside them, and what the interpreter meets when one no longer ends."""
    a = Code(base)
    a.to(0x10)                                          # [0x10, 0x18)
    a.ret(10)
    a.ret(99)
    a.to(0x40)                                          # [0x40, 0x48) and its literal, [0x4C, 0x50)
    a.word(0xE59F0004)                                  # ldr r0, [pc, #4]
    a.bx(14)
    a.mov(99)
    a.word(1234)
    a.bx(14)
    a.to(0x60)                                          # Thumb: [0x60, 0x64)
    a.t_movi(0, 10)
    a.t_bx(14)
    a.t_movi(0, 99)
    a.t_bx(14)
    a.to(0xF8)                                          # [0xF8, 0x108): over the end of a page of 0x100
    a.mov(10)
    a.add(1)
    a.add(2)
    a.bx(14)
    a.ret(99)
    a.to(0x120)
    return a.assemble()


BOUND_KEYS = (0x10, 0x40, 0x61, 0xF8)


def program():
    """The ARM9's second program: callers of everything, what loads code, the functions with bounds."""
    a = Code(BASE)
    a.push([4, 14])
    starts = []
    a.raw(0, lambda L, pc: b"")
    table = a.pc
    n = 3 * len(TARGETS) + len(BOUND_KEYS) + 5
    for k in range(n):                                  # (never run: how the functions are found)
        a.word(lambda L, pc, k=k: (0xFA000000 if starts[k] & 1 else 0xEB000000) | ((starts[k] & ~1) - pc - 8 >> 2 & 0xFFFFFF))
    a.pop([4, 15])
    at = callers(a, TARGETS, True)
    for name in ("LOAD", "DECIPHER", "NOTHING", "TEN", "TWENTY"):
        at[name] = a.pc
        if name == "LOAD":                              # copies r3 words from r1 to r2; r0 stays
            a.word(0xE491C004)              # ldr r12, [r1], #4
            a.word(0xE482C004)    # str r12, [r2], #4
            a.dp("sub", 3, 3, imm=1, s=True)
            a.word(0x1AFFFFFB)                          # bne
            a.bx(14)
        elif name == "DECIPHER":                        # two words at r0
            for k in (0, 4):
                a.mem(True, 1, 0, k)
                a.dp("mvn", 1, 0, rm=1)
                a.mem(False, 1, 0, k)
            a.bx(14)
        elif name == "NOTHING":
            a.bx(14)
        else:
            a.ret(10 if name == "TEN" else 20)
    starts += list(at.values()) + [BOUNDS + k for k in BOUND_KEYS]
    starts += [at["NOTHING"]] * (n - len(starts))
    assert len(starts) == n and a.pc <= BOUNDS and table
    a.to(0x800)
    return a.assemble() + bounds(BOUNDS), at


def program7():
    a = Code(BASE7)
    a.push([4, 14])
    names = [(n, w) for n in TARGETS7 for w in ("bl", "b", "pointer")]
    at = {}
    for k in names:
        a.word(lambda L, pc, k=k: 0xEB000000 | (at[k] - pc - 8 >> 2 & 0xFFFFFF))
    a.pop([4, 15])
    at.update(callers(a, TARGETS7, False))
    return a.assemble(), at


def with_entries(a, *offsets):
    """An overlay's bytes, and its static initialisers' table: how its functions are found."""
    lo = a.pc
    for o in offsets:
        a.word(a.base + o)
    return a.base, a.assemble(), (lo, a.pc)


def chained(letter, at, plus=1):
    """One of the chain's four, its functions at STYLES; plus: another one in its place adds twice as much."""
    n = " ABCD".index(letter)
    add = (0, 1, 10, 100, 1000)[n] * plus
    nxt = CHAIN.get("ABCD"[n:n + 1])
    a = Code(CHAIN[letter])
    back = {}
    for style, o in STYLES.items():
        a.to(o, 0xE12FFF1E)                             # (bx lr: what another overlay calls must begin where a function would)
        jumps = style in ("jump", "bx")
        key = 0 if nxt is None else nxt + o | (letter == "B" and not jumps)
        if nxt is None:
            a.mark(n)
            a.mov(0) if not jumps else None       # (its callers come with nothing in r0 that counts)
            a.add(add)
            a.bx(14)
        elif style == "jump":
            a.mark(n)
            a.add(add)
            a.word(0xEA000000 | (key - a.pc - 8 >> 2 & 0xFFFFFF))
        elif style == "bx":
            a.mark(n)
            a.add(add)
            a.word(0xE59F3000)                          # ldr r3, =key
            a.bx(3)
            a.word(key)
        elif letter == "C":                             # in Thumb
            a.t_push([4], lr=True)
            a.t_mark(n)
            if style == "bl":
                a.labels["next"] = key
                a.t_bl("next", exchange=True)
            else:
                a.t_ldr_lit(3, "lit")
                a.t_bx(3, link=True)
            back[style] = a.pc | 1
            a.t_addi(0, add)
            a.t_mark(8 - n)
            a.t_pop([4], pc=True)
            a.align()
            if style != "bl":
                a.label("lit")
                a.word(key)
        else:
            a.push([4, 14])
            a.mark(n)
            if plus > 1:
                a.word(0xE1A00000)                      # (nop: it returns to another place than the first one)
            if style == "bl":
                a.word((0xFA000000 if key & 1 else 0xEB000000) | (key - a.pc - 8 >> 2 & 0xFFFFFF))
            else:
                a.ldr_lit(3, "lit")
                a.bx(3, link=True)
            back[style] = a.pc
            a.add(add)
            a.mark(8 - n)
            a.pop([4, 15])
            if style != "bl":
                a.label("lit")
                a.word(key)
    a.to(0x1C0, 0)
    return (*with_entries(a, *(STYLES.values() if letter == "A" else ())), back)


def loads_itself(base, at, first_, add, other, thumb=False):
    """Calls the program's LOAD, which puts another one over it; what is added after comes of the one there then."""
    a = Code(base, LOAD=at["LOAD"])
    if thumb:
        a.t_push([4], lr=True)
        a.t_movi(0, first_)
        a.t_bl("LOAD", exchange=True)
        a.t_addi(0, add)
        a.t_pop([4], pc=True)
        a.align()
    else:
        a.push([4, 14])
        a.mov(first_)
        a.b("LOAD", link=True)
        a.add(add)
        a.pop([4, 15])
    a.to(0x20, 0)
    a.ret(other)
    a.to(0x40, 0)                                       # the same, through a register
    a.push([4, 14])
    a.mov(first_)
    a.ldr_lit(12, "lit")
    a.bx(12, link=True)
    a.add(add)
    a.pop([4, 15])
    a.label("lit")
    a.word(at["LOAD"])
    a.to(0x80, 0)
    return with_entries(a, int(thumb), 0x20, 0x40)


def ciphered(base, at, near=None):
    """mov r0, #6; add r0, pc, r0, lsl #1; bl DECIPHER; pop {r0-r9}; b on, and what is on in cipher (recompile.rs,
    deciphers_itself). near: one of the last four another way, nothing in cipher."""
    a = Code(base)
    a.push([4, 14])
    a.push(range(10))
    a.mov(6)
    a.word(0xE08F0100 if near == "shift" else 0xE08F0080)
    a.word((0x1B000000 if near == "bl" else 0xEB000000) | (at["NOTHING" if near else "DECIPHER"] - a.pc - 8 >> 2 & 0xFFFFFF))
    a.word(0xE89D03FF if near == "pop" else 0xE8BD03FF)
    a.word(0x1A000000 if near == "b" else 0xEA000000)
    a.word(0)
    on = words(0xE280002A, 0xE8BD8010)                  # add r0, r0, #42; pop {r4, pc}
    if near == "pop":
        on = words(0xE28DD028) + on                     # add sp, sp, #40
    for w in struct.unpack("<%dI" % (len(on) // 4), on):
        a.word(w if near else ~w)
    a.to(0x40, 0)
    return with_entries(a, 0)


def second():
    """(the program, its callers, the ARM7's, its callers, {name: (address, bytes, initialisers)} for either CPU)"""
    main2, at = program()
    main72, at7 = program7()
    ov, ov7 = {}, {}

    def swap(base, n):
        a = Code(base)
        a.ret(n)
        a.to(0x40, 0)
        a.push([4, 14])
        a.word(0xEB000000 | (base - a.pc - 8 >> 2 & 0xFFFFFF))
        a.add(100)
        a.pop([4, 15])
        return with_entries(a, 0, 0x40)
    for n in (1, 2, 3):
        ov["swap%d" % n] = swap(SWAP, n)
        ov7["swap7-%d" % n] = swap(SWAP7, n)
        ov7["ram7-%d" % n] = swap(RAM7, n)
    for n in (1, 2):                                    # the same all through
        a = Code(SAME)
        a.ret(77)
        ov["same%d" % n] = with_entries(a, 0)
    # A at 0x000-0x0FF, B at 0x080-0x17F, C at 0x100-0x1FF, where A ends. Every function adds to r0, which is 0
    a = Code(LAPS["A"])
    a.add(11), a.bx(14)
    a.to(0x20)
    a.word(LAP), a.word(LAP + 0x70), a.word(LAP + 0x90)
    a.to(0x70)                                          # over the place where B begins
    a.add(50), a.add(0), a.add(0), a.add(0), a.add(1), a.bx(14)
    a.to(0x90)
    a.add(12), a.bx(14)
    a.to(0x100)
    ov["A"] = (a.base, a.assemble(), (LAP + 0x20, LAP + 0x2C))
    for name, base, funcs in (("B", LAPS["B"], {0: 21, 0x10: 22, 0x80: 23, 0xC0: 24}), ("C", LAPS["C"], {0: 31, 0x40: 32, 0x80: 33})):
        a = Code(base)
        for o, n in funcs.items():
            a.to(o)
            a.add(n), a.bx(14)
        a.to(0xD0)
        for o in funcs:
            a.word(base + o)
        a.to(0x100)
        ov[name] = (base, a.assemble(), (base + 0xD0, base + 0xD0 + 4 * len(funcs)))
    # 60 functions, of which the runtime looks at 48 to tell which overlay is there (core.cpp, how_much_there):
    # the fifth, the one that differs, is not among them
    for n in (1, 2):
        a = Code(MANY)
        for k in range(60):
            a.ret(30 + n if k == 4 else k)
        a.to(0x200, 0)
        a.push([4, 14])
        a.word(0xEB000000 | (MANY + 8 * 4 - a.pc - 8 >> 2 & 0xFFFFFF))
        a.add(100)
        a.pop([4, 15])
        ov["many%d" % n] = with_entries(a, *(8 * k for k in range(60)), 0x200)
    backs = {}
    for name, letter, plus in (("A", "A", 1), ("B", "B", 1), ("C", "C", 1), ("D", "D", 1), ("B2", "B", 2), ("C2", "C", 2)):
        *o, back = chained(letter, at, plus)
        ov["chain-" + name] = tuple(o)
        backs[name] = back
    for name, base, other, add in (("M", MUTUAL_M, MUTUAL_N, 1), ("N", MUTUAL_N, MUTUAL_M, 10)):     # each calls the other
        a = Code(base)
        a.push([4, 14])
        a.dp("cmp", 0, 3, imm=0)
        a.b("end", cond=0)
        a.dp("sub", 3, 3, imm=1)
        a.word(0xEB000000 | (other - a.pc - 8 >> 2 & 0xFFFFFF))
        a.add(add)
        a.label("end")
        a.pop([4, 15])
        ov["mutual-" + name] = with_entries(a, *([0] if name == "M" else []))
    ov["X"] = loads_itself(UNDER, at, 5, 10, 1)
    ov["Y"] = loads_itself(UNDER, at, 5, 20, 2)         # another instruction where the call returns
    ov["Z"] = loads_itself(UNDER, at, 6, 10, 3)         # the same one there, another before the call
    ov["V"] = loads_itself(UNDER, at, 5, 10, 4)         # the same function, another one beside it
    ov["X-t"] = loads_itself(UNDER_T, at, 5, 10, 1, thumb=True)
    ov["Y-t"] = loads_itself(UNDER_T, at, 5, 20, 2, thumb=True)
    for name, add in (("outer1", 1), ("outer2", 3)):    # calls the middle one, which calls LOAD
        a = Code(OUTER)
        a.push([4, 14])
        a.mov(5)
        a.word(0xEB000000 | (MIDDLE - a.pc - 8 >> 2 & 0xFFFFFF))
        a.add(add)
        a.pop([4, 15])
        ov[name] = with_entries(a, 0)
    a = Code(MIDDLE, LOAD=at["LOAD"])
    a.push([4, 14])
    a.b("LOAD", link=True)
    a.add(100)
    a.pop([4, 15])
    ov["middle"] = with_entries(a, 0)
    ov["cipher"] = ciphered(CIPHER, at)
    for k, near in enumerate(NEAR):
        ov["near-" + near] = ciphered(CIPHER + 0x100 * (k + 1), at, near)

    def bounded(base):
        a = Code(base)
        for w in struct.unpack("<72I", bounds(base)):
            a.word(w)
        return with_entries(a, *BOUND_KEYS)
    ov["bounds"], ov["bounds-itcm"] = bounded(BOUNDS_OV), bounded(BOUNDS_ITCM)
    ov7["bounds-wram"], ov7["bounds-swram"] = bounded(BOUNDS_WRAM), bounded(BOUNDS_SWRAM)
    return main2, at, main72, at7, ov, ov7, backs


def steps(way, made):
    """The script of tests/code_changes.cpp for one way to run. way: recompiled, literals, interpreted, rounds, profile."""
    main2, at, main72, at7, ov, ov7, backs = made
    out = []
    held = way != "interpreted"                         # (interpreted, no function is known to be there: nothing to tell)

    def case(name):
        out.append("case " + name)

    def store(name, addr, data, cpu=9, size=4, told=None):
        out.append("put %d %X %d %s %s%s" % (cpu, addr, size, name, data.hex(), "" if told is None or not held else " told=%d" % told))

    def load(name, cpu=9, size=4, mirror=0, of=ov):
        store(name, of[name][0] + mirror, of[name][1], cpu, size)

    def call(key, r0, how="native", cpu=9, before=None, **after):
        regs = ["r%s:%X" % (r, v) for r, v in (before or {}).items()] + ["r0=%X" % (r0 & 0xFFFFFFFF)]
        regs += ["r%s=%X" % (r[1:], v) for r, v in after.items()]
        out.append("call %d %X how=%s %s" % (cpu, key, how if held else "interp", " ".join(regs)))

    def ways(name, r0, how="native", places=at, cpu=9, before=None):
        for w in ("bl", "b", "pointer"):
            if (name, w) in places:
                call(places[name, w], r0, how, cpu, before)

    # ---- order: each of the nine pairs of what was there and what comes
    order = (1, 1, 2, 1, 3, 2, 2, 3, 3, 1)
    assert {*zip(order, order[1:])} == {*itertools.product((1, 2, 3), repeat=2)}
    for how, (cpu, size, mirror) in {"arm9": (9, 4, 0), "arm7": (7, 4, 0), "mirror": (9, 4, MIRROR), "arm7-mirror-bytes": (7, 1, 2 * MIRROR),
                                     "blocks": (9, 8, 0)}.items():
        case("order-" + how)
        for n in order:
            load("swap%d" % n, cpu, size, mirror)
            ways("swap", 100 + n)
    for name, addr, hows in (("swap7", SWAP7, ((7, 4, 0), (7, 1, 0x10000))), ("ram7", RAM7, ((9, 4, 0), (7, 4, 0), (9, 2, MIRROR)))):
        for cpu, size, mirror in hows:
            case("order-%s-by-arm%d-%X" % (name, cpu, mirror))
            for n in order:
                load("%s-%d" % (name, n), cpu, size, mirror, ov7)
                ways(name, 100 + n, places=at7, cpu=7)

    # ---- overlap: whose bytes lie at each quarter says what each function gives
    for turn in itertools.product("ABC", repeat=3):
        case("overlap-" + "".join(turn))
        there = [None] * 4                              # of 0x000, 0x080, 0x100, 0x180
        for name in turn:
            load(name)
            k = "ABC".index(name)
            there[k] = there[k + 1] = name
            gives = {0: there[0] and 11, 0x80: {"A": 1, "B": 21}.get(there[1]), 0x90: {"A": 12, "B": 22}.get(there[1]),
                     0x100: {"B": 23, "C": 31}.get(there[2]), 0x140: {"B": 24, "C": 32}.get(there[2]), 0x180: there[3] and 33,
                     0x70: there[0] and 50 + {"A": 1, "B": 21}[there[1]]}
            for o, n in gives.items():
                if n:
                    # (A's own function is entered in the middle, or runs on into B's: no function of either)
                    ways("lap%X" % o, n, "any" if o in (0x70, 0x80) else "native")

    # ---- equal functions in two overlays
    case("equal-all-through")
    for n in (1, 2, 2, 1):
        load("same%d" % n)
        ways("same", 77)
    for name, one in (("swap", SWAP), ("many", MANY + 8 * 4)):     # the function called alone written, then all of it
        case("equal-" + name)
        for n in (1, 2, 1, 2):
            load("%s%d" % (name, n))
            ways(name, 100 + n if name == "swap" else 130 + n)
            data = ov["%s%d" % (name, 3 - n)][1][one - ov[name + "1"][0]:][:8]
            store("callee-of-%d" % (3 - n), one, data)
            ways(name, 100 + 3 - n if name == "swap" else 130 + 3 - n)

    # ---- chain
    # --rounds 1 finds neither the bl's C nor its D (what a pointer names is looked for from the first round on); a
    # plain b to another overlay is followed by no search at all (KNOWN): the interpreter runs what it leads to
    late = {s: "interp" if (way, s) == ("rounds", "bl") or s == "jump" else "native" for s in STYLES}
    none = {s: words(0xE12FFF1E) if s in ("jump", "bx") else words(0xE3A00000, 0xE12FFF1E) for s in STYLES}
    for b, c, d in itertools.product(("B", "B2"), ("C", "C2"), ("D", None)):
        case("chain-A-%s-%s-%s" % (b, c, d or "nothing"))
        for x in ("A", b, c):
            load("chain-" + x)
        if d:
            load("chain-D")
        else:                                           # not loaded yet: the least that can be called lies there
            for s, o in STYLES.items():
                store("nothing-" + s, CHAIN["D"] + o, none[s])
        total = 1 + (20 if b == "B2" else 10) + (200 if c == "C2" else 100) + (1000 if d else 0)
        for s in STYLES:
            order_ = 0x1234567 if d else 0x123567
            if s in ("jump", "bx"):
                order_ = 0x1234 if d else 0x123
            how = late[s] if d else "interp"
            back = {"r14": backs[c].get(s, 0xFFFFFFF0)}
            call(CHAIN["A"] + STYLES[s], total, how, before={0: 0, 5: 0}, r5=order_, **back)
            for w in ("bl", "b", "pointer"):
                call(at["A-" + s, w], total, how, before={0: 0, 5: 0}, r5=order_)
    case("chain-one-after-another")                     # nothing but what changes is stored
    for x in "ABCD":
        load("chain-" + x)
    for b, c in (("B", "C"), ("B2", "C"), ("B2", "C2"), ("B", "C2"), ("B", "C")):
        load("chain-" + b)
        load("chain-" + c)
        for s in STYLES:
            call(CHAIN["A"] + STYLES[s], 1001 + (20 if b == "B2" else 10) + (200 if c == "C2" else 100), late[s], before={0: 0, 5: 0},
                 r5=0x1234 if s in ("jump", "bx") else 0x1234567)
    case("chain-mutual")
    load("mutual-M"), load("mutual-N")
    for n, want in ((0, 0), (1, 1), (4, 22), (5, 23)):
        call(MUTUAL_M, want, before={0: 0, 3: n})

    # ---- under: the code a call returns to is changed while it runs
    unknown = loads_itself(UNDER, at, 5, 30, 5)[1]       # (in no overlay of the cartridge)
    for name, comes, beside in (("Y", 25, 2), ("Z", 15, 3), ("V", 15, 4), ("X", 15, 1), ("unknown", 35, 5)):
        for entry, back in ((0, 0xC), (0x40, 0x50)):
            case("under-X-%s-%X" % (name, entry))
            data = unknown if name == "unknown" else ov[name][1]
            load("X")
            store("image-of-" + name, IMAGES, data)
            args = {0: 0, 1: IMAGES, 2: UNDER, 3: len(data) // 4}
            how = "interp" if name == "unknown" else "any"
            call(UNDER + 0x20, 1)
            call(UNDER + entry, comes, "native" if name in "XV" else how, before=args, r14=UNDER + back)
            call(UNDER + 0x20, beside, "interp" if name == "unknown" else "native")
            again = {"Y": 25, "Z": 16, "V": 15, "X": 15, "unknown": 35}[name]
            call(UNDER + entry, again, "interp" if name == "unknown" else "native", before=args, r14=UNDER + back)
            load("X")
            if entry == 0:
                call(at["under", "bl"], comes, how, before=args)
                load("X")
                call(at["under", "b"], comes, how, before=args)
    case("under-thumb")
    load("X-t")
    store("image-of-Y-t", IMAGES, ov["Y-t"][1])
    args = {0: 0, 1: IMAGES, 2: UNDER_T, 3: len(ov["Y-t"][1]) // 4}
    call(UNDER_T | 1, 25, "any", before=args, r14=UNDER_T + 8 | 1)
    load("X-t")
    call(at["under-t", "bl"], 25, "any", before=args)
    call(UNDER_T | 1, 25, before=args)
    case("under-two-calls-deep")
    load("outer1"), load("middle")
    store("image-of-outer2", IMAGES, ov["outer2"][1])
    args = {0: 0, 1: IMAGES, 2: OUTER, 3: len(ov["outer2"][1]) // 4}
    call(OUTER, 108, "any", before=args)
    call(OUTER, 108, before=args)
    load("outer1")
    store("image-of-outer1", IMAGES, ov["outer1"][1])
    call(at["outer", "bl"], 106, before=args)

    # ---- bounds: (function, its number, [(offset, size, bytes, taken for a change, the number then)])
    lit = int(way != "literals")                        # (read as it runs, a literal is none of the function's bytes)
    b99, bx = words(0xE3A00063), words(0x012FFF1E)      # (bxeq lr does not return here: on into mov r0, #99)
    stores = [
        (0x10, 10, [(0x0F, 1, b"\1", 0, 10), (0x10, 1, b"\x2C", 1, 44), (0x17, 1, b"\1", 1, 99), (0x18, 1, b"\1", 0, 10),
                    (0x0E, 2, b"\1\1", 0, 10), (0x10, 2, b"\x2C\0", 1, 44), (0x16, 2, b"\x2F\1", 1, 99), (0x18, 2, b"\1\1", 0, 10),
                    (0x0C, 4, b"\1\1\1\1", 0, 10), (0x10, 4, words(0xE3A0002C), 1, 44), (0x14, 4, bx, 1, 99), (0x18, 4, b"\1\1\1\1", 0, 10),
                    (0x08, 8, bytes(8), 0, 10), (0x0C, 8, words(0, 0xE3A0002C), 1, 44), (0x14, 8, bx + words(0xE3A00062), 1, 98), (0x18, 8, bytes(8), 0, 10)]),
        (0x40, 1234, [(0x3F, 1, b"\1", 0, 1234), (0x40, 1, b"\x08", 1, 0xE12FFF1E), (0x47, 1, b"\1", 1, 99),
                      (0x48, 1, b"\1", 0, 1234), (0x4B, 1, b"\1", 0, 1234), (0x4C, 1, b"\x2C", lit, 0x42C), (0x4F, 1, b"\1", lit, 0x010004D2),
                      (0x50, 1, b"\1", 0, 1234), (0x4A, 2, b"\1\1", 0, 1234), (0x4C, 2, b"\x2C\0", lit, 0x2C), (0x4E, 2, b"\0\1", lit, 0x010004D2),
                      (0x50, 2, b"\1\1", 0, 1234), (0x48, 4, b99, 0, 1234), (0x4C, 4, words(77), lit, 77), (0x50, 4, words(77), 0, 1234)]),
        (0x61, 10, [(0x5F, 1, b"\1", 0, 10), (0x60, 1, b"\x2C", 1, 44), (0x63, 1, b"\x46", 1, 99), (0x64, 1, b"\1", 0, 10),
                    (0x5E, 2, b"\1\1", 0, 10), (0x60, 2, b"\x2C\x20", 1, 44), (0x62, 2, b"\xC0\x46", 1, 99), (0x64, 2, b"\1\1", 0, 10),
                    (0x5C, 4, bytes(4), 0, 10), (0x60, 4, b"\x2C\x20\x70\x47", 1, 44), (0x64, 4, bytes(4), 0, 10)]),
        (0xF8, 13, [(0xF7, 1, b"\1", 0, 13), (0xF8, 1, b"\x2C", 1, 47), (0xFF, 1, b"\2", 1, 12), (0x100, 1, b"\5", 1, 16),
                    (0x107, 1, b"\1", 1, 99), (0x108, 1, b"\1", 0, 13), (0xF6, 2, bytes(2), 0, 13), (0xFC, 2, b"\7\0", 1, 19), (0x100, 2, b"\5\0", 1, 16),
                    (0x108, 2, bytes(2), 0, 13), (0xF4, 4, bytes(4), 0, 13), (0xFC, 4, words(0xE2800007), 1, 19), (0x100, 4, words(0xE2800005), 1, 16),
                    (0x108, 4, bytes(4), 0, 13), (0xFC, 8, words(0xE2800007, 0xE2800005), 1, 22), (0xF0, 8, bytes(8), 0, 13)])]
    places = [("main", BOUNDS, None, 9, [(9, 0), (7, 0), (9, MIRROR), (7, 3 * MIRROR)]), ("bounds", BOUNDS_OV, ov, 9, [(9, 0), (7, 0), (7, MIRROR)]),
              ("bounds-itcm", BOUNDS_ITCM, ov, 9, [(9, 0), (9, 0x8000 - 0x100000)]), ("bounds-wram", BOUNDS_WRAM, ov7, 7, [(7, 0), (7, 0x10000)]),
              ("bounds-swram", BOUNDS_SWRAM, ov7, 7, [(7, 0), (7, -0x8000)])]
    for name, base, of, cpu, writers in places:
        for by, mirror in writers:
            for f, number, list_ in stores:
                case("bounds-%s-%X-by-arm%d-%X" % (name, f, by, mirror & 0xFFFFFFFF))
                whole = bounds(base)
                if of:
                    load(name, cpu, of=of)
                call(base + f, number, cpu=cpu)
                for o, size, data, told, then in list_:
                    store("%X" % o, base + mirror + o, data, by, size, told)
                    call(base + f, then, "any" if told else "native", cpu=cpu)
                    lo = o & ~3                          # as it was, and known to be there again
                    store("back", base + lo, whole[lo:o + size + 3 & ~3], cpu)
                    call(base + f, number, cpu=cpu)
                # the same bytes again: the result stays (that it is taken for a change is no fault)
                store("same", base + (f & ~3), whole[f & ~3:][:4], by)
                call(base + f, number, cpu=cpu)

    # ---- copies
    ten, twenty = words(0xE3A0000A, 0xE12FFF1E), words(0xE3A00014, 0xE12FFF1E)
    for name, addr in (("copy", COPY), ("icopy", ICOPY)):
        case("copies-" + name)
        for n in (10, 20, 10, 20, 20, 10):
            store("copy-of-%d" % n, addr, ten if n == 10 else twenty)
            # (the profile has the first alone: the module made of it is for those bytes)
            ways(name, n, "native" if way == "profile" and n == 10 else "interp")
    case("copies-over-a-function")
    for n in (10, 20, 10):
        store("copy-of-%d" % n, at["TEN"], ten if n == 10 else twenty)
        call(at["TEN"], n, "native" if n == 10 else "interp")

    # ---- decipher
    case("decipher")
    for _ in range(2):
        load("cipher")                                  # (deciphered once, it would be enciphered by the next call)
        call(CIPHER, 43, "interp", before={0: 1})
    for near in NEAR:
        load("near-" + near)
        call(ov["near-" + near][0], 43, before={0: 1})
    return "\n".join(out) + "\n"


def profile(rom):
    """What tools/profile.py would write of a run that met the first copy, in main RAM and in the ITCM."""
    code = words(0xE3A0000A, 0xE12FFF1E).hex().upper()
    return "\n".join(["nds-profile 2", "rom-sha256 " + hashlib.sha256(rom).hexdigest(), "frames 60",
                      *("interp-call 9 %08X 20" % a for a in (COPY, ICOPY)), *("code 9 %08X %s" % (a, code) for a in (COPY, ICOPY)), "end", ""])


# A fault put into a copy of ndskit/runtime/core.cpp, and a case that must go wrong with it.
CONTROLS = [
    ("a store never forgets what was known", "            set_state(w[k].m, w[k].i, ARM_UNKNOWN);             // (takes it out of w)",
     "            ++k;", "order-arm9"),
    ("nothing is asked when a call returns", "bool arm_returned(ArmContext& c, uint32_t which) { return arm_resumed(c, which, c.pc); }",
     "bool arm_returned(ArmContext&, uint32_t) { return false; }", "under-X-Y-0"),
    ("a function's first byte is left out", "if (at < w[k].hi && at + n > w[k].lo)", "if (at < w[k].hi && at + n > w[k].lo + 1)", "bounds-main-10-by-arm9-0"),
    ("... its last byte", "if (at < w[k].hi && at + n > w[k].lo)", "if (at + 1 < w[k].hi && at + n > w[k].lo)", "bounds-main-10-by-arm9-0"),
    ("... the byte after it taken for its own", "if (at < w[k].hi && at + n > w[k].lo)", "if (at <= w[k].hi && at + n > w[k].lo)", "bounds-main-10-by-arm9-0"),
    ("a function over two pages watched in the second alone", "            g_code_page[at >> 8] = 1;",
     "            if ((at + n) & 0xFF) g_code_page[at >> 8] = 1;", "bounds-main-F8-by-arm9-0"),
]


def functions(folder):
    """The functions of each module of the generated code: {module: {key}}."""
    out = {}
    for name in os.listdir(folder):
        m = re.fullmatch(r"p_(\w+)_table\.cpp", name)
        if m:
            with open(os.path.join(folder, name)) as f:
                out[m[1].upper()] = {int(k, 16) for k in re.findall(r"^    \{0x([0-9A-F]{8})u, [ft]_", f.read(), re.M)}
    return out


def main_():
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="nds-nx-code-")
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    os.makedirs(out, exist_ok=True)
    made = second()
    main2, at, main72, _, ov, ov7, _ = made
    numbered = {name: k + 1 for k, name in enumerate(ov)}
    rom2 = cartridge(main2, main72, BASE7, [(numbered[n], *o) for n, o in ov.items()], [(k + 1, *o) for k, o in enumerate(ov7.values())])
    for name, data in (("test.nds", first()), ("main.bin", main), ("itcm.bin", itcm), ("main7.bin", main7),
                       *(("ov%d.bin" % n, overlay(n)) for n in (1, 2, 3)),
                       ("second.nds", rom2), ("main2.bin", main2), ("main72.bin", main72), ("profile.txt", profile(rom2).encode())):
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
    rt = os.path.join(ROOT, "ndskit", "runtime")
    with open(os.path.join(rt, "core.cpp"), encoding="utf-8") as f:
        runtime = f.read()
    bad = ran = 0

    def fact(what, ok):
        nonlocal bad, ran
        ran, bad = ran + 1, bad + (not ok)
        print("%-4s %s" % ("ok" if ok else "BAD", what))

    def compiled(src, obj):
        subprocess.run(["g++", "-std=c++20", "-O1", "-w", "-DNDS_CHECKED", "-I" + rt, "-c", src, "-o", obj], check=True)
        return obj

    def recompiled(name, rom, *options):
        """(the log, the folder of the generated code)"""
        code = os.path.join(out, name)
        p = subprocess.run([core, "recompile", os.path.join(out, rom), "--out", code, *options], check=True, capture_output=True, text=True)
        return p.stdout + p.stderr, code
    converted = {name: recompiled(name, rom, *options) for name, rom, *options in (
        ("recompiled", "test.nds"), ("reading", "test.nds", "--read-literals"),
        ("recompiled2", "second.nds"), ("reading2", "second.nds", "--read-literals"), ("rounds2", "second.nds", "--rounds", "1"),
        ("profile2", "second.nds", "--profile", os.path.join(out, "profile.txt")), ("one-job2", "second.nds", "--jobs", "1"))}
    with concurrent.futures.ThreadPoolExecutor(min(6, os.cpu_count() or 2)) as ex:
        shared = [ex.submit(compiled, src, os.path.join(out, os.path.basename(src)[:-4] + ".o"))
                  for src in (os.path.join(ROOT, "tests", "code_changes.cpp"), os.path.join(rt, "core.cpp"), os.path.join(rt, "interp.cpp"))]
        objs = {name: [ex.submit(compiled, os.path.join(code, x), os.path.join(code, x[:-4] + ".o")) for x in sorted(os.listdir(code)) if x.endswith(".cpp")]
                for name, (_, code) in converted.items() if name != "one-job2"}
        broken = []
        for k, (what, old, new, case) in enumerate(CONTROLS):
            if runtime.count(old) != 1:
                sys.exit("the control \"%s\": its place is no longer in core.cpp" % what)
            src = os.path.join(out, "control%d.cpp" % k)
            with open(src, "w", encoding="utf-8") as f:
                f.write(runtime.replace(old, new))
            broken.append(ex.submit(compiled, src, src[:-4] + ".o"))

        def linked(name, code, core_):
            exe = os.path.join(out, name + ".test")
            subprocess.run(["g++", "-o", exe, shared[0].result(), core_.result(), shared[2].result(), *(o.result() for o in objs[code])], check=True)
            return exe
        exe = {name: linked(name, name, shared[1]) for name in objs}
        faulty = [linked("control%d" % k, "recompiled2", o) for k, o in enumerate(broken)]

    def script(way):
        path = os.path.join(out, "steps-%s.txt" % way)
        with open(path, "w") as f:
            f.write(steps(way, made))
        return path
    runs = [[exe["recompiled"], out, "recompiled"], [exe["reading"], out, "literals read"], [exe["recompiled"], out, "interpreted"]]
    for way, name in (("recompiled", "recompiled2"), ("literals", "reading2"), ("interpreted", "recompiled2"), ("rounds", "rounds2"), ("profile", "profile2")):
        runs.append([exe[name], out, way, script(way), os.path.join(out, "steps-%s.log" % way)])
    controls = [[e, out, "recompiled", script("recompiled"), os.path.join(out, "control%d.log" % k)] for k, e in enumerate(faulty)]
    with concurrent.futures.ThreadPoolExecutor(min(6, os.cpu_count() or 2)) as ex:
        done = list(ex.map(lambda r: subprocess.run(r, capture_output=True, text=True), runs + controls))
    code = 0
    for p in done[:len(runs)]:
        print((p.stdout + p.stderr).rstrip())
        n = re.search(r"^(\d+) bad of (\d+)$", p.stdout, re.M)
        code = code or p.returncode or (0 if n and int(n[2]) else 1)
        ran, bad = ran + int(n[2] if n else 0), bad + int(n[1] if n else 1)

    print("-- the orders gone through: every one of two of an address's three overlays (1 1 2 1 3 2 2 3 3 1), every one of three of A, B, C")
    print("-- what was recompiled, what was left to the interpreter")
    found = {name: functions(folder) for name, (_, folder) in converted.items()}
    skipped = 0
    for name, late in (("recompiled2", ""), ("rounds2", "CD")):
        for s, o in STYLES.items():
            got = "".join(x for x in "ABCD" if CHAIN[x] + o | (x == "C" and s in ("bl", "pointer")) in
                          found[name].get("ARM9_OV%d" % numbered["chain-" + x], ()))
            left = "".join(x for x in "ABCD" if x not in got)
            print("     %-10s %-7s recompiled: %-4s  interpreted: %s" % (name[:-1], s, got, left or "none"))
            if s != "jump":
                fact("the chain by %s, %s: what is found" % (s, name[:-1]), left == (late if s == "bl" else ""))
            elif left == "BCD":
                # KNOWN: recompile.rs says that what an overlay's code reaches in another one is looked for there, but
                # after a plain b out of the memory of its run the descent ends as a conflict (discover.rs,
                # descend_once), with no tail kept. The result is right, and slower
                skipped += 1
                print("KNOWN a plain b from one overlay to another does not make its target known (%s)" % name[:-1])
            else:
                fact("KNOWN no more: a plain b to another overlay is followed (%s found): take the exception out" % got, False)
    fact("--rounds 1 says that not all was looked for", "not all looked for" in converted["rounds2"][0])
    fact("... and the full search does not", "not all looked for" not in converted["recompiled2"][0])

    def files(name):
        folder = converted[name][1]
        return {x: open(os.path.join(folder, x), "rb").read() for x in os.listdir(folder) if x.endswith((".cpp", ".h"))}
    fact("one thread writes the code that many do", files("one-job2") == files("recompiled2"))
    fact("the profile's copies are modules", {k for k, v in found["profile2"].items() if v and k not in found["recompiled2"]} == {"ARM9_OV1024", "ARM9_OV1025"})
    said = converted["recompiled2"][0]
    fact("only the overlay in cipher is left out", re.findall(r"^overlay (\d+): deciphers its own code", said, re.M) == [str(numbered["cipher"])]
         and "ARM9_OV%d" % numbered["cipher"] not in found["recompiled2"] and all("ARM9_OV%d" % numbered["near-" + x] in found["recompiled2"] for x in NEAR))
    print("-- the runtime with a fault put into it")
    for (what, _, _, case), p in zip(CONTROLS, done[len(runs):]):
        fact("%s: %s" % (what, "seen (%s)" % case if p.returncode == 1 else "exit code %d" % p.returncode),
             p.returncode == 1 and re.search(r"^BAD  %s: " % re.escape(case), p.stdout, re.M) is not None)
    print("cases: %d run, %d failed, %d skipped (calls, stores, facts; skipped: KNOWN above)" % (ran, bad, skipped))
    sys.exit(code != 0 or bad != 0)


if __name__ == "__main__":
    main_()
