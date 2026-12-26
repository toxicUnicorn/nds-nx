"""The functions of a program whose map is known, against those the recompiler finds, and what they answer:

    python tests/functions.py [--seed 1] [--out DIR]

Needs g++ and core/bin/nds-core (Linux or WSL). A program of some dozens of small ARM and Thumb functions is made here,
each noted as it is written: its entry and state, where its code lies and where its data, what it returns. They
call each other directly, through pointers and between the states, share tails, go on by a long Thumb `bl`, run
through every form of switch the core knows, have literal pools between them; some are reached by a pointer in data
alone, and some data looks like pointers and prologues. For each CPU the core recompiles it, and

  the maps      the functions and the code of each found (p_*_table.cpp) are the ones noted: what is one too many,
                missing, cut in two, and data taken for code is told apart
  the answers   each function called, recompiled and interpreted, gives the number written down here for it, and
                everything else (registers, sp, memory) as armemu leaves it. What the core leaves to the interpreter
                (report.txt) is told, and is not counted as recompiled
  the same      again with other --jobs: every file alike; at another address: the same map
  the check     a map with a function too few, one too many, or none must be seen to be wrong

What the core is known to get wrong stands in KNOWN, with why: counted as skipped, and a failure once it is right."""
import argparse
import os
import random
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
import fuzz                                             # noqa: E402
from ndskit.recomp import selftest as st                # noqa: E402

BASE, ELSEWHERE = 0x02000000, 0x02104000
NONE = 0xFFFFFFFF                                       # what a switch's default answers
HI, PL, LS, GE, GT, EQ, NE = 8, 5, 9, 10, 12, 0, 1
KNOWN = {
    "data that is a whole function": "push {r4, lr}; pop {r4, pc} as two numbers after a function's end: taken for a function "
                                     "nobody calls (nothing in the program tells the two apart; it is never run)",
    "a table's small function after Thumb code": "add r0, r0, #7; bx lr, that only a table of pointers leads to, right after a Thumb "
                                                 "function: boundary (discover.rs) reads the code before it as ARM too, sees no end there and "
                                                 "leaves the function out (it is interpreted when it is called)",
}
FAR = "a tail 2060 instructions long: after_bl (discover.rs) looks at 2048, takes the bl for a call and the tail for a function, and the return for the caller goes astray"


class Map(st.Asm):
    """An Asm that notes whose each byte is."""

    def __init__(self, base, cpu, seed):
        super().__init__(base)
        self.cpu, self.arch, self.rng = cpu, 5 if cpu == 9 else 4, random.Random(seed)
        self.funcs, self.whose, self.code, self.n = {}, (), True, 0

    def raw(self, size, fn):
        for f in self.whose:
            spans = self.funcs[f]["code" if self.code else "data"]
            if spans and spans[-1][1] == self.pc:
                spans[-1][1] += size
            else:
                spans.append([self.pc, self.pc + size])
        super().raw(size, fn)

    def func(self, name, answers, thumb=False, called=True, args=None):
        """A function begins. answers: what it returns for an r0; args: the r0s to call it with, and other registers."""
        self.whose = ()
        self.align(4)
        self.label(name)
        self.funcs[name] = {"key": self.pc | thumb, "code": [], "data": [], "answers": answers, "called": called,
                            "args": args or [0, 1, 7, 0x80000000, NONE]}
        self.whose, self.code = (name,), True

    def on(self, *names, code=True):
        self.whose, self.code = names, code

    def pool(self, *values):
        """Data of the function being written, at a word."""
        self.whose, own = (), self.whose
        self.align(4)
        self.whose, self.code = own, False
        for name, v in values:
            self.label(name)
            self.word(v)
        self.code = True

    def lab(self, what="L"):
        self.n += 1
        return "%s_%d" % (what, self.n)

    def say(self, n, thumb=False):
        """return n (0-255, or NONE)."""
        if thumb:
            self.t_movi(0, 0 if n == NONE else n)
            if n == NONE:
                self.half(0x43C0)                       # mvns r0, r0
            self.t_bx(14)
        else:
            self.dp("mvn", 0, imm=0) if n == NONE else self.dp("mov", 0, imm=n)
            self.bx(14)

    def cases(self, names, default, thumb=False):
        for k, c in enumerate(names):
            self.label(c)
            self.say(k, thumb)
        if default:
            self.label(default)
            self.say(NONE, thumb)


