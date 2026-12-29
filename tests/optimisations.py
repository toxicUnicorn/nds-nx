"""Each of the core's optimisations on small programs made for it: where it acts, and where it must not.

    python tests/optimisations.py [--out DIR]

Needs g++ and core/bin/nds-core (Linux or WSL). `fold` makes a literal a constant, `flags` leaves out flags nobody reads,
`calls` goes straight to a function that is known, `blocks` moves the words of ldm and stm at once (core/src/ir.rs, Opts).
A case is a function, calls of it (some with the code written over in between) and what each must leave, written down
here from the ARM ARM and GBATEK. It says whether its optimisation acts on it: then the C++ with that one off must be
another; else the same. Each runs on the CPUs it is for with every set of them off (32), and must leave what is written down, by
armemu too. Then the options of the recompiler themselves, and what makes a matrix of tests/fuzz.py no proof.

A case that fails is written to DIR/<case>.json: python tests/fuzz.py --minimise makes it small and keeps it."""
import argparse
import concurrent.futures
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
import fuzz                                             # noqa: E402
from ndskit.recomp import selftest as st                # noqa: E402

BASE, BLOB = fuzz.BASE, st.BLOB
NONE, EQ, NE = 0xFFFFFFFF, 0, 1
N, Z, C, V = 8, 4, 2, 1                                 # the flags, as the CPSR's top four bits
END = 0x023FFFF8                                        # two words before main RAM begins again
START = (0xE12FFF1E, 0x11223344)                        # the program's first words: bx lr, and a number
CASES = []


def case(name, opt, acts, cpus=(9, 7)):
    """The next function writes the case: it takes an Asm, and returns its calls: ({registers}, {what they must be}) or
    (an address or label, words written there). acts: the optimisation does something to it (None: not asked)."""
    def keep(f):
        CASES.append((name, opt, acts, cpus, f))
        return f
    return keep


def call(want, **regs):
    return regs, want


# ---- flags ------------------------------------------------------------------------------------------
@case("the carry an adc reads", "flags", True)
def _(a):
    a.dp("add", 0, 0, rm=1, s=True)
    a.dp("mov", 5, imm=0)
    a.dp("adc", 2, 3, rm=4)
    a.dp("cmp", rn=5, imm=0)
    a.bx(14)
    return [call({"r0": 0, "r2": 1, "f": Z | C}, r0=NONE, r1=1, r3=0, r4=0), call({"r0": 2, "r2": 0, "f": Z | C}, r0=1, r1=1, r3=0, r4=0)]


@case("flags set again before anybody reads them", "flags", True)
def _(a):
    a.dp("add", 0, 0, rm=1, s=True)
    a.dp("add", 2, 3, rm=4, s=True)
    a.bx(14)
    return [call({"r0": 0, "r2": 0x80000000, "f": N | V}, r0=NONE, r1=1, r3=0x7FFFFFFF, r4=1),
            call({"r0": 2, "r2": 0, "f": Z | C}, r0=1, r1=1, r3=NONE, r4=1)]


@case("a flag one of two paths reads", "flags", True)
def _(a):
    a.dp("add", 0, 0, rm=1, s=True)
    a.b("reads", cond=EQ)
    a.dp("cmp", rn=5, imm=0)
    a.bx(14)
    a.label("reads")
    a.dp("adc", 2, 3, rm=4)
    a.dp("cmp", rn=5, imm=0)
    a.bx(14)
    return [call({"r2": 8, "f": Z | C}, r0=NONE, r1=1, r2=9, r3=3, r4=4, r5=0), call({"r2": 7, "f": Z | C}, r0=0, r1=0, r2=9, r3=3, r4=4, r5=0),
            call({"r2": 9, "f": Z | C}, r0=1, r1=1, r2=9, r3=3, r4=4, r5=0)]


@case("a carry the loop's next turn reads", "flags", True)
def _(a):
    # C0000000 three times over: 80000000 with a carry, 40000000 with one, 0 with one that no turn reads
    a.label("turn")
    a.dp("adc", 2, 2, imm=0)
    a.dp("add", 0, 0, rm=1, s=True)
    a.b("turn", cond=NE)
    a.dp("cmp", rn=5, imm=0)
    a.bx(14)
    return [call({"r0": 0, "r2": 2, "f": Z | C}, r0=0xC0000000, r1=0xC0000000, r2=0, r5=0, f=0),
            call({"r0": 0, "r2": 3, "f": Z | C}, r0=0xC0000000, r1=0xC0000000, r2=0, r5=0, f=C)]


