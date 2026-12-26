"""What the cartridges of tests/roms.py are written with: Prog, an assembler with constants and a few loops, for a
cartridge about one thing; Cases, a Prog that tries many small things, each of them numbered, and goes on after one
that fails.

A Cases program keeps what it saw in a table of its own in main RAM (TAB): how many cases it ran, the first that was
not as expected (from 1), whether it is done, then each case's value. The ARM9 compares the counts of both CPUs with
the numbers written in the test and only then writes PASS: a case left out is a failure. The runner reads the tables
back to say which case it was."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from ndskit.recomp.selftest import Asm                  # noqa: E402

BASE9, BASE7 = 0x02000000, 0x02380000
RES = 0x02300000                                        # PASS / FAIL, then what was seen
TAB = {9: 0x02301000, 7: 0x02302000}                    # Cases: ran, the first bad one, done, 0, each case's value
SYNC = {9: 0x02303000, 7: 0x02303004}                   # Cases: how far each CPU is, for the other one
LOG = {9: 0x02304000, 7: 0x02305000}                    # Cases: how many interrupts were taken, then IE & IF of each
SHARED = 0x02310000
PASS, FAIL = 0x50415353, 0x4641494C
GUARD = 0xDEADBEEF
LIMIT = 200000                                          # turns of a wait before it is given up: some 3 frames or more
IME, IE, IF = 0x04000208, 0x04000210, 0x04000214
EQ, NE, HS, LS, GE, LT, AL = 0, 1, 2, 9, 10, 11, 14


class Prog(Asm):
    """An Asm with constants: li(rd, value) loads one from a pool that pool() puts down."""

    def __init__(self, base):
        super().__init__(base)
        self.lits, self.n = [], 0

    def li(self, rd, value, cond=AL):
        self.n += 1
        name = "lit%d" % self.n
        self.lits.append((name, value))
        self.ldr_lit(rd, name, cond)

    def pool(self):
        for name, v in self.lits:
            self.label(name)
            if isinstance(v, tuple):                    # (a label and an offset from it)
                self.word(lambda L, pc, v=v: L[v[0]] + v[1])
            else:
                self.word(v if not isinstance(v, str) else (lambda L, pc, v=v: L[v]))
        self.lits = []

    def str_(self, rd, rn, off=0):
        self.mem(False, rd, rn, off)

    def ldr(self, rd, rn, off=0):
        self.mem(True, rd, rn, off)

    def strh(self, rd, rn):
        self.word(0xE1C000B0 | rn << 16 | rd << 12)

    def put(self, addr, value, half=False):
        """*addr = value, with r0 and r1."""
        self.li(0, addr)
        self.li(1, value)
        self.strh(1, 0) if half else self.str_(1, 0)

    def wait(self, addr, mask, want, cond=EQ):
        """Until (*addr & mask) == want (cond EQ) or >= want (GE): r0-r2."""
        top = "w%d" % len(self.labels)
        self.label(top)
        self.li(0, addr)
        self.ldr(1, 0)
        self.li(2, mask)
        self.dp("and", 1, 1, rm=2)
        self.li(2, want)
        self.dp("cmp", 0, 1, rm=2)
        self.b(top, cond=NE if cond == EQ else LT)

    def finish(self, checks):
        """checks: (register, want, 'eq' or 'ge'): PASS when all hold. The registers go to RES + 4..."""
        self.li(12, RES)
        for k, (r, _, _) in enumerate(checks):
            self.str_(r, 12, 4 + 4 * k)
        for r, want, how in checks:                     # (each its own branch: a failed one decides, whatever comes after)
            self.li(11, want)
            self.dp("cmp", 0, r, rm=11)
            self.b("_fail", cond=(EQ if how == "eq" else GE) ^ 1)
        self.li(0, PASS)
        self.b("_store")
        self.label("_fail")
        self.li(0, FAIL)
        self.label("_store")
        self.str_(0, 12)
        self.label("end")
        self.b("end")
        self.pool()


def call(a, label):
    a.b(label, link=True)


def idle7():
    a = Prog(BASE7)
    a.label("end")
    a.b("end")
    return a


def ret(n):
    return 0xE3A00000 | n                               # mov r0, #n


class Case:
    """One thing tried: `where` the memory or the register, `width` of the access in bits (0: not about one)."""

    def __init__(self, what, where, width, want, known):
        self.what, self.where, self.width, self.want, self.known = what, where, width, want, known


class Known:
    """A difference from the DS that is known: what the runtime gives instead, and what says that the DS does not.
    The cartridge holds the runtime to `now`: the day it gives anything else, the right value too, the case fails."""

    def __init__(self, now, why):
        self.now, self.why = now, why


class Cases(Prog):
    """check() uses r11 and r12; the helpers r0-r3 (and same() r10, r12), so what is to be checked later is in r4-r9."""

    def __init__(self, cpu, where="", wrong=None):
        """wrong: the case whose expectation is falsified (a negative control: the cartridge must fail there)."""
        super().__init__(BASE9 if cpu == 9 else BASE7)
        self.cpu, self.where, self.wrong = cpu, where, wrong
        self.cases, self.parts, self.used = [], [], set()
        self.put(IME, 0)
        self.put(IE, 0)

    # ---- cases
    def check(self, reg, want, what, width=0, where=None, known=None):
        """A case: the register is `want`."""
        assert reg not in (11, 12) and what not in [c.what for c in self.cases], what
        self.cases.append(Case(what, where or self.where, width, want & 0xFFFFFFFF, known))
        n, on = len(self.cases), "c%d" % len(self.cases)
        want = known.now if known else want
        self.li(12, TAB[self.cpu])
        self.li(11, 12 + 4 * n)
        self.word(0xE78C000B | reg << 12)               # str reg, [r12, r11]: the table's place for it
        self.ldr(11, 12)
        self.dp("add", 11, 11, imm=1)
        self.str_(11, 12)
        self.li(11, (want ^ (what == self.wrong)) & 0xFFFFFFFF)
        self.dp("cmp", 0, reg, rm=11)
        self.b(on, cond=EQ)
        self.ldr(11, 12, 4)
        self.dp("cmp", 0, 11, imm=0)
        self.li(11, n, cond=EQ)
        self.word(0x058CB004)                           # streq r11, [r12, #4]: the first bad one
        self.label(on)
        self.spill()

    def mem_is(self, addr, want, what, width=32, where=None, known=None, read=None):
        """A case: what a read of `width` bits at addr gives; r0. read: ... of these bits, `width` being a write's."""
        self.ld(0, addr, read or width or 32)
        self.check(0, want, what, width, where, known)

    def until(self, addr, mask, want, what, where=None):
        """A case: (*addr & mask) comes to be `want`. If it does not in LIMIT turns, the program stops there. r0-r3."""
        n = len(self.labels)
        self.li(3, LIMIT)
        self.label("u%d" % n)
        self.li(0, addr)
        self.ldr(1, 0)
        self.li(2, mask)
        self.dp("and", 1, 1, rm=2)
        self.li(2, want)
        self.dp("cmp", 0, 1, rm=2)
        self.b("v%d" % n, cond=EQ)
        self.dp("sub", 3, 3, imm=1, s=True)
        self.b("u%d" % n, cond=NE)
        self.label("v%d" % n)
        self.check(1, want, what, 0, where)
        self.li(2, want)
        self.dp("cmp", 0, 1, rm=2)
        self.b("stop", cond=NE)

    # ---- the two CPUs in step
    def say(self, step):
        self.put(SYNC[self.cpu], step)

    def hear(self, step):
        """Waits for the other CPU to say this step (it must not go on to the next before it is answered)."""
        self.until(SYNC[16 - self.cpu], 0xFFFFFFFF, step, "the other CPU's step %d" % step, "in step")

    # ---- what the programs are made of
    def spill(self):
        """The constants so far put down here, jumped over, before they are out of reach."""
        if self.lits and self.pc - self.first > 2500:
            on = "p%d" % self.pc
            self.b(on)
            self.pool()
            self.label(on)

    def li(self, rd, value, cond=AL):
        if not self.lits:
            self.first = self.pc
        super().li(rd, value, cond)

    def st(self, addr, value, width=32):
        """*addr = value; r0, r1."""
        self.li(0, addr)
        self.li(1, value)
        self.store(1, 0, 0, width)
        self.spill()

    def store(self, rd, rn, off=0, width=32):
        if width == 16:
            self.word(0xE1C000B0 | rn << 16 | rd << 12 | (off & 0xF0) << 4 | off & 0xF)
        else:
            self.mem(False, rd, rn, off, byte=width == 8)

    def ld(self, rd, addr, width=32):
        self.li(rd, addr)
        self.load(rd, rd, 0, width)

    def load(self, rd, rn, off=0, width=32, signed=False):
        if width == 16 or signed:
            self.word(0xE1D00090 | {(8, True): 0x40, (16, True): 0x60, (16, False): 0x20}[width, signed]
                      | rn << 16 | rd << 12 | (off & 0xF0) << 4 | off & 0xF)
        else:
            self.mem(True, rd, rn, off, byte=width == 8)

    def mask(self, reg, mask):
        self.li(12, mask)
        self.dp("and", reg, reg, rm=12)

    def flag(self, rd, cond):
        """rd = whether the condition holds (the flags stay)."""
        self.dp("mov", rd, imm=0)
        self.dp("mov", rd, imm=1, cond=cond)

    def spin(self, turns):
        """A short while; r3."""
        n = len(self.labels)
        self.li(3, turns)
        self.label("s%d" % n)
        self.dp("sub", 3, 3, imm=1, s=True)
        self.b("s%d" % n, cond=NE)

    def part(self, name, emit):
        """A function of the program's own, called here: one that touches no hardware is a call the checked run compares."""
        call(self, name)
        self.parts.append((name, emit))

    def data(self, name, words):
        self.parts.append((name, list(words)))

    def helper(self, name):
        """fill (r0 to, r1 what, r2 words), ramp (r0 to, r1 the first, one more each, r2 words) and same (r0, r1: two
        places, r2 words; r0 = how many are alike before the first that is not)."""
        self.used.add(name)
        call(self, name)

    def fill(self, to, what, words, ramp=False):
        self.li(0, to)
        self.li(1, what)
        self.li(2, words)
        self.helper("ramp" if ramp else "fill")

    def same(self, at, want, words, what, where=None, width=32):
        """A case: the words at `at` are those at `want` (an address or a label): how many are, up to the first other."""
        self.li(0, at)
        self.li(1, want)
        self.li(2, words)
        self.helper("same")
        self.check(0, words, what, width, where)

    # ---- interrupts
    def interrupts(self, on):
        """The CPSR's I bit; r0."""
        self.mrs(0)
        self.dp("bic" if on else "orr", 0, 0, imm=0x80)
        self.msr(1, rm=0)

    def handler(self, more=None, every=False):
        """The program's handler, "irq", in place from here on (its count from 0): each time it writes down IE & IF
        and acknowledges the lowest of them (every: all of them). more(): what else it does, the count in r3."""
        self.put(0x03003FFC if self.cpu == 9 else 0x0380FFFC, "irq")
        self.put(LOG[self.cpu], 0)

        def emit():
            self.li(0, IE)
            self.ldr(1, 0)
            self.ldr(2, 0, 4)
            self.dp("and", 1, 1, rm=2)
            self.li(0, LOG[self.cpu])
            self.ldr(3, 0)
            self.dp("add", 3, 3, imm=1)
            self.str_(3, 0)
            self.dp("cmp", 0, 3, imm=200)
            self.word(0x97801103)                       # strls r1, [r0, r3, lsl #2]
            self.dp("rsb", 2, 1, imm=0)
            self.dp("and", 2, 1, rm=1 if every else 2)
            self.li(0, IF)
            self.str_(2, 0)
            if more:
                more()
        self.parts.append(("irq", emit))

    def taken(self, count, what):
        """A case: how many interrupts the handler has had."""
        self.mem_is(LOG[self.cpu], count, what, 0, "interrupts")

    # ---- the end
    def rest(self):
        for name, what in self.parts:
            self.label(name)
            if isinstance(what, list):
                for w in what:
                    self.word(w)
                continue
            self.push([4, 14])
            what()
            self.pop([4, 14])
            self.bx(14)
            self.pool()
        for name in sorted(self.used):
            self.label(name)
            if name == "same":
                self.dp("mov", 3, imm=0)
                self.label("same1")
                self.dp("cmp", 0, 3, rm=2)
                self.b("same2", cond=EQ)
                self.mem(True, 10, 0, 4, pre=False)
                self.mem(True, 12, 1, 4, pre=False)
                self.dp("cmp", 0, 10, rm=12)
                self.dp("add", 3, 3, imm=1, cond=EQ)
                self.b("same1", cond=EQ)
                self.label("same2")
                self.dp("mov", 0, rm=3)
            else:
                self.label(name + "1")
                self.mem(False, 1, 0, 4, pre=False)
                if name == "ramp":
                    self.dp("add", 1, 1, imm=1)
                self.dp("sub", 2, 2, imm=1, s=True)
                self.b(name + "1", cond=NE)
            self.bx(14)

    def done(self):
        """The ARM7's end: the ARM9 may read its table."""
        self.label("stop")
        self.put(IME, 0)
        self.put(TAB[7] + 8, 1)
        self.label("end")
        self.b("end")
        self.pool()
        self.rest()

    def verdict(self, n9, n7=0):
        """The ARM9's end: PASS if both CPUs ran exactly these numbers of cases and none was bad. RES + 4: the first
        bad case and the count of the ARM9, then of the ARM7."""
        self.label("stop")
        self.put(IME, 0)
        if n7:
            self.li(3, 10 * LIMIT)
            self.label("late")
            self.ld(1, TAB[7] + 8)
            self.dp("cmp", 0, 1, imm=1)
            self.b("both", cond=EQ)
            self.dp("sub", 3, 3, imm=1, s=True)
            self.b("late", cond=NE)
            self.label("both")
        for r, cpu, off in ((4, 9, 4), (5, 9, 0), (6, 7, 4), (7, 7, 0)):
            self.ld(r, TAB[cpu] + off)
        self.finish([(4, 0, "eq"), (5, n9, "eq"), (6, 0, "eq"), (7, n7, "eq")])
        self.rest()


# (the card's words, C0DE0000 on: roms.py's cartridge() puts them there)
CARD_WORDS = 0x8000


def card_read(a, addr=CARD_WORDS):
    """A ROM read (command B7) of 512 bytes at addr, started; r0-r1."""
    a.put(0x040001A0, 0x8000, half=True)                 # AUXSPICNT: the slot on, ROM mode
    a.put(0x040001A8, 0xB7 | (addr >> 24 & 0xFF) << 8 | (addr >> 16 & 0xFF) << 16 | (addr >> 8 & 0xFF) << 24)
    a.put(0x040001AC, addr & 0xFF)
    a.put(0x040001A4, 0x81000000)                        # ROMCTRL: start, 512 bytes


def cartridge_of(a, b, n9, n7=0, **more):
    """A cartridge of Cases: the numbers of cases are written in the test, not taken from the program."""
    a.verdict(n9, n7)
    if n7:
        b.done()
    assert (len(a.cases), len(b.cases) if n7 else 0) == (n9, n7), "%d and %d cases" % (len(a.cases), len(b.cases) if n7 else 0)
    return a, b, more