def upto(n, lo=0):
    """What a switch with the cases lo to n answers, and what to ask it: both ends, just past them, and far."""
    return {"answers": lambda x: x - lo if lo <= x <= n else NONE, "args": sorted({0, lo, (lo + n) // 2, n, n + 1, 0x7FFFFFFF, 0x80000000, NONE})}


def plain(a):
    """Functions that only call and return."""
    rng, arch = a.rng, a.arch
    M = st.M32
    k = [rng.randrange(1, 256) for _ in range(8)]
    a.func("arm leaf", lambda x: x + k[0] & M)
    a.dp("add", 0, 0, imm=k[0])
    a.bx(14)
    a.func("thumb leaf", lambda x: x + k[1] & M, thumb=True)
    a.t_addi(0, k[1])
    a.t_bx(14)
    big = [rng.getrandbits(32) for _ in range(3)]
    a.func("arm pool", lambda x: x + big[0] & M)
    a.ldr_lit(1, "P0")
    a.dp("add", 0, 0, rm=1)
    a.bx(14)
    a.pool(("P0", big[0]))
    a.func("literals that read as a function", lambda x: x + 0xE92D4010 + 0xE8BD8010 & M)
    a.ldr_lit(1, "Pa")
    a.ldr_lit(2, "Pb")
    a.dp("add", 0, 0, rm=1)
    a.dp("add", 0, 0, rm=2)
    a.bx(14)
    a.pool(("Pa", 0xE92D4010), ("Pb", 0xE8BD8010))      # push {r4, lr}; pop {r4, pc}: no function, they are loaded
    a.func("thumb pool", lambda x: x ^ big[1], thumb=True)
    a.t_ldr_lit(1, "P1")
    a.half(0x4048)                                      # eors r0, r1
    a.t_bx(14)
    a.pool(("P1", big[1]))
    a.func("arm calls", lambda x: x + k[0] + x & M)
    a.push([4, 14])
    a.dp("mov", 4, rm=0)
    a.b("arm leaf", link=True)
    a.dp("add", 0, 0, rm=4)
    a.pop([4, 15])
    a.func("thumb calls", lambda x: x + k[1] + k[2] & M, thumb=True)
    a.t_push([4], lr=True)
    a.t_bl("thumb leaf")
    a.t_addi(0, k[2])
    back(a, [4])
    # between the states: blx where there is one, else through a register
    a.func("arm calls thumb", lambda x: x + k[1] + 1 & M)
    a.push([4, 14])
    if arch >= 5:
        a.blx_imm("thumb leaf")
    else:
        a.ldr_lit(3, "P2")
        a.dp("mov", 14, rm=15)
        a.bx(3)
    a.dp("add", 0, 0, imm=1)
    a.pop([4, 14])
    a.bx(14)
    if arch < 5:
        a.pool(("P2", lambda L, pc: L["thumb leaf"] | 1))
    a.func("thumb calls arm", lambda x: x + k[0] + 2 & M, thumb=True)
    a.t_push([4], lr=True)
    a.t_bl("arm leaf", exchange=True) if arch >= 5 else a.t_bl("veneer")
    a.t_addi(0, 2)
    back(a, [4])
    a.func("veneer", lambda x: x + k[0] & M, thumb=True)
    a.t_bx(15)                                          # bx pc: into the ARM code after the nop
    a.on()
    a.half(0x46C0)
    a.func("veneer, its ARM part", lambda x: x + k[0] & M)
    a.b("arm leaf")
    a.func("through a pointer", lambda x: x + k[0] + k[3] & M)
    a.push([4, 14])
    a.ldr_lit(3, "P3")
    if arch >= 5:
        a.bx(3, link=True)
    else:
        a.dp("mov", 14, rm=15)
        a.bx(3)
    a.dp("add", 0, 0, imm=k[3])
    a.pop([4, 15])
    a.pool(("P3", lambda L, pc: L["arm leaf"]))
    a.func("ldr pc", lambda x: x + k[0] & M)
    a.word(0xE51FF004)                                  # ldr pc, [pc, #-4]
    a.pool(("P4", lambda L, pc: L["arm leaf"]))
    # a tail of two functions
    a.func("tail, one", lambda x: x + 1 + k[4] & M)
    a.dp("add", 0, 0, imm=1)
    a.b("TAIL")
    a.func("tail, two", lambda x: x + 2 + k[4] & M)
    a.dp("add", 0, 0, imm=2)
    a.b("TAIL")
    a.on("tail, one", "tail, two")
    a.label("TAIL")
    a.dp("add", 0, 0, imm=k[4])
    a.bx(14)
    a.func("a return in the middle", lambda x: 0 if x == 0 else k[5])
    a.dp("cmp", rn=0, imm=0)
    a.bx(14, cond=EQ)
    a.dp("mov", 0, imm=k[5])
    a.bx(14)
    a.func("two entries, the first", lambda x: x + k[6] + 3 & M)
    a.dp("add", 0, 0, imm=k[6])
    a.func("two entries, the second", lambda x: x + 3 & M)
    a.dp("add", 0, 0, imm=3)
    a.bx(14)
    # sum of 1..r0 by calling itself; even or odd by two that call each other
    a.func("recursive", lambda x: x * (x + 1) // 2, args=[0, 1, 2, 9])
    a.dp("cmp", rn=0, imm=0)
    a.bx(14, cond=EQ)
    a.push([4, 14])
    a.dp("mov", 4, rm=0)
    a.dp("sub", 0, 0, imm=1)
    a.b("recursive", link=True)
    a.dp("add", 0, 0, rm=4)
    a.pop([4, 15])
    for me, other, end in (("even", "odd", 1), ("odd", "even", 0)):
        a.func(me, lambda x, end=end: end if x % 2 == 0 else 1 - end, args=[0, 1, 6, 7])
        a.dp("cmp", rn=0, imm=0)
        a.dp("mov", 0, imm=end, cond=EQ)
        a.bx(14, cond=EQ)
        a.push([4, 14])
        a.dp("sub", 0, 0, imm=1)
        a.b(other, link=True)
        a.pop([4, 15])
    # it starts with a load that has a condition: what the core takes for no code (is_not_code), left to the interpreter
    a.func("starts with a condition", lambda x: x + k[7] & M, args=[1, 2])
    a.mem(True, 0, 13, 0, cond=EQ)                      # ldreq r0, [sp] (called with Z clear)
    a.dp("add", 0, 0, imm=k[7])
    a.bx(14)


def back(a, regs):
    """The end of a Thumb function that pushed regs and lr: pop {.., pc}; the ARMv4 cannot change state by it."""
    if a.arch >= 5:
        a.t_pop(regs, pc=True)
    else:
        a.t_pop(regs)
        a.t_pop([3])
        a.t_bx(3)


def long_bl(a, length=40):
    """A Thumb function that goes on, by a bl, in a tail of its own past two others; and one that calls, by the same
    instruction, a function of that size which takes its frame first."""
    k = a.rng.randrange(1, 200)

    def add(n):
        for _ in range(n):
            a.t_addi(0, 1)
    a.func("goes on by bl", lambda x: 1 if x == 0 else x + length + k & st.M32, thumb=True)
    a.t_push([4], lr=True)
    a.half(0xB082)                                      # sub sp, #8
    a.t_cmpi(0, 0)
    near = a.lab()
    a.t_b(near, cond=EQ)
    a.t_bl("LONG TAIL")
    a.label(near)
    a.t_movi(0, 1)
    a.half(0xB002)                                      # add sp, #8
    back(a, [4])
    a.func("calls by bl", lambda x: x + length + 1 & st.M32, thumb=True)
    a.t_push([4], lr=True)
    a.half(0xB082)
    a.t_bl("as long as the tail")
    a.t_addi(0, 1)
    a.half(0xB002)
    back(a, [4])
    a.func("as long as the tail", lambda x: x + length & st.M32, thumb=True)
    a.t_push([4], lr=True)
    a.half(0xB082)
    add(length)
    a.half(0xB002)
    back(a, [4])
    a.on("goes on by bl")
    a.label("LONG TAIL")
    add(length)
    a.t_addi(0, k)
    a.half(0xB002)
    back(a, [4])
    a.on()


def switches(a):
    """Every form of switch, each with few cases, one, and many; every case answers its own number."""
    def table(name, n, guard, jump, lo=0, **more):
        a.func(name, called=True, **(more or upto(n, lo)))
        d, c = a.lab("D"), [a.lab("C") for _ in range(n - lo + 1)]
        guard(d)
        a.word(jump)
        a.b(d)
        for x in c:
            a.b(x)
        a.cases(c, d)
    for n in (0, 1, 255):
        table("addls, 0 to %d" % n, n, lambda d: a.dp("cmp", rn=0, imm=n), 0x908FF100)
    for lo, n in ((5, 5), (10, 14), (200, 255)):
        def guard(d):
            a.dp("cmp", rn=0, imm=n)
            a.b(d, cond=HI)
            a.dp("sub", 1, 0, imm=lo, s=True)
        table("addpl, %d to %d" % (lo, n), n, guard, 0x508FF101, lo)
    for n in (0, 4, 255):
        def guard(d):
            a.dp("cmp", rn=0, imm=n)
            a.b(d, cond=GT)
            a.dp("cmp", rn=0, imm=0)
        table("addge, 0 to %d" % n, n, guard, 0xA08FF100)
    # the compare is of another register (r1, which is 0): the branches that lie there are its cases
    table("addls after another compare", 2, lambda d: a.dp("cmp", rn=1, imm=0), 0x908FF100, answers=lambda x: x, args=[0, 1, 2])

    # Thumb: halfwords, by add pc at both alignments, and in two steps
    for two in (False, True):
        for pad, n in ((0, 0), (1, 3), (0, 4), (1, 30), (0, 100)):
            name = "thumb %s, 0 to %d, at %d mod 4" % ("add, bx" if two else "add pc", n, 2 * pad)
            a.func(name, thumb=True, **upto(n))
            d, p, ok, c = a.lab("D"), a.lab("P"), a.lab("K"), [a.lab("C") for _ in range(n + 1)]
            for _ in range(pad):
                a.half(0x46C0)
            before = n == 3                             # a case that lies before the table: a negative offset
            if before:
                a.t_b(ok)
                a.label(c[3])
                a.say(3, True)
                a.label(ok)
            a.t_cmpi(0, n)
            if n == 100:                                # further than a conditional branch goes: bls ok; b default
                a.t_b(ok, cond=LS)
                a.t_b(d)
                a.label(ok)
            else:
                a.t_b(d, cond=HI)
            a.half(0x1800)                              # adds r0, r0, r0
            a.half(0x4478)                              # add r0, pc
            # ldrh r0, [r0, #4] alone (offsets from 0 up); or #6, #8 and its sign: lsls r0, r0, #16; asrs r0, r0, #16
            for h in (0x8880,) if two and not before else (0x8900 if two else 0x88C0, 0x0400, 0x1400):
                a.half(h)
            a.label(p)
            for h in (0x4478, 0x4700) if two else (0x4487,):    # add r0, pc; bx r0; or add pc, r0
                a.half(h)
            a.code = False
            for x in c:
                a.half(lambda L, pc, x=x, p=p, two=two: (L[x] - L[p] - 4) + two)
            a.code = True
            for i, x in enumerate(c[:3] if before else c):
                a.label(x)
                a.say(i, True)
            a.label(d)
            a.say(NONE, True)
    # ARM: halfwords
    for n in (0, 5, 200):
        a.func("ldrh, 0 to %d" % n, **upto(n))
        d, p, c = a.lab("D"), a.lab("P"), [a.lab("C") for _ in range(n + 1)]
        a.dp("cmp", rn=0, imm=n)
        a.b(d, cond=HI)
        a.word(0xE08F1080)                              # add r1, pc, r0, lsl #1
        a.word(0xE1D110B4)                              # ldrh r1, [r1, #4]
        a.label(p)
        a.word(0xE08FF001)                              # add pc, pc, r1
        a.code = False
        for x in c:
            a.half(lambda L, pc, x=x, p=p: L[x] - L[p] - 8)
        a.align(4)
        a.code = True
        a.cases(c, d)
    # words: offsets from their own address, all or with holes (which no call asks for)
    for name, slots in (("offsets, one", [0]), ("offsets, four", [0, 1, 2, 3]), ("offsets, holes", [0, None, None, None, 1])):
        a.func(name, lambda x, slots=slots: slots[x], args=[k for k, s in enumerate(slots) if s is not None])
        t, c = a.lab("T"), [a.lab("C") for s in slots if s is not None]
        a.word(0xE28F3004)                              # add r3, pc, #4
        a.word(0xE7932100)                              # ldr r2, [r3, r0, lsl #2]
        a.word(0xE082F003)                              # add pc, r2, r3
        a.code = False
        a.label(t)
        for s in slots:
            a.word(0 if s is None else lambda L, pc, s=s, t=t, c=c: L[c[s]] - L[t])
        a.code = True
        a.cases(c, None)
    # into unrolled code: r1 is 0, then 1 is added to it as often as steps are left
    for name, jump, each in (("unrolled by 2", 0xE08FF180, 2), ("unrolled by 4", 0xE08FF200, 4)):
        a.func(name, lambda x, each=each: (3 - x) * each, args=[0, 1, 3])
        a.dp("mov", 1, imm=0)
        a.word(jump)                                    # add pc, pc, r0, lsl #3 (#4)
        me = a.whose
        a.on()
        a.word(0xE1A00000)                              # (never run)
        a.on(*me)
        for _ in range(3 * each):
            a.dp("add", 1, 1, imm=1)
        a.dp("mov", 0, rm=1)
        a.bx(14)
    a.func("unrolled, counted below 0", lambda x: x, args=[0, 1, 3])
    a.dp("mov", 1, imm=0)
    a.dp("mov", 2, rm=0, shift="lsl", amount=2)
    a.dp("sub", 2, 2, imm=12, s=True)
    a.word(0xE04FF002)                                  # sub pc, pc, r2
    a.on()
    a.word(0xE1A00000)
    a.on("unrolled, counted below 0")
    for _ in range(3):
        a.dp("add", 1, 1, imm=1)
    a.dp("mov", 0, rm=1)
    a.bx(14)
    a.func("blocks of four", lambda x: (8 - x) % 8 // 4, args=[4, 8, 12, 16])
    top = a.lab()
    a.label(top)
    a.dp("sub", 0, 0, imm=8, s=True)
    a.b(top, cond=GT)
    a.word(0xE04FF100)                                  # sub pc, pc, r0, lsl #2: r0 is 0 or -4
    a.on()
    a.word(0xE1A00000)
    a.on("blocks of four")
    for n in (0, 1):
        a.dp("mov", 0, imm=n)
        a.word(0xE1A00000)
        a.word(0xE1A00000)
        a.bx(14)
    a.func("unrolled, its address kept", lambda x: x, args=[0, 1, 4])
    a.dp("mov", 1, imm=0)
    a.dp("mov", 12, rm=15)
    end = a.lab()
    a.b(end)
    for _ in range(4):
        a.dp("add", 1, 1, imm=1)
    a.label(end)
    a.dp("cmp", rn=0, imm=0)
    a.dp("mov", 0, rm=1, cond=EQ)
    a.bx(14, cond=EQ)
    a.dp("rsb", 3, 0, imm=4)
    a.dp("mov", 0, imm=0)
    a.word(0xE08CF103)                                  # add pc, r12, r3, lsl #2
    a.on()


def data(a):
    """What only a pointer leads to, and what looks like code or a pointer and is neither."""
    k = [a.rng.randrange(1, 256) for _ in range(3)]
    a.func("by a pointer, with a frame", lambda x: x + k[0] & st.M32, called=False)
    a.push([4, 14])
    a.dp("add", 0, 0, imm=k[0])
    a.pop([4, 15])
    a.func("by a table, no frame", lambda x: x + k[2] & st.M32, called=False)
    a.dp("add", 0, 0, imm=k[2])
    a.bx(14)
    a.func("by a pointer, thumb", lambda x: x + k[1] & st.M32, thumb=True, called=False)
    a.t_push([4], lr=True)
    a.t_addi(0, k[1])
    back(a, [4])
    a.on()
    a.align(4)
    for f in ("arm leaf", "by a pointer, with a frame", "by a table, no frame", "by a pointer, thumb"):
        a.word(lambda L, pc, f=f: L[f] | a.funcs[f]["key"] & 1)
    a.funcs["(data)"] = {"key": None, "code": [], "data": []}
    a.on("(data)", code=False)
    a.word(0)
    a.word(lambda L, pc: L["arm calls"] + 4)            # into the middle of a function
    a.word(lambda L, pc: L["P0"])                       # at a literal
    a.word(0xE92D4010)                                  # a prologue, then no instruction
    a.word(0xFFFFFFFF)
    a.word(lambda L, pc: a.base + 2)                    # not at a word
    for _ in range(5):
        a.word(a.rng.randrange(0x1000))


def program(cpu, seed, base):
    """(the bytes, the functions noted, the start's place among them)"""
    a = Map(base, cpu, seed)
    a.func("start", None)
    calls = a.lab()
    a.push([4, 14])
    a.b(calls)                                          # (the calls come last, when all names are known)
    parts = [plain, long_bl, switches, data]
    for p in parts:
        p(a)
    a.on("start")
    a.label(calls)
    names = [n for n, f in a.funcs.items() if f.get("called") and n != "start"]
    a.rng.shuffle(names)
    for n in names:
        thumb = a.funcs[n]["key"] & 1
        if not thumb:
            a.b(n, link=True)
        elif a.arch >= 5:
            a.blx_imm(n)
        else:
            name = a.lab("P")
            a.ldr_lit(3, name)
            a.dp("mov", 14, rm=15)
            a.bx(3)
            over = a.lab()
            a.b(over)
            a.pool((name, lambda L, pc, n=n: L[n] | 1))
            a.label(over)
    a.pop([4, 15])
    a.on("(data)", code=False)
    for _ in range(2):
        a.word(a.rng.randrange(0x1000))
    return a.assemble(), a.funcs


def recompiled(core, d, name, path, base, cpu, *options):
    out = os.path.join(d, name)
    subprocess.run([core, "recompile", "FUZZ%d=%s@%X:%d" % (cpu, path, base, cpu), "--out", out, *options], check=True, stdout=subprocess.DEVNULL)
    return out


def found(folder, base):
    """{key: [[lo, hi], ...]} of a table, as offsets; built with --read-literals, the ranges are of the code alone."""
    with open(os.path.join(folder, next(x for x in os.listdir(folder) if x.endswith("_table.cpp")))) as f:
        text = f.read()

    def numbers(what):
        body = re.search(r"%s\[\] = \{(.*?)\};" % what, text, re.S)[1]
        return [int(x, 0) for x in re.findall(r"(?<!\w)(0x[0-9A-F]+|\d+)u?\b", body)]
    keys = [int(x, 16) for x in re.findall(r"\{0x([0-9A-F]+)u, [ft]_", text)]
    first, r = numbers("first"), numbers("ranges")
    ranges = [[r[2 * k] - base, r[2 * k] + r[2 * k + 1] - base] for k in range(len(r) // 2 - 1)]
    return {k - base: ranges[first[i]:first[i + 1]] for i, k in enumerate(keys)}


def noted(funcs, base):
    return ({f["key"] - base: (n, merged([[lo - base, hi - base] for lo, hi in f["code"]])) for n, f in funcs.items() if f["key"] is not None},
            [(n, lo - base, hi - base) for n, f in funcs.items() for lo, hi in f["data"]])


def merged(spans):
    out = []
    for lo, hi in sorted(spans):
        if out and out[-1][1] == lo:
            out[-1][1] = hi
        else:
            out.append([lo, hi])
    return out


def compare(want, data, got):
    """What of the map found is not as noted: [(the kind, the function's place, what)]."""
    out = []
    show = lambda s: " ".join("%X-%X" % (lo, hi) for lo, hi in s)     # noqa: E731
    if not want:
        return [("empty", None, "no function is noted")]
    for key in sorted(set(got) - set(want)):
        inside = [n for n, code in want.values() if any(lo <= key & ~1 < hi for lo, hi in code)]
        out.append(("cut in two", key, "%s at %X" % (inside[0], key)) if inside else ("one too many", key, "%X (%s)" % (key, show(got[key]))))
    for key in sorted(set(want) - set(got)):
        out.append(("missing", key, "%s at %X (%s)" % (want[key][0], key, show(want[key][1]))))
    for key in sorted(set(want) & set(got)):
        if want[key][1] != got[key]:
            out.append(("other code", key, "%s at %X: %s, and not %s" % (want[key][0], key, show(got[key]), show(want[key][1]))))
    for key, code in sorted(got.items()):
        for n, lo, hi in data:
            if any(lo < b and a < hi for a, b in code):
                out.append(("data taken for code", key, "%X-%X of %s, in %X" % (lo, hi, n, key)))
    return out


def vectors(cpu, code, funcs, base, path, out):
    """armemu's vectors for every function; what it answers must be the number noted. (the calls, what is wrong)"""
    mem = st.new_memory(cpu, [(code, base)])
    mem.code = [(base, base + len(code))]
    lines = ["cpu %d" % cpu, "image %08X %s" % (base, path), "module FUZZ%d" % cpu]
    wrong, calls = [], 0
    rng = random.Random(cpu)
    for name, f in funcs.items():
        if f["key"] is None or f["answers"] is None:
            continue
        states = []
        for x in f["args"]:
            s = [rng.getrandbits(32) for _ in range(13)] + [st.STACK_TOP, st.SENTINEL, 0x1F]
            s[0], s[1] = x, 0
            states.append(s)
        ls, n = st.record(mem, cpu, f["key"], name, states, {})
        lines += ls
        calls += n
        if n != len(states):
            wrong.append("%s: %d of %d calls end in armemu" % (name, n, len(states)))
        for v in ls[1:-1]:
            w = [int(x, 16) for x in v.split()[1:]]
            if w[16] != f["answers"](w[0]) or w[16 + 13] != w[13] or w[16 + 4:16 + 12] != w[4:12]:
                wrong.append("%s(%X): %X in armemu, not %X, or a register the caller keeps" % (name, w[0], w[16], f["answers"](w[0])))
    with open(out, "w", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return calls, wrong


def files(folder):
    out = {}
    for x in sorted(os.listdir(folder)):
        with open(os.path.join(folder, x), "rb") as f:
            out[x] = re.sub(rb", [\d.]+ s\n", b"\n", f.read(), count=1) if x == "report.txt" else f.read()      # (but the time it took)
    return out


class Count:
    def __init__(self):
        self.run = self.failed = self.skipped = 0

    def __call__(self, what, wrong):
        """One case: the things wrong with it."""
        self.run += 1
        self.failed += bool(wrong)
        for x in wrong:
            print("  %s: %s" % (what, x))
        return not wrong

    def known(self, what, still, why):
        self.skipped += 1
        if still:
            print("  known, not counted as right: %s: %s" % (what, why))
        else:
            self(what, ["it is right now, or wrong in another way than the known one (%s)" % why])


def link(runner, d, folder):
    objs = [runner.obj(os.path.join(folder, f), "-O1", d) for f in sorted(os.listdir(folder)) if f.endswith(".cpp")]
    exe = os.path.join(d, "selftest")
    subprocess.run(["g++", *objs, *runner.runtime, "-o", exe], check=True)
    return exe


def one(cpu, seed, runner, d, count):
    os.makedirs(d, exist_ok=True)
    name = "ARM%d" % cpu
    code, funcs = program(cpu, seed, BASE)
    path = os.path.join(d, "program.bin")
    with open(path, "wb") as f:
        f.write(code)
    count(name + ", the program made twice", [] if (code, noted(funcs, BASE)) == (lambda p: (p[0], noted(p[1], BASE)))(program(cpu, seed, BASE)) else ["not the same"])
    want, data = noted(funcs, BASE)
    # the map
    alone = recompiled(runner.core, d, "code alone", path, BASE, cpu, "--read-literals", "--jobs", "1")
    got = found(alone, BASE)
    wrong = compare(want, data, got)
    kinds = ("one too many", "missing", "cut in two", "other code", "data taken for code")
    print("%s, seed %d: %d functions noted, %d found; %s" % (name, seed, len(want), len(got), ", ".join("%d %s" % (sum(k == w[0] for w in wrong), k) for k in kinds)))
    said = lambda ws: ["%s: %s" % (k, text) for k, _, text in ws]     # noqa: E731
    for key in want:
        count(name + ", the map", said(w for w in wrong if w[1] == key))
    count(name + ", the rest of the map", said(w for w in wrong if w[1] not in want))
    # the check itself: maps that are wrong
    some = next(k for k, (n, _) in want.items() if n == "thumb calls")
    less = {k: v for k, v in want.items() if k != some}
    more = {**want, 0x7FFF0: ("nobody's", [[0x7FFF0, 0x7FFF8]])}
    cut = {**got, **{c[1][0] | 1: [c[1]] for n, c in want.values() if n == "goes on by bl"}}
    for what, w, g, kind in (("one left out", less, got, "one too many"), ("one made up", more, got, "missing"), ("none", {}, got, "empty"),
                             ("nothing found", want, {}, "missing"), ("a tail found as a function", want, cut, "cut in two"),
                             ("data found as code", want, {**got, data[0][1]: [[data[0][1], data[0][2]]]}, "data taken for code")):
        count("%s, a wrong map (%s)" % (name, what), [] if kind in [x[0] for x in compare(w, data, g)] else ["nothing says so"])
    # the same with any number of threads, and at another address
    folders = [recompiled(runner.core, d, "jobs %s" % j, path, BASE, cpu, "--jobs", j, "--per-file", "200") for j in ("1", "3", "16")]
    count(name + ", --jobs 1, 3 and 16", [] if len(files(folders[0])) > 5 and files(folders[0]) == files(folders[1]) == files(folders[2]) else ["the files differ, or are few"])
    moved, there = program(cpu, seed, ELSEWHERE)
    with open(os.path.join(d, "moved.bin"), "wb") as f:
        f.write(moved)
    again = found(recompiled(runner.core, d, "moved", os.path.join(d, "moved.bin"), ELSEWHERE, cpu, "--read-literals"), ELSEWHERE)
    count(name + ", at another address", [] if moved != code and again == got and noted(there, ELSEWHERE) == (want, data) else ["another map"])
    # the answers
    txt = os.path.join(d, "calls.txt")
    calls, wrong = vectors(cpu, code, funcs, BASE, path, txt)
    count(name + ", the numbers in armemu", wrong if calls else ["no call"])
    with open(os.path.join(folders[0], "report.txt")) as f:
        inter = sorted(int(x, 16) - BASE for x in re.findall(r": ([0-9A-F]{8}) left to the interpreter", f.read()))
    names = [want.get(k, ("%X" % k,))[0] for k in inter]
    count(name + ", left to the interpreter", [] if names == ["starts with a condition"] else ["%s" % names])
    exe = link(runner, d, folders[0])
    for way in ("recompiled", "interpreted"):
        r = subprocess.run([exe, *(["--interp"] if way == "interpreted" else []), txt], capture_output=True, text=True)
        n = re.search(r": (\d+) functions, (\d+) vectors, (\d+) failures$", r.stdout, re.M)
        bad = [x for x in (r.stdout + r.stderr).splitlines() if x.startswith(("FAIL", "ndskit:", "  during"))]
        ran = int(n[2]) if n else 0
        ok = r.returncode == 0 and ran == calls
        all_ran = ran
        if way == "recompiled":                         # (what the interpreter ran is no proof of recompiled code)
            ran -= sum(len(funcs[n]["args"]) for n in names if n in funcs)
        count.run += max(ran - 1, 0)
        count.failed += max((int(n[3]) if n else 1) - 1, 0)
        count("%s, %s" % (name, way), [] if ok else bad or ["exit code %d, %d calls of %d" % (r.returncode, all_ran, calls)])
        print("%s, %s: %d calls of %d functions%s" % (name, way, ran, int(n[1]) - (len(inter) if way == "recompiled" else 0) if n else 0,
                                                      "; %d calls of %d more left to the interpreter" % (all_ran - ran, len(inter)) if way == "recompiled" else ""))


def known(cpu, runner, d, count):
    """The programs of KNOWN and FAR, each alone: still wrong, or put right and not told."""
    os.makedirs(d, exist_ok=True)

    def alone(fill, what):
        a = Map(BASE, cpu, 1)
        a.func("start", None)
        fill(a)
        code, path = a.assemble(), os.path.join(d, what + ".bin")
        with open(path, "wb") as f:
            f.write(code)
        return code, a.funcs, path, recompiled(runner.core, d, what, path, BASE, cpu, "--read-literals")

    def two_words(a):
        a.bx(14)
        a.funcs["(data)"] = {"key": None, "code": [], "data": []}
        a.on("(data)", code=False)
        a.word(0xE92D4010)
        a.word(0xE8BD8010)
    what = "data that is a whole function"
    _, funcs, _, folder = alone(two_words, "data")
    count.known("ARM%d, %s" % (cpu, what), compare(*noted(funcs, BASE), found(folder, BASE)) == [("one too many", 4, "4 (4-C)"), ("data taken for code", 4, "4-C of (data), in 4")], KNOWN[what])

    def small(a):
        a.push([14])
        a.b("known", link=True)
        a.b(a.lab("E"))
        end = "E_%d" % a.n
        a.func("thumb", None, thumb=True)
        a.t_movi(0, 1)
        a.t_bx(14)
        a.func("small", None)
        a.dp("add", 0, 0, imm=7)
        a.bx(14)
        a.func("known", None)
        a.bx(14)
        a.on("start")
        a.label(end)
        a.ldr_lit(3, "P")
        a.dp("mov", 14, rm=15)
        a.bx(3)
        a.pop([15])
        a.pool(("P", lambda L, pc: L["thumb"] | 1))
        a.funcs["(data)"] = {"key": None, "code": [], "data": []}
        a.on("(data)", code=False)
        a.word(0)
        a.word(lambda L, pc: L["known"])
        a.word(lambda L, pc: L["small"])
    what = "a table's small function after Thumb code"
    _, funcs, _, folder = alone(small, "small")
    wrong = [w[0] for w in compare(*noted(funcs, BASE), found(folder, BASE))]
    count.known("ARM%d, %s" % (cpu, what), wrong == ["missing"], KNOWN[what])

    # the tail of long_bl, within what after_bl looks at and past it
    for length in (2000, 2060):
        def fill(a):
            a.push([4, 14])
            a.ldr_lit(3, "P")
            a.dp("mov", 14, rm=15)
            a.bx(3)
            a.pop([4, 15])
            a.pool(("P", lambda L, pc: L["goes on by bl"] | 1))
            long_bl(a, length)
        code, funcs, path, folder = alone(fill, "tail %d" % length)
        for f in ("calls by bl", "as long as the tail"):  # (nobody calls them here)
            del funcs[f]
        wrong = compare(*noted(funcs, BASE), found(folder, BASE))
        txt = os.path.join(d, "tail %d.txt" % length)
        calls, bad = vectors(cpu, code, funcs, BASE, path, txt)
        sub = os.path.join(d, "o%d" % length)
        os.makedirs(sub, exist_ok=True)
        exe = link(runner, sub, folder)
        said = [subprocess.run([exe, *way, txt], capture_output=True, text=True) for way in ([], ["--interp"])]
        ran = ["1 functions, %d vectors, 0 failures" % calls in r.stdout for r in said]
        if length == 2000:
            count("ARM%d, a tail of %d instructions" % (cpu, length), ["%s: %s" % w[::2] for w in wrong] + bad + ([] if all(ran) else [x.stdout + x.stderr for x in said]))
        else:
            count("ARM%d, a tail of %d instructions, interpreted" % (cpu, length), bad + ([] if ran[1] else [said[1].stdout + said[1].stderr]))
            cut, end, last = (0x105D, 0x2A, 0x207A) if cpu == 9 else (0x1069, 0x2E, 0x208A)
            as_known = wrong == [("cut in two", cut, "goes on by bl at %X" % cut), ("other code", 0x19, "goes on by bl at 19: 18-%X, and not 18-%X %X-%X" % (end, end, cut - 1, last))] \
                and said[0].returncode == 1 and re.fullmatch(r"ndskit: returned to FFFFFFF0, expected 02000025\s+during [^\n]*: goes on by bl, vector 2", (said[0].stdout + said[0].stderr).strip()) is not None
            count.known("ARM%d, a long tail" % cpu, as_known, FAR)
            print("    " + " ".join((said[0].stdout + said[0].stderr).split("\n")[:2]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out")
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-functions-"))
    runner, count = fuzz.Runner(out), Count()
    for cpu in (9, 7):
        one(cpu, a.seed, runner, os.path.join(out, "arm%d" % cpu), count)
        known(cpu, runner, os.path.join(out, "known%d" % cpu), count)
    print("cases: %d run, %d failed, %d skipped (functions, calls, whole maps; known differences)" % (count.run, count.failed, count.skipped))
    print("the functions found are %sthose the program has" % ("not " if count.failed else ""))
    sys.exit(count.failed != 0)


if __name__ == "__main__":
    main()