@case("an addseq that may not run", "flags", False)
def _(a):
    a.dp("add", 0, 0, rm=1, s=True)
    a.dp("add", 2, 2, imm=1, s=True, cond=EQ)
    a.bx(14)
    return [call({"r0": 0x80000000, "r2": 5, "f": N | V}, r0=1, r1=0x7FFFFFFF, r2=5), call({"r0": 0, "r2": 6, "f": 0}, r0=NONE, r1=1, r2=5)]


@case("flags a function that is called reads", "flags", False)
def _(a):
    a.push([14])
    a.dp("add", 0, 0, rm=1, s=True)
    a.b("tells", link=True)
    a.pop([14])
    a.bx(14)
    a.label("tells")
    a.mrs(2)
    a.bx(14)
    return [call({"r2": 0x6000001F, "f": Z | C}, r0=NONE, r1=1), call({"r2": 0x9000001F, "f": N | V}, r0=1, r1=0x7FFFFFFF)]


@case("Thumb: the carry past a movs", "flags", True)
def thumb_carry(a):
    a.half(0x1840)                                      # adds r0, r0, r1
    a.t_movi(5, 0)                                      # (sets N and Z only)
    a.half(0x415A)                                      # adcs r2, r3
    a.t_bx(14)
    return [call({"r2": 8, "f": 0}, r0=NONE, r1=1, r2=3, r3=4), call({"r2": 7, "f": 0}, r0=1, r1=1, r2=3, r3=4)]


# ---- fold -------------------------------------------------------------------------------------------
def signed(op, word, value):
    def body(a):
        a.word(op)
        a.bx(14)
        a.word(word)
        return [call({"r0": value})]
    return body


case("ldrsb of 80", "fold", True)(signed(0xE1DF00D0, 0x80, 0xFFFFFF80))
case("ldrsh of 8000", "fold", True)(signed(0xE1DF00F0, 0x8000, 0xFFFF8000))
case("ldrh of 8000", "fold", True)(signed(0xE1DF00B0, 0xFFFF8000, 0x8000))
# GBATEK: a word read across its alignment is rotated, 8 bits for each byte
case("ldr across a word", "fold", False)(signed(0xE59F0001, 0x44332211, 0x11443322))


@case("a literal written just before it is read", "fold", True)
def _(a):
    a.mem(False, 1, 2)
    a.ldr_lit(0, "written")
    a.bx(14)
    a.label("written")
    a.word(7)
    return [call({"r0": 7}, r1=42, r2=BLOB), call({"r0": 42}, r1=42, r2="written"), call({"r0": 42}, r1=43, r2=BLOB), ("written", [7]), call({"r0": 7}, r1=1, r2=BLOB)]


@case("a literal written further on in its loop", "fold", True)
def _(a):
    a.label("top")
    a.ldr_lit(0, "looped")
    a.mem(False, 1, 2)
    a.dp("sub", 3, 3, imm=1, s=True)
    a.b("top", cond=NE)
    a.bx(14)
    a.label("looped")
    a.word(7)
    return [call({"r0": 7}, r1=42, r2="looped", r3=1), ("looped", [7]), call({"r0": 42}, r1=42, r2="looped", r3=2)]


@case("a literal a function that is called writes", "fold", True)
def _(a):
    a.push([14])
    a.b("writes", link=True)
    a.ldr_lit(0, "called")
    a.pop([14])
    a.bx(14)
    a.label("called")
    a.word(7)
    a.label("writes")
    a.mem(False, 1, 2)
    a.bx(14)
    return [call({"r0": 7}, r1=42, r2=BLOB), call({"r0": 42}, r1=42, r2="called")]


@case("a literal written between two calls", "fold", True)
def _(a):
    a.ldr_lit(0, "between")
    a.bx(14)
    a.label("between")
    a.word(7)
    return [call({"r0": 7}), ("between", [0x12345678]), call({"r0": 0x12345678}), ("between", [7]), call({"r0": 7})]


@case("a literal the program holds the address of", "fold", False)
def _(a):
    a.ldr_lit(0, "pointed")
    a.bx(14)
    a.label("pointed")
    a.word(7)
    a.label("SEED points")                              # (SEED: a function of its own)  ldr r0, =pointed
    a.ldr_lit(0, "pointer")
    a.bx(14)
    a.label("pointer")
    a.word(lambda L, pc: L["pointed"])
    return [call({"r0": 7}), ("pointed", [8]), call({"r0": 8})]


# ---- calls ------------------------------------------------------------------------------------------
def answers(n):
    return 0xE3A00000 | n                               # mov r0, #n


def callee(a, name):
    a.label(name)
    a.word(answers(1))
    a.bx(14)
    return [call({"r0": 1}), (name, [answers(2)]), call({"r0": 2}), (name, [answers(1)]), call({"r0": 1})]


@case("a function that is called written over", "calls", True)
def _(a):
    a.push([14])
    a.b("one", link=True)
    a.pop([14])
    a.bx(14)
    return callee(a, "one")


@case("a function that is jumped to written over", "calls", True)
def _(a):
    a.push([14])
    a.b("SHOW jumps", link=True)                        # (SHOW: the function whose code is compared)
    a.pop([14])
    a.bx(14)
    a.label("SHOW jumps")
    a.b("SEED two")
    return callee(a, "SEED two")


@case("a function called through its pointer written over", "calls", True)
def _(a):
    a.push([14])
    a.ldr_lit(3, "to three")
    a.dp("mov", 14, rm=15)
    a.bx(3)
    a.pop([14])
    a.bx(14)
    a.label("to three")
    a.word(lambda L, pc: L["three"])
    return callee(a, "three")


@case("a call to where a register says", "calls", False)
def _(a):
    a.push([14])
    a.dp("mov", 14, rm=15)
    a.bx(3)
    a.pop([14])
    a.bx(14)
    a.label("SEED four")
    return [(dict(c[0], r3="SEED four"), c[1]) if isinstance(c[0], dict) else c for c in callee(a, "four")]


# ---- blocks -----------------------------------------------------------------------------------------
@case("one word", "blocks", False)
def _(a):
    a.ldm(False, 1, [2])
    a.ldm(True, 1, [3])
    a.bx(14)
    return [call({"r1": BLOB + 0x40, "r3": 77}, r1=BLOB + 0x40, r2=77)]


@case("two words", "blocks", True)
def _(a):
    a.ldm(False, 1, [2, 3], wb=True)
    a.ldm(True, 1, [4, 5], mode="db")
    a.bx(14)
    return [call({"r1": BLOB + 0x48, "r4": 77, "r5": 78}, r1=BLOB + 0x40, r2=77, r3=78)]


@case("eight words", "blocks", True)
def _(a):
    a.ldm(False, 12, range(8), mode="ib")               # at + 4 to at + 32
    a.mem(True, 12, 12, 32)
    a.ldm(True, 13, range(4, 12))                       # (sp: at + 4)
    a.bx(14)
    return [call({"r12": 107, **{"r%d" % (4 + k): 100 + k for k in range(8)}}, r12=BLOB + 0x80, r13=BLOB + 0x84, **{"r%d" % k: 100 + k for k in range(8)})]


@case("a base between two words", "blocks", True)
def _(a):
    # (ARM ARM: ldm and stm leave the address's two lowest bits out, and do not rotate; the base keeps them)
    a.ldm(False, 1, [2, 3])
    a.ldm(True, 1, [4, 5], wb=True)
    a.bx(14)
    return [call({"r1": BLOB + 0x4A, "r4": 77, "r5": 78}, r1=BLOB + 0x42, r2=77, r3=78)]


@case("push, pop and return", "blocks", True, (9,))
def _(a):
    a.push([4, 5, 14])
    a.dp("mov", 4, imm=1)
    a.dp("mov", 5, imm=2)
    a.dp("add", 0, 4, rm=5)
    a.pop([4, 5, 15])
    return [call({"r0": 3, "r4": 44, "r5": 55, "r13": st.STACK_TOP}, r4=44, r5=55)]


@case("four words past the end of main RAM", "blocks", True)
def _(a):
    a.ldm(True, 1, [2, 3, 4, 5])
    a.bx(14)
    return [(END, [0xAAAA0001, 0xAAAA0002]), call({"r2": 0xAAAA0001, "r3": 0xAAAA0002, "r4": START[0], "r5": START[1]}, r1=END)]


@case("four words stored past the end of main RAM", "blocks", True)
def _(a):
    a.ldm(False, 1, [2, 3, 4, 5], wb=True)
    a.mem(True, 6, 6)
    a.mem(True, 7, 7, 4)
    a.bx(14)
    return [call({"r1": END + 16, "r6": 13, "r7": 14}, r1=END, r2=11, r3=12, r4=13, r5=14, r6=BASE, r7=BASE), (BASE, START)]


# The base in its own list, with writeback (GBATEK, "Strange Effects on Invalid Rlist's"): ldm: the ARM7 never writes back,
# the ARM9 when the base is the only register or not the last; stm: the ARM7 stores the new base unless it is the first,
# the ARM9 always the old one
def listed(regs, acts, want9, want7):
    def body(cpu):
        def f(a):
            a.ldm(True, 1, regs, wb=True)
            a.bx(14)
            at = BLOB + 0x200
            return [(at, [0x1111, 0x2222]), call({k: at + v if v < 16 else v for k, v in (want9 if cpu == 9 else want7).items()}, r1=at)]
        return f
    for cpu in (9, 7):
        case("ldmia r1!, {%s}" % ", ".join("r%d" % r for r in regs), "blocks", acts, (cpu,))(body(cpu))


listed([1, 2], True, {"r1": 8, "r2": 0x2222}, {"r1": 0x1111, "r2": 0x2222})
listed([0, 1], True, {"r0": 0x1111, "r1": 0x2222}, {"r0": 0x1111, "r1": 0x2222})
listed([1], False, {"r1": 4}, {"r1": 0x1111})


def stored(regs, new):
    def body(cpu):
        def f(a):
            a.ldm(False, 1, regs, wb=True)
            a.mem(True, 5, 6, 4 * regs.index(1))
            a.bx(14)
            at = BLOB + 0x240
            return [call({"r1": at + 8, "r5": at + 8 if new and cpu == 7 else at}, r1=at, r6=at)]
        return f
    for cpu in (9, 7):
        case("stmia r1!, {%s}" % ", ".join("r%d" % r for r in regs), "blocks", True, (cpu,))(body(cpu))


stored([0, 1], True)
stored([1, 2], False)


# ---- regs -------------------------------------------------------------------------------------------
@case("a sum over a loop with a safe point", "regs", True, (9,))
def _(a):
    a.label("again")
    a.dp("add", 0, 0, rm=1)
    a.dp("sub", 2, 2, imm=1, s=True)
    a.b("again", cond=NE)
    a.bx(14)
    return [call({"r0": 15, "r1": 3, "r2": 0, "f": Z | C}, r0=0, r1=3, r2=5, f=N | V),
            call({"r0": 0x1001, "r1": 1, "r2": 0, "f": Z | C}, r0=1, r1=1, r2=0x1000, f=0)]     # (past many a safe point)


@case("a call changes what is kept", "regs", True, (9,))
def _(a):
    a.push([4, 14])
    a.dp("mov", 4, rm=0)
    a.b("twice", link=True)
    a.dp("add", 0, 0, rm=4)
    a.pop([4, 14])
    a.bx(14)
    a.label("twice")
    a.dp("add", 0, 0, rm=0, s=True)
    a.dp("mov", 1, imm=9)
    a.bx(14)
    return [call({"r0": 15, "r1": 9, "r4": 77, "f": 0}, r0=5, r1=1, r4=77, f=0), call({"r0": 0x80000000, "r1": 9, "r4": 78, "f": Z | C | V}, r0=0x80000000, r4=78, f=0)]


@case("a call that may not be made", "regs", True, (9,))
def _(a):
    a.push([4, 14])
    a.dp("mov", 4, imm=7)
    a.dp("cmp", rn=0, imm=0)
    a.b("changes", link=True, cond=EQ)
    a.dp("add", 2, 4, rm=3)
    a.pop([4, 14])
    a.bx(14)
    a.label("changes")
    a.dp("mov", 3, imm=100)
    a.dp("mov", 4, imm=50)
    a.bx(14)
    return [call({"r2": 150, "r3": 100}, r0=0, r3=1), call({"r2": 8, "r3": 1}, r0=1, r3=1), call({"r2": 150, "r3": 100}, r0=0, r3=2)]


@case("written on one of two ways", "regs", True, (9,))
def _(a):
    a.push([14])
    a.dp("cmp", rn=0, imm=0)
    a.b("else", cond=EQ)
    a.b("sets", link=True)
    a.b("both")
    a.label("else")
    a.dp("mov", 2, imm=1)
    a.label("both")
    a.pop([14])
    a.bx(14)
    a.label("sets")
    a.dp("mov", 2, imm=2)
    a.bx(14)
    return [call({"r2": 1}, r0=0, r2=9), call({"r2": 2}, r0=1, r2=9), call({"r2": 1}, r0=0, r2=8)]


@case("the flags told and set as a word", "regs", True, (9,))
def _(a):
    a.dp("add", 0, 0, rm=1, s=True)
    a.mrs(2)
    a.dp("cmp", rn=3, imm=0)
    a.mrs(4)
    a.bx(14)
    return [call({"r0": NONE, "r1": 0x7FFFFFFF, "r2": 0x8000001F, "r3": 1, "r4": 0x2000001F, "f": C}, r0=0x80000000, r1=0x7FFFFFFF, r3=1, f=0),
            call({"r0": 0, "r1": 0, "r2": 0x4000001F, "r3": 0, "r4": 0x6000001F, "f": Z | C}, r0=0, r1=0, r3=0, f=0)]


@case("a loop of the ARM7", "regs", False, (7,))
def _(a):
    a.label("again")
    a.dp("add", 0, 0, rm=1)
    a.dp("sub", 2, 2, imm=1, s=True)
    a.b("again", cond=NE)
    a.bx(14)
    return [call({"r0": 15, "r1": 3, "r2": 0}, r0=0, r1=3, r2=5), call({"r0": 7, "r1": 3, "r2": 0}, r0=1, r1=3, r2=2)]


# ---- the run ----------------------------------------------------------------------------------------
class Names(dict):
    """One case's labels in a program of all of them."""

    def __init__(self, labels, me):
        super().__init__()
        self.labels, self.me = labels, me

    def __missing__(self, k):
        return self.labels[self.me, k]


class Part(st.Asm):
    """The program of one CPU: each case's labels are its own."""
    me = None

    def label(self, name):
        self.labels[self.me, name] = self.pc

    def raw(self, size, fn):
        super().raw(size, lambda L, pc, fn=fn, me=self.me: fn(Names(L, me), pc))


def program(cpu, cases):
    """(the bytes, [(case, key, its calls as tests/fuzz.py writes them down, what each must leave, the function shown)], the entries)"""
    a = Part(BASE)
    a.word(START[0])
    a.word(START[1])
    made, keys = [], []
    for c in cases:
        a.align(4)
        a.me, key = c[0], a.pc | (c[4] is thumb_carry)
        made.append((c, key, c[4](a)))
        a.align(4)
    code, out = a.assemble(), []
    for c, key, calls in made:
        at = lambda x, me=c[0]: a.labels[me, x] if isinstance(x, str) else x     # noqa: E731
        script, wants = [], []
        for x, y in calls:
            if isinstance(x, dict):
                r = [0x0DD00000 | k for k in range(13)] + [st.STACK_TOP, st.SENTINEL, 0x1F]
                for k, v in x.items():
                    r[15 if k == "f" else int(k[1:])] = 0x1F | v << 28 if k == "f" else at(v)
                script.append({"r": " ".join("%08X" % v for v in r)})
                wants.append(y)
            else:
                script.append({"at": "%08X" % at(x), "bytes": b"".join(w.to_bytes(4, "little") for w in y).hex()})
        mine = {n: v for (me, n), v in a.labels.items() if me == c[0]}
        keys += [key] + [v for n, v in mine.items() if n.startswith("SEED")]
        out.append((c, key, script, wants, next((v for n, v in mine.items() if n.startswith("SHOW")), key)))
    return code, out, keys


def functions(folder):
    """The C++ of each function: {key: text}."""
    out = {}
    for x in sorted(os.listdir(folder)):
        if re.fullmatch(r"p_fuzz\d_\d+\.cpp", x):
            with open(os.path.join(folder, x)) as f:
                for t, at, body in re.findall(r"^void ([ft])_([0-9A-F]{8})\(ArmContext& c\) \{\n(.*?)^\}", f.read(), re.S | re.M):
                    out[int(at, 16) | (t == "t")] = body
    return out


def files(folder, but=("report.txt",)):
    out = {}
    for x in sorted(os.listdir(folder)):
        if x not in but:
            with open(os.path.join(folder, x), "rb") as f:
                out[x] = f.read()
    return out


class Count:
    run = failed = 0

    def __call__(self, what, ok, more=""):
        self.run += 1
        if not ok:
            self.failed += 1
            print("  FAIL %s %s" % (what, more))
        return ok


def cpu_run(cpu, runner, out, count, jobs):
    cases = [c for c in CASES if cpu in c[3]]
    code, made, keys = program(cpu, cases)
    d = os.path.join(out, "arm%d" % cpu)
    os.makedirs(d, exist_ok=True)
    path, blob, txt = (os.path.join(d, x) for x in ("program.bin", "blob.bin", "program.txt"))
    for p, data in ((path, code), (blob, st.optest_blob(1))):
        with open(p, "wb") as f:
            f.write(data)
    mem = st.new_memory(cpu, [(code, BASE), (st.optest_blob(1), BLOB)])
    lines, calls, fails = ["cpu %d" % cpu, "image %08X %s" % (BASE, path), "image %08X %s" % (BLOB, blob), "module FUZZ%d" % cpu], 0, set()
    for k, (c, key, script, wants, _) in enumerate(made):
        ls, left = fuzz.script(mem, cpu, key, c[0], script, d, "w%d" % k)
        lines += ls
        for i, (got, want) in enumerate(zip(left, wants)):
            calls += 1
            have = {r: got[15] >> 28 if r == "f" else got[int(r[1:])] for r in want} if got else None
            if not count("ARM%d, %s, call %d in armemu:" % (cpu, c[0], i + 1), have == want, "%s, not %s" % (have, want)):
                fails.add(c[0])
    with open(txt, "w", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    given = ("FUZZ%d" % cpu, path, keys, calls, len(code) // 4, 0)

    def way(off):
        w = os.path.join(d, off or "nothing")
        os.makedirs(w, exist_ok=True)
        return runner.run(w, [(cpu, given)], off, interpreted=not off, changing=True), functions(os.path.join(w, "code"))
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        ran = dict(zip(fuzz.WAYS, ex.map(way, fuzz.WAYS)))
    wrong = {}
    for off, ((bad, compared), _) in ran.items():
        count("ARM%d, %s off: calls run" % (cpu, off or "nothing"), compared and all(x == calls for x in compared), "%s of %d" % (compared, calls))
        count.run += sum(compared)
        for x in bad:
            print("  FAIL ARM%d, %s off: %s" % (cpu, off or "nothing", x))
            for c in made:
                if "FAIL %08X " % c[1] in x:
                    wrong.setdefault(c[0][0], off)
        count.failed += len(bad)
    texts = {off: t for off, (_, t) in ran.items()}
    for c, key, script, _, shown in made:
        name, opt, acts = c[:3]
        other = texts[""].get(shown) != texts[opt].get(shown)
        count("ARM%d, %s: %s" % (cpu, name, opt), shown in texts[""] and other == acts, "makes %s code" % ("other" if other else "the same"))
        print("%-7s %-52s ARM%d  %-8s %2d calls  %s" % (opt, name, cpu, "acts" if acts else "does not", sum("r" in x for x in script),
                                                       "wrong" if name in wrong or name in fails else "right in all 32"))
        if name in wrong:                               # (as tests/fuzz.py keeps a case; its program is this whole one)
            with open(os.path.join(out, "fuzz-%s-%d-%s.json" % (opt, cpu, re.sub(r"\W+", "-", name).strip("-"))), "w", newline="\n") as f:
                json.dump({"version": fuzz.VERSION, "seed": 1, "cpu": cpu, "key": "%08X" % key, "label": name, "bases": [], "small": [], "off": wrong[name],
                           "calls": script, **alone(cpu, c, key)}, f, indent=1)
    return path, keys


def alone(cpu, c, key):
    """The case's code with the others' made nops, and nothing after it."""
    code, made, _ = program(cpu, [x for x in CASES if cpu in x[3]])
    keys = sorted(m[1] & ~1 for m in made)
    lo, hi = (key & ~1) - BASE, next((k - BASE for k in keys if k > key & ~1), len(code))
    return {"code": (code[:8] + b"\x00\x00\xA0\xE1" * ((lo - 8) // 4) + code[lo:hi]).hex()}


def options(core, path, keys, out, count):
    """What --off, --read-literals and --plain make of one program."""
    spec = "FUZZ9=%s@%X:9+%s" % (path, BASE, ",".join("%X" % k for k in keys))

    def made(name, *more):
        d = os.path.join(out, name)
        r = subprocess.run([core, "recompile", spec, "--out", d, *more], capture_output=True, text=True)
        return r.returncode, files(d) if os.path.isdir(d) else None, r.stderr
    code, plain, _ = made("on")
    count("nothing off", code == 0 and len(plain) > 2)
    for bad in ("unknown", "fold,unknown", "Fold"):
        code, wrote, said = made("bad", "--off", bad)
        count("--off %s is an error" % bad, code != 0 and wrote is None and "no such optimisation" in said, said)
    count("--off with no value is an error", made("bad", "--off")[0] != 0)
    fold = made("fold", "--off", "fold")[1]
    count("--read-literals is --off fold", made("literals", "--read-literals")[1] == fold != plain)
    count("the order of the names is nothing", made("ab", "--off", "fold,flags")[1] == made("ba", "--off", "flags,fold")[1] != fold)
    everything = made("all", "--off", "all")[1]
    count("all is the five", made("five", "--off", "fold,flags,calls,blocks,regs")[1] == everything != plain)
    # --plain: one function without them, the others as they were; all of them so: as --off all
    with open(os.path.join(out, "one.txt"), "w") as f:
        f.write("%X\n" % keys[0])
    was, one, none = (functions(os.path.join(out, x)) for x in ("on", "one", "all") if x != "one" or made("one", "--plain", os.path.join(out, "one.txt")))
    count("--plain of one function", one[keys[0]] == none[keys[0]] != was[keys[0]] and all(one[k] == was[k] for k in was if k != keys[0]))
    with open(os.path.join(out, "each.txt"), "w") as f:
        f.write("\n".join("%X" % k for k in was) + "\n")
    count("--plain of each function", made("each", "--plain", os.path.join(out, "each.txt"))[1] == everything)


def matrices(count):
    """A matrix that is no proof is told (fuzz.matrix_faults), and one that is, not."""
    def rows(**more):
        r = {(1, 9, w): {"input": "a", "code": w, "vectors": 5, "want": 5} for w in fuzz.SHORT}
        for k, v in more.items():
            r[1, 9, "flags"][k] = v
        return r

    def told(r, wanted=((1, 9),), ways=fuzz.SHORT):
        return fuzz.matrix_faults(r, list(wanted), ways)
    count("7 ways and 32", (len(fuzz.SHORT), len(fuzz.WAYS), len(set(fuzz.WAYS))) == (7, 32, 32))
    count("a good matrix", told(rows()) == [])
    left = rows()
    del left[1, 9, "calls"]
    for what, faults, says in (("a way left out", told(left), "calls off was not run"), ("a way with no call", told(rows(vectors=0)), "0 calls of 5"),
                               ("a way with fewer calls", told(rows(vectors=4)), "4 calls of 5"), ("another program", told(rows(input="b")), "same program"),
                               ("a way that is as none", told(rows(code="")), "the same code"), ("no program", told({}, ()), "nothing to compare"),
                               ("a seed left out", told(rows(), ((1, 9), (2, 9))), "seed 2")):
        count("a wrong matrix: " + what, any(says in x for x in faults), faults)


class Pretended:
    """In place of fuzz.Runner: what the runs of a case say is made up from its code and what is off."""
    asked, says = [], None

    def __init__(self, out, off=""):
        pass

    def run(self, d, made, off=None, plain=(), interpreted=True, changing=False):
        (_, m), = made
        with open(m[1], "rb") as f:
            code = f.read()
        Pretended.asked.append(off)
        return Pretended.says(code, off, plain), [m[3], m[3]]


def kept(out, count):
    """The kept cases of tests/fuzz.py: what is off is kept with each and used again; a file that says something else is a
    failure; and what --minimise leaves out may not change the failure's kind."""
    folder, real = os.path.join(out, "kept"), (fuzz.REGRESSIONS, fuzz.Runner)
    os.makedirs(folder, exist_ok=True)
    code = b"".join(w.to_bytes(4, "little") for w in (0xE0900001, 0xE3A05000, 0xE0A32004, 0xE3550000, 0xE1A06006, 0xE12FFF1E))
    good = {"version": 2, "seed": 1, "cpu": 9, "key": "02000000", "label": "x", "bases": [], "small": [], "off": "flags", "code": code.hex()}
    old = {k: v for k, v in good.items() if k not in ("version", "off")}

    def again(text, says=lambda code, off, plain: []):
        Pretended.asked, Pretended.says = [], says
        with open(os.path.join(folder, "fuzz-x.json"), "w") as f:
            f.write(text if isinstance(text, str) else json.dumps(text))
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            bad = fuzz.regressions(os.path.join(out, "again"))
        return bad, Pretended.asked, said.getvalue()
    fuzz.REGRESSIONS, fuzz.Runner = folder, Pretended
    try:
        count("a kept case runs as it was kept, and with nothing off", again(good)[:2] == (0, ["flags", ""]))
        bad, _, said = again(good, lambda code, off, plain: ["recompiled FAIL"] if off == "flags" else [])
        count("one that fails only with flags off is not put right", bad == 1 and "with flags off" in said, said)
        count("an old file: nothing was off", again(old)[:2] == (0, [""]))
        for what, text in (("cut short", json.dumps(good)[:-20]), ("empty", ""), ("a list", "[]"), ("an unknown off", dict(good, off="flag")), ("off is no text", dict(good, off=3)),
                           ("no off", {k: v for k, v in good.items() if k != "off"}), ("a later version", dict(good, version=3)),
                           ("no code", {k: v for k, v in good.items() if k != "code"}), ("code that is no hex", dict(good, code="xyz")), ("cpu 8", dict(good, cpu=8))):
            bad, asked, said = again(text)
            count("a kept file, %s: a failure, and nothing is run" % what, bad == 1 and not asked and "not a case" in said, said)

        # adds and adc are the failure; without the mov it does not build, without the cmp it fails in another way
        def says(code, off, plain):
            have = [code[4 * k:4 * k + 4] != b"\x00\x00\xA0\xE1" for k in range(5)]
            if not have[1]:
                raise subprocess.CalledProcessError(1, ["g++"])
            return ["recompiled FAIL 02000000 x, vector 1: r2=00000000 (want 00000001)" if have[3] else "recompiled ndskit: undefined instruction at 02000004"] \
                if have[0] and have[2] and "flags" not in off and not plain else []
        Pretended.says = says
        with open(os.path.join(out, "big.json"), "w") as f:
            json.dump(dict(good, off="fold"), f)
        with contextlib.redirect_stdout(io.StringIO()):
            fuzz.minimise(os.path.join(out, "big.json"), 0, os.path.join(out, "small"))
        with open(os.path.join(folder, "big.json")) as f:
            c = json.load(f)
        count("made small: what the failure needs is left, and the rest is not", c["code"] == code[:16].hex() + "0000a0e1" + code[20:].hex(), c["code"])
        count("... with what was off, and the ways it fails in", c["off"] == "fold" and len(c["fails with off"]) == 16 and "fold" in c["fails with off"]
              and not any("flags" in x for x in c["fails with off"]) and c["fails alone built plain"] is False, c)
    finally:
        fuzz.REGRESSIONS, fuzz.Runner = real
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, 'tests'); import fuzz; fuzz.REGRESSIONS = 'none'; sys.argv[1:] = ['--regressions']; fuzz.main()"],
                       cwd=ROOT, capture_output=True, text=True)
    count("no kept case at all is no pass", r.returncode != 0 and "cases: 0 run" in r.stdout, r.stdout + r.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out")
    ap.add_argument("--jobs", type=int, default=6)
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-optimisations-"))
    runner, count = fuzz.Runner(out), Count()
    given = [cpu_run(cpu, runner, out, count, a.jobs) for cpu in (9, 7)]
    options(runner.core, *given[0], out, count)
    matrices(count)
    kept(out, count)
    for opt in fuzz.OFF:
        kinds = {c[2] for c in CASES if c[1] == opt}
        count("%s: a case where it acts and one where it does not" % opt, kinds == {True, False})
    print("cases: %d run, %d failed (calls, the code of each case, options)" % (count.run, count.failed))
    print("each optimisation changes the code, and nothing it does" if not count.failed else "to make one small: python tests/fuzz.py --minimise %s/fuzz-....json" % out)
    sys.exit(count.failed != 0)


if __name__ == "__main__":
    main()
