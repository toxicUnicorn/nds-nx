"""tests/instructions_table.py held to the manual: python tests/arm_arm.py

Two evaluators of the ARMv4T and the ARMv5TE, each written from the pseudo-code of the ARM Architecture Reference Manual,
DDI 0100I (2005; its pages are in the comments), apart from each other and from every model of this repository: `Sums`
for the arithmetic, `Moves` for memory and the changes of state. Each case goes to the one of
the two that has its instructions. They run its machine words and compare each register, each flag and
the case's memory with what the table expects. Nothing of ndskit, the core or the runtime is imported: the class that
assembles is cut out of ndskit/recomp/selftest.py by its text.

Where the manual says UNPREDICTABLE there is nothing of the architecture's to compare: there the evaluators do what
GBATEK says, and the case must name GBATEK as its source; a case that names it and needs no such word is red as well.
A flag that is unpredictable may not be asserted or used. An instruction of the ARMv5TE alone must not run on the ARMv4T.

Then every expected value is spoilt, one at a time: each must be noticed. Takes a second or two, needs Python alone."""
import ast
import os
import struct
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import instructions_table as T                          # noqa: E402

M = 0xFFFFFFFF
OPS = "and eor sub rsb add adc sbc rsc tst teq cmp cmn orr mov bic mvn".split()          # table A3-2
CODE, DATA, END = 0x02000000, 0x02200000, 0xFFFFFFF0
AROUND = 64                                             # the bytes of memory a case has on each side


class Undefined(Exception):
    """Not an instruction of that CPU, or not one this evaluator knows."""


class Unknown(Exception):
    """What follows from an unpredictable flag."""


def bit(x, n): return x >> n & 1
def ror(x, n): n %= 32; return (x >> n | x << (32 - n)) & M
def s32(x): return x - (1 << 32) if x >> 31 & 1 else x
def s16(x): return x - (1 << 16) if x >> 15 & 1 else x
def asr(x, n): return s32(x) >> n & M


def sx(v, bits):
    v &= (1 << bits) - 1
    return (v - (1 << bits)) & M if v >> (bits - 1) else v


# the glossary's CarryFrom, BorrowFrom, OverflowFrom, SignedSat: the true, unbounded result decides
def add(a, b, c=0):
    u, s = a + b + c, s32(a) + s32(b) + c
    return u & M, int(u > M), int(not -2**31 <= s < 2**31)


def sub(a, b, notc=0):                                  # (C is NOT BorrowFrom)
    u, s = a - b - notc, s32(a) - s32(b) - notc
    return u & M, int(not u < 0), int(not -2**31 <= s < 2**31)


def sat(x):
    lo, hi = -2**31, 2**31 - 1
    return (lo if x < lo else hi if x > hi else x), int(not lo <= x <= hi)


class Sums:
    """Data processing, multiplies, saturation, the status register, branches; no memory. A flag the ARMv4T leaves
    unpredictable is None: a case may neither assert it nor use it."""

    def __init__(self, v5, regs, flags, mem, thumb, pc):
        self.v5, self.r, self.mem, self.t, self.pc = v5, regs + [0], mem, thumb, pc
        self.N, self.Z, self.C, self.V, self.Q = flags
        self.unpredictable, self.tainted, self.taint = [], None, 0       # (the bits of that register that came from such a flag)

    def end(self):
        return self.r[:15], [self.N, self.Z, self.C, self.V, self.Q]

    def need(self, f):
        v = getattr(self, f)
        if v is None:
            raise Unknown("reads %s, which is unpredictable here" % f)
        return v

    def unp(self, why):
        self.unpredictable.append(why)

    def cond(self, c):                                        # Table A3-1, page A3-4
        N, Z, C, V = (lambda: self.need("N")), (lambda: self.need("Z")), (lambda: self.need("C")), (lambda: self.need("V"))
        return [lambda: Z() == 1, lambda: Z() == 0, lambda: C() == 1, lambda: C() == 0, lambda: N() == 1, lambda: N() == 0,
                lambda: V() == 1, lambda: V() == 0, lambda: C() == 1 and Z() == 0, lambda: C() == 0 or Z() == 1,
                lambda: N() == V(), lambda: N() != V(), lambda: Z() == 0 and N() == V(), lambda: Z() == 1 or N() != V(),
                lambda: True][c]()

    def nz(self, x): self.N, self.Z = bit(x, 31), int(x == 0)

    def rd32(self, a):                                        # glossary Memory[]: word accesses ignore address[1:0]
        a &= ~3; return sum(self.mem[a + k] << 8 * k for k in range(4))

    def wr32(self, a, x):
        a &= ~3
        for k in range(4): self.mem[a + k] = x >> 8 * k & 255

    def bx(self, x):                                          # A4-20, A7-32
        if x & 3 == 2: self.unp("BX to an address with bits[1:0] == 0b10")
        self.t, self.pc = bool(x & 1), x & ~1 & M

    def step(self):
        if self.t:
            h = self.mem[self.pc] | self.mem[self.pc + 1] << 8; self.thumb(h)
        else:
            self.arm(self.rd32(self.pc))

    # ---- ARM
    def shifter(self, w):                                     # A5.1.3 .. A5.1.13, pages A5-6 .. A5-17
        C = lambda: self.C
        if bit(w, 25):
            rot, imm = w >> 8 & 15, w & 255
            x = ror(imm, 2 * rot)
            return x, (C() if rot == 0 else bit(x, 31))
        rm, kind = self.r[w & 15], w >> 5 & 3
        if bit(w, 4):
            if 15 in (w & 15, w >> 8 & 15, w >> 12 & 15, w >> 16 & 15): self.unp("R15 in a shift by register")
            n = self.r[w >> 8 & 15] & 255
            if n == 0: return rm, C()
            if kind == 0: return (rm << n & M, bit(rm, 32 - n)) if n < 32 else (0, rm & 1) if n == 32 else (0, 0)
            if kind == 1: return (rm >> n, bit(rm, n - 1)) if n < 32 else (0, bit(rm, 31)) if n == 32 else (0, 0)
            if kind == 2: return (asr(rm, n), bit(rm, n - 1)) if n < 32 else (M if bit(rm, 31) else 0, bit(rm, 31))
            return (rm, bit(rm, 31)) if n & 31 == 0 else (ror(rm, n & 31), bit(rm, (n & 31) - 1))
        n = w >> 7 & 31
        if kind == 0: return (rm, C()) if n == 0 else (rm << n & M, bit(rm, 32 - n))
        if kind == 1: return (0, bit(rm, 31)) if n == 0 else (rm >> n, bit(rm, n - 1))
        if kind == 2: return (M if bit(rm, 31) else 0, bit(rm, 31)) if n == 0 else (asr(rm, n), bit(rm, n - 1))
        return (self.need("C") << 31 | rm >> 1, rm & 1) if n == 0 else (ror(rm, n), bit(rm, n - 1))

    def arm(self, w):
        if w >> 28 == 15: raise Undefined("condition 0b1111")
        nxt, r = self.pc + 4, self.r
        r[15] = self.pc + 8
        go = self.cond(w >> 28)
        self.pc = nxt
        hi, lo = w >> 20 & 255, w >> 4 & 15
        d, n, s, m = w >> 12 & 15, w >> 16 & 15, w >> 8 & 15, w & 15
        def sbz(x, what):
            if x: self.unp("SBZ/SBO field broken in " + what)
        if hi >> 5 == 0b101:                                  # B, BL A4-10
            if go:
                off = (w & 0xFFFFFF) - (1 << 24 if w >> 23 & 1 else 0)
                self.pc = r[15] + 4 * off & M
            return
        if hi & 0b11111100 == 0 and lo == 9:                  # MUL, MLA A4-80, A4-66: Rd is at 19:16
            acc, S = bit(w, 21), bit(w, 20)
            name = "mla" if acc else "mul"
            if not acc: sbz(d, "MUL")
            if 15 in (n, m, s): self.unp("R15 in a multiply")
            if n == m: self.unp("Rd is Rm (DDI 0100E)")
            if go:
                r[n] = r[m] * r[s] + (r[d] if acc else 0) & M
                if S:
                    self.nz(r[n])
                    if not self.v5: self.C = None             # "UNPREDICTABLE in v4 and earlier"; V unaffected
            return
        if hi >> 3 == 1 and lo == 9:                          # UMULL A4-251, UMLAL A4-249, SMULL A4-168, SMLAL A4-146
            sg, acc, S = bit(w, 22), bit(w, 21), bit(w, 20)
            if n == d or m in (n, d): self.unp("RdHi, RdLo, Rm not distinct (DDI 0100E)")
            if go:
                p = (s32(r[m]) * s32(r[s]) if sg else r[m] * r[s])
                if acc: p += r[n] << 32 | r[d]
                r[n], r[d] = p >> 32 & M, p & M
                if S:
                    self.N, self.Z = bit(r[n], 31), int(r[n] == 0 and r[d] == 0)
                    if not self.v5: self.C = self.V = None
            return
        if hi & 0b11111001 == 0b00010000 and not (bit(w, 7) and bit(w, 4)):           # A3.16.3 control and DSP space
            return self.dsp(w, hi, lo, d, n, s, m, go, sbz)
        if hi & 0b11111011 == 0b00110010:                     # MSR immediate A4-76
            return self.msr(w, ror(w & 255, 2 * s), go, sbz)
        if hi >> 6 == 0:
            if bit(w, 7) and bit(w, 4) and not bit(w, 25): raise Undefined("%08X" % w)
            return self.dp(w, d, n, go, sbz)
        raise Undefined("%08X" % w)

    def msr(self, w, x, go, sbz):
        sbz((w >> 12 & 15) ^ 15, "MSR"); assert not bit(w, 22)
        f = w >> 16 & 15
        assert f == 8                                         # the flags' byte alone
        if x & (0x07FFFF00 if self.v5 else 0x0FFFFF00): self.unp("MSR sets reserved bits")
        self.N, self.Z, self.C, self.V = (bit(x, k) for k in (31, 30, 29, 28))
        if self.v5: self.Q = bit(x, 27)

    def dsp(self, w, hi, lo, d, n, s, m, go, sbz):
        r, o = self.r, hi >> 1 & 3
        if lo == 0 and not hi & 2:                            # MRS A4-74
            sbz(n ^ 15 or w & 0xFFF, "MRS")
            c = 0 if self.C is None else self.C; v = 0 if self.V is None else self.V
            r[d] = self.N << 31 | self.Z << 30 | c << 29 | v << 28 | self.Q << 27 | 0x1F
            self.tainted, self.taint = d, (self.C is None) << 29 | (self.V is None) << 28
            return
        if lo == 0: return self.msr(w, r[m], go, sbz)
        if lo == 1 and hi == 0b00010010:
            sbz((w >> 8 & 0xFFF) ^ 0xFFF, "BX")
            if go: self.bx(r[m])
            return
        # the rest is ARMv5(TE)'s: on the ARMv4T the decode bits [27:20], [7:4] are no defined instruction's: UNDEFINED (A3-32, rule 3)
        if not self.v5: raise Undefined("%08X" % w)
        if lo == 1 and hi == 0b00010110:                      # CLZ A4-25
            sbz(n ^ 15 or s ^ 15, "CLZ")
            r[d] = 32 if r[m] == 0 else 31 - max(k for k in range(32) if bit(r[m], k)); return
        if lo == 5:                                           # QADD A4-92, QSUB A4-103, QDADD A4-99, QDSUB A4-101
            name = ("qadd", "qsub", "qdadd", "qdsub")[o]
            sbz(s, name)
            b, q1 = s32(r[n]), 0
            if o & 2: b, q1 = sat(b * 2)
            x, q2 = sat(s32(r[m]) - b if o & 1 else s32(r[m]) + b)
            r[d] = x & M
            if q1 or q2: self.Q = 1
            return
        if lo & 9 == 8:                                       # the 16-bit multiplies: Rd (RdHi) at 19:16, Rn (RdLo) at 15:12
            x, y = bit(w, 5), bit(w, 6)
            b = s16(r[s] >> 16 * y & 0xFFFF)
            a = s16(r[m] >> 16 * x & 0xFFFF)
            xy = "bt"[x] + "bt"[y]
            if o == 1:                                        # SMLAW A4-152, SMULW A4-170
                p = (s32(r[m]) * b >> 16) & M
                if x: sbz(d, "SMULW"); r[n] = p; return
                r[n], _, v = add(p, r[d])
                if v: self.Q = 1
                return
            p = a * b
            if o == 3: sbz(d, "SMUL"); r[n] = p & M; return
            if o == 0:
                r[n], _, v = add(p & M, r[d])
                if v: self.Q = 1
                return
            if n == d: self.unp("RdLo is RdHi")
            t = (r[n] << 32 | r[d]) + p
            r[n], r[d] = t >> 32 & M, t & M
            return
        raise Undefined("%08X" % w)

    def dp(self, w, d, n, go, sbz):
        r, name, S = self.r, OPS[w >> 21 & 15], bit(w, 20)
        test = name in ("tst", "teq", "cmp", "cmn")
        if test: assert S; sbz(d, name)
        if name in ("mov", "mvn"): sbz(n, name)
        if not go: return
        y, sc = self.shifter(w)
        a = r[n]; C = self.C; V = self.V
        if name in ("and", "tst"): x = a & y; C = sc
        elif name in ("eor", "teq"): x = a ^ y; C = sc
        elif name == "orr": x = a | y; C = sc
        elif name == "bic": x = a & ~y & M; C = sc
        elif name == "mov": x = y; C = sc
        elif name == "mvn": x = ~y & M; C = sc
        elif name in ("add", "cmn"): x, C, V = add(a, y)
        elif name == "adc": x, C, V = add(a, y, self.need("C"))
        elif name in ("sub", "cmp"): x, C, V = sub(a, y)
        elif name == "rsb": x, C, V = sub(y, a)
        elif name == "sbc": x, C, V = sub(a, y, 1 - self.need("C"))
        elif name == "rsc": x, C, V = sub(y, a, 1 - self.need("C"))
        if S:
            assert d != 15; self.nz(x); self.C, self.V = C, V
        if name == "bic" and d == n == self.tainted:          # what was unpredictable in the bits it clears is gone
            self.taint &= ~y
        if not test: r[d] = x

    # ---- Thumb
    def thumb(self, h):
        r = self.r; r[15] = self.pc + 4; self.pc += 2
        d, m, i3 = h & 7, h >> 3 & 7, h >> 6 & 7
        top = h >> 11
        def setf(t): x, self.C, self.V = t; self.nz(x); return x
        if top == 3:                                          # ADD (1), (3), SUB (1), (3); MOV (2) is ADD (1) with 0
            y = i3 if bit(h, 10) else r[i3]; neg = bit(h, 9)
            r[d] = setf(sub(r[m], y) if neg else add(r[m], y)); return
        if top < 3:                                           # LSL (1) A7-64, LSR (1) A7-68, ASR (1) A7-15
            n, x = h >> 6 & 31, r[m]
            if top == 0:
                if n: self.C = bit(x, 32 - n)
                x = x << n & M
            elif top == 1: x, self.C = (0, bit(x, 31)) if n == 0 else (x >> n, bit(x, n - 1))
            else: x, self.C = ((M if bit(x, 31) else 0), bit(x, 31)) if n == 0 else (asr(x, n), bit(x, n - 1))
            r[d] = x; self.nz(x); return
        if 4 <= top <= 7:                                     # MOV (1), CMP (1), ADD (2), SUB (2)
            d, i = h >> 8 & 7, h & 255
            if top == 4: r[d] = i; self.nz(i)
            elif top == 5: setf(sub(r[d], i))
            elif top == 6: r[d] = setf(add(r[d], i))
            else: r[d] = setf(sub(r[d], i))
            return
        if h >> 10 == 0b010000: return self.alu(h >> 6 & 15, d, m, setf)
        if h >> 10 == 0b010001:                               # ADD (4), CMP (3), MOV (3), BX
            o, D, S = h >> 8 & 3, h & 7 | h >> 4 & 8, h >> 3 & 15
            if o == 3:
                if bit(h, 7): raise Undefined("BLX")
                if h & 7: self.unp("SBZ in BX")
                if S == 15 and r[15] & 2: self.unp("BX PC not word-aligned")
                self.bx(r[S]); return
            if h & 0xC0 == 0: self.unp("%s (%s) with two low registers" % (("ADD", "CMP", "MOV")[o], (4, 3, 3)[o]))
            if o == 0: r[D] = r[D] + r[S] & M
            elif o == 1: setf(sub(r[D], r[S]))
            else: r[D] = r[S]
            return
        if h >> 12 == 0b1101 and h >> 8 & 15 < 14:            # B (1) A7-19
            if self.cond(h >> 8 & 15): self.pc = r[15] + 2 * ((h & 255) - (256 if h & 128 else 0)) & M
            return
        raise Undefined("%04X" % h)

    def alu(self, o, d, m, setf):
        r = self.r; x, y = r[d], r[m]
        name = "and eor lsl lsr asr adc sbc ror tst neg cmp cmn orr mul bic mvn".split()[o]
        if name in ("lsl", "lsr", "asr", "ror"):
            n = y & 255
            if n == 0: pass
            elif name == "lsl": self.C, x = (bit(x, 32 - n), x << n & M) if n < 32 else (x & 1, 0) if n == 32 else (0, 0)
            elif name == "lsr": self.C, x = (bit(x, n - 1), x >> n) if n < 32 else (bit(x, 31), 0) if n == 32 else (0, 0)
            elif name == "asr": self.C, x = (bit(x, n - 1), asr(x, n)) if n < 32 else (bit(x, 31), M if bit(x, 31) else 0)
            elif n & 31 == 0: self.C = bit(x, 31)
            else: self.C, x = bit(x, (n & 31) - 1), ror(x, n & 31)
            r[d] = x; self.nz(x)
        elif name == "adc": r[d] = setf(add(x, y, self.need("C")))
        elif name == "sbc": r[d] = setf(sub(x, y, 1 - self.need("C")))
        elif name == "neg": r[d] = setf(sub(0, y))
        elif name == "cmp": setf(sub(x, y))
        elif name == "cmn": setf(add(x, y))
        elif name == "mul":
            if d == m: self.unp("Rd is Rm")
            r[d] = x * y & M; self.nz(r[d])
            if not self.v5: self.C = None
        else:
            z = {"and": x & y, "tst": x & y, "eor": x ^ y, "orr": x | y, "bic": x & ~y & M, "mvn": ~y & M}[name]
            self.nz(z)
            if name != "tst": r[d] = z


class Moves:
    """Loads, stores, blocks, swaps, and the ways from ARM to Thumb and back, with the little arithmetic these cases do."""

    def __init__(s, v5, regs, flags, mem, thumb, pc):
        s.v5, s.r, s.f, s.mem, s.T, s.pc = v5, regs, flags, mem, thumb, pc
        s.unpredictable = []

    def end(s):
        return s.r[:15], s.f

    def un(s, what):
        s.unpredictable.append(what)

    def rd(s, a, n):
        a &= ~(n - 1) & M                               # A2-38: the address is taken as rounded down
        return int.from_bytes(bytes(s.mem[a + k] for k in range(n)), "little")

    def wr(s, a, v, n):
        a &= ~(n - 1) & M
        for k in range(n):
            assert a + k in s.mem
            s.mem[a + k] = v >> (8 * k) & 255

    def cond(s, c):                                     # A3-4
        n, z, cc, v = s.f[:4]
        return [z, not z, cc, not cc, n, not n, v, not v, cc and not z, not cc or z, n == v, n != v,
                not z and n == v, z or n != v, True][c]

    def get(s, r):                                      # A2-9
        return (s.pc + (4 if s.T else 8)) & M if r == 15 else s.r[r]

    def bx(s, v):                                       # A4-20, A7-32
        if v & 3 == 2:
            s.un("bx to 0b10")
        s.T = v & 1
        s.next = v & ~1 & M

    def loaded_pc(s, v):                                # A4-37, A4-44
        if s.v5:
            s.bx(v)
        else:
            s.next = v & ~3 & M

    def ldr(s, a):                                      # A4-44
        return ror(s.rd(a, 4), 8 * (a & 3))

    def half(s, a, signed):                             # A4-55, A4-59; GBATEK for the odd address
        if a & 1:
            s.un("halfword load, odd address")
            if s.v5:
                v = s.rd(a & ~1, 2)                     # GBATEK: LDRH Rd,[odd-1] ;forced align
            elif signed:
                return sx(s.rd(a, 1), 8)                # GBATEK: LDRSB Rd,[odd]
            else:
                return ror(s.rd(a & ~1, 2), 8)          # GBATEK: LDRH Rd,[odd-1] ROR 8
        else:
            v = s.rd(a, 2)
        return sx(v, 16) if signed else v

    def strh(s, a, v):                                  # A4-205
        if a & 1:
            s.un("halfword store, odd address")         # GBATEK: forced align
        s.wr(a, v, 2)

    def block(s, load, rn, lst, p, u, w, thumb):
        regs = [k for k in range(16) if lst >> k & 1]
        n = len(regs)
        base = s.r[rn]
        start = {(0, 1): base, (1, 1): base + 4, (0, 0): base - 4 * n + 4, (1, 0): base - 4 * n}[p, u]     # A5-43..46
        new = (base + (4 * n if u else -4 * n)) & M
        if not n or rn == 15:
            s.un("ldm/stm: empty list or pc base")
        inlist = rn in regs
        a = start & M
        if load:
            wb = w
            if inlist and w:
                if thumb:
                    wb = 0                              # A7-45: the final value is the loaded value
                else:
                    s.un("ldm, base in list, writeback")    # A4-37
                    wb = s.v5 and (n == 1 or regs[-1] != rn)    # GBATEK
            vals = [s.rd(a + 4 * k, 4) for k in range(n)]
            for r, v in zip(regs, vals):
                if r != 15:
                    s.r[r] = v
            if wb:
                s.r[rn] = new
            if 15 in regs:
                s.loaded_pc(vals[-1])
        else:
            for k, r in enumerate(regs):
                v = s.r[r]
                if r == rn and w and k:
                    s.un("stm, base in list, not lowest")   # A4-190, A7-97
                    v = base if s.v5 else new           # GBATEK
                if r == 15:
                    s.un("stm pc")
                s.wr(a + 4 * k, v, 4)
            if w:
                s.r[rn] = new

    def add(s, a, b, c):
        t = a + b + c
        s.f[:4] = [t >> 31 & 1, int(t & M == 0), t >> 32, (~(a ^ b) & (a ^ t)) >> 31 & 1]
        return t & M

    def step(s):
        s.next = s.pc + (2 if s.T else 4)
        (s.thumb if s.T else s.arm)(s.rd(s.pc, 2 if s.T else 4))
        s.pc = s.next

    def arm(s, w):
        c = w >> 28
        Rn, Rd, Rm = w >> 16 & 15, w >> 12 & 15, w & 15
        if c == 15:
            if not s.v5:
                raise Undefined
            if w >> 25 & 7 == 5:                        # A4-16
                s.r[14] = s.pc + 4
                s.T, s.next = 1, (s.pc + 8 + (sx(w, 24) << 2) + (w >> 24 & 1) * 2) & M
                return
            if w & 0x0D70F000 == 0x0550F000:            # A4-90 PLD
                return
            raise Undefined
        if not s.cond(c):
            return
        if w & 0x0FFFFFF0 in (0x012FFF10, 0x012FFF30):
            t = s.get(Rm)                               # A4-18: target = Rm, then LR
            if w & 0x20:
                if not s.v5:
                    raise Undefined
                s.r[14] = s.pc + 4
            return s.bx(t)
        k = w >> 25 & 7
        P, U, B, W, L = (w >> b & 1 for b in (24, 23, 22, 21, 20))
        if k == 5:                                      # A4-11
            if P:
                s.r[14] = s.pc + 4
            s.next = (s.pc + 8 + (sx(w, 24) << 2)) & M
        elif k == 4:
            assert not B
            s.block(L, Rn, w & 0xFFFF, P, U, W, False)
        elif k in (2, 3):
            if k == 2:
                x = w & 0xFFF
            else:                                       # A5-23
                n, v = w >> 7 & 31, s.get(Rm)
                x = [v << n & M, v >> n if n else 0,
                     ((v - (1 << 32) if v >> 31 else v) >> (n or 32)) & M,
                     ror(v, n) if n else s.f[2] << 31 | v >> 1][w >> 5 & 3]
            a = s.address(P, U, W, Rn, x, Rd)
            if L:
                v = s.rd(a, 1) if B else s.ldr(a)
                if Rd == 15:
                    s.loaded_pc(v)
                else:
                    s.r[Rd] = v
            else:
                s.wr(a, s.value, 1 if B else 4)         # A4-194: STR ignores the low two bits
            s.back()
        elif k == 0 and w & 0x90 == 0x90:
            sh = w >> 5 & 3
            if not sh:
                assert w & 0x0FB00FF0 == 0x01000090     # A4-212, A4-214
                a = s.r[Rn]
                t = s.rd(a, 1) if B else s.ldr(a)
                s.wr(a, s.r[Rm], 1 if B else 4)
                s.r[Rd] = t
                return
            x = (w >> 4 & 0xF0 | w & 15) if B else s.get(Rm)
            if not B:
                assert not w & 0xF00                    # SBZ
            a = s.address(P, U, W, Rn, x, Rd)
            if L:
                s.r[Rd] = sx(s.rd(a, 1), 8) if sh == 2 else s.half(a, sh == 3)
            elif sh == 1:
                s.strh(a, s.value)
            else:                                       # A4-51, A4-200
                if not s.v5:
                    raise Undefined
                if Rd & 1 or Rd == 14 or a & 7:
                    s.un("ldrd/strd alignment or register")
                if (P == 0 or W) and Rn in (Rd, Rd + 1):
                    s.un("ldrd/strd base")
                if sh == 2 and not B and Rm in (Rd, Rd + 1):
                    s.un("ldrd index")
                if sh == 2:
                    s.r[Rd], s.r[Rd + 1] = s.rd(a, 4), s.rd(a + 4, 4)
                else:
                    s.wr(a, s.r[Rd], 4); s.wr(a + 4, s.r[Rd + 1], 4)
            s.back()
        elif k in (0, 1):
            op, S = w >> 21 & 15, L
            assert not S and op in (4, 13) and not (k == 0 and w & 0x70)     # mov, add; lsl by a constant
            x = ror(w & 255, 2 * (w >> 8 & 15)) if k else s.get(Rm) << (w >> 7 & 31) & M
            v = x if op == 13 else s.get(Rn) + x & M
            if Rd == 15:                                # A2-10
                if v & 3:
                    s.un("mov pc, unaligned")
                s.next = v & ~3
            else:
                s.r[Rd] = v
        else:
            raise Undefined

    def address(s, P, U, W, Rn, x, Rd):                 # A5-20..A5-32, A5-35..A5-40
        base = s.get(Rn)
        moved = (base + x if U else base - x) & M
        s.value = s.get(Rd)
        s.wb = (Rn, moved) if not P or W else None
        if s.wb and Rn == Rd:
            s.un("writeback into rd")
        return moved if P else base

    def back(s):
        if s.wb:
            s.r[s.wb[0]] = s.wb[1]

    def thumb(s, h):
        d, n, m = h & 7, h >> 3 & 7, h >> 6 & 7
        imm5 = h >> 6 & 31
        top = h >> 11
        if top == 0:                                    # LSL (1): A7-64
            v = s.r[n]
            if imm5:
                s.f[2] = v >> (32 - imm5) & 1
            s.r[d] = v = v << imm5 & M
            s.f[0], s.f[1] = v >> 31, int(v == 0)
        elif top in (6, 7):                             # ADD (2), SUB (2)
            r = h >> 8 & 7
            s.r[r] = s.add(s.r[r], h & 255, 0) if top == 6 else s.add(s.r[r], ~(h & 255) & M, 1)
        elif h >> 8 == 0x46:                            # MOV (3): A7-75
            d |= h >> 4 & 8
            v = s.get(h >> 3 & 15)
            assert d != 15
            s.r[d] = v
        elif h >> 8 == 0x47:                            # BX, BLX (2): A7-32, A7-30
            rm = h >> 3 & 15
            t = s.get(rm)
            if h & 0x80:
                if not s.v5:
                    raise Undefined
                s.r[14] = s.pc + 2 | 1
            s.bx(t)
        elif h >> 12 == 5:
            op, a = h >> 9 & 7, s.r[n] + s.r[m] & M
            s.tmem("str strh strb ldrsb ldr ldrh ldrb ldrsh".split()[op], d, a)
        elif 12 <= top <= 17:
            op = "str ldr strb ldrb strh ldrh".split()[top - 12]
            s.tmem(op, d, s.r[n] + imm5 * (4, 4, 1, 1, 2, 2)[top - 12] & M)
        elif top in (24, 25):                           # A7-45, A7-97
            s.block(top & 1, h >> 8 & 7, h & 255, 0, 1, 1, True)
        elif h >> 9 == 0x5A:                            # PUSH: A7-86
            s.block(0, 13, h & 255 | (h >> 8 & 1) << 14, 1, 0, 1, True)
        elif h >> 9 == 0x5E:                            # POP: A7-83
            regs = [k for k in range(8) if h >> k & 1]
            a = s.r[13]
            for r in regs:
                s.r[r] = s.rd(a, 4); a += 4
            if h >> 8 & 1:
                v = s.rd(a, 4); a += 4
                if s.v5:
                    s.bx(v)
                else:
                    s.next = v & ~1
            s.r[13] = a
        elif top == 30:                                 # A7-27
            s.r[14] = (s.pc + 4 + (sx(h, 11) << 12)) & M
        elif top == 31:
            s.next, s.r[14] = (s.r[14] + ((h & 0x7FF) << 1)) & M, s.pc + 2 | 1
        elif top == 29:
            if not s.v5 or h & 1:
                raise Undefined
            s.next, s.r[14] = (s.r[14] + ((h & 0x7FF) << 1)) & 0xFFFFFFFC, s.pc + 2 | 1
            s.T = 0
        else:
            raise Undefined("%04X" % h)

    def tmem(s, op, d, a):
        if op in ("ldr", "str") and a & 3:
            s.un("Thumb word access, unaligned")        # A7-49, A7-100; GBATEK: rotated read, forced align
        if op == "ldr":
            s.r[d] = s.ldr(a)
        elif op == "str":
            s.wr(a, s.r[d], 4)
        elif op == "ldrb":
            s.r[d] = s.rd(a, 1)
        elif op == "strb":
            s.wr(a, s.r[d], 1)
        elif op == "ldrsb":
            s.r[d] = sx(s.rd(a, 1), 8)
        elif op == "strh":
            s.strh(a, s.r[d])
        else:
            s.r[d] = s.half(a, op == "ldrsh")


def assembler():
    with open(os.path.join(ROOT, "ndskit", "recomp", "selftest.py"), encoding="utf-8") as f:
        node = next(n for n in ast.parse(f.read()).body if isinstance(n, ast.ClassDef) and n.name == "Asm")
    space = {"struct": struct, "M32": M, "arm": types.SimpleNamespace(DP_OPS=OPS, COMPARES=("tst", "teq", "cmp", "cmn"))}
    exec(compile(ast.Module([node], []), "Asm", "exec"), space)
    return space["Asm"]


Asm = assembler()


class Run:
    """One case on one CPU from one set of flags: what the evaluator leaves, and what the table expects."""

    def __init__(self, c, cpu, start):
        a = Asm(CODE)
        c.code(a)
        a.align(2 if c.thumb else 4)
        (a.t_bx if c.thumb else a.bx)(14)
        a.align(4, 0x46C0)
        self.labels, code = a.labels, a.assemble()
        self.c, self.start = c, [int(k) for k in start[:4]] + [int(start[4]) if cpu == 9 else 0]
        self.before = [0xB0B0B0B0 + k * 0x01010101 & M for k in range(14)] + [END]
        for r, x in c.regs.items():
            self.before[r] = self.value(x)
        self.memory = self.put({DATA + k: 0xEE for k in range(-AROUND, AROUND)}, c.mem)
        everything = {**self.memory, **{CODE + k: x for k, x in enumerate(code)}}
        kind = Moves if c.mem or c.mem_out or c.name.startswith("switch/") else Sums
        self.p = p = kind(cpu == 9, list(self.before), list(self.start), everything, int(c.thumb), CODE)
        self.stopped = None
        try:
            for _ in range(60):
                if p.pc == END:
                    break
                p.step()
            else:
                self.stopped = "does not return"
        except (Undefined, Unknown, KeyError, AssertionError) as e:         # (a KeyError: an address that is not the case's)
            self.stopped = "%s %s at %08X" % (type(e).__name__, e, p.pc)
        self.regs, self.flags = p.end()
        self.left = {k: everything[k] for k in self.memory}

    def value(self, x):
        return (DATA + x.off if isinstance(x, T.At) else self.labels[x.label] + x.plus if isinstance(x, T.Code) else x) & M

    def put(self, memory, what):
        memory = dict(memory)
        for off, x in what.items():
            for k, b in enumerate(x if isinstance(x, bytes) else struct.pack("<I", self.value(x))):
                assert -AROUND <= off + k < AROUND
                memory[DATA + off + k] = b
        return memory

    def expected(self):
        regs = list(self.before)
        for r, x in self.c.out.items():
            regs[r] = self.value(x)
        return regs, [w if t == "." else int(t) for t, w in zip(self.c.flags, self.start)], self.put(self.memory, self.c.mem_out)

    def wrong(self, regs, flags, memory):
        if self.stopped:
            return [self.stopped]
        bad = ["r%d is %08X, the table has %08X" % (k, x, y) for k, (x, y) in enumerate(zip(self.regs, regs)) if x != y]
        bad += ["%s is %s, the table has %d" % (f, "unpredictable" if x is None else x, y) for f, x, y in zip("NZCVQ", self.flags, flags) if x != y]
        bad += ["%02X at %+d, the table has %02X" % (x, k - DATA, memory[k]) for k, x in self.left.items() if x != memory[k]]
        if getattr(self.p, "taint", 0):
            bad.append("an unpredictable flag is left in r%d" % self.p.tainted)
        return bad

    def spoilt(self):
        """(what is made wrong, the expectation with that alone wrong), for each value the case expects."""
        regs, flags, memory = self.expected()
        for k in range(15):
            yield "r%d" % k, (regs[:k] + [regs[k] ^ 1] + regs[k + 1:], flags, memory)
        for k in range(5):
            yield "NZCVQ"[k], (regs, flags[:k] + [1 - flags[k]] + flags[k + 1:], memory)
        for k in memory:
            yield "memory", (regs, flags, {**memory, k: memory[k] ^ 1})


def main():
    trouble, ran, spoilt, unseen, guessed = [], 0, 0, 0, set()
    for c in T.CASES:
        for cpu in c.cpus:
            who = "ARM%d %s (%s)" % (cpu, c.name, c.source)
            unpredictable = set()
            for start in c.starts:
                r = Run(c, cpu, start)
                ran += 1
                trouble += ["%s, from flags %s: %s" % (who, start, x) for x in r.wrong(*r.expected())]
                unpredictable |= set(r.p.unpredictable)
                for what, other in r.spoilt():
                    spoilt += 1
                    if not r.wrong(*other):
                        unseen += 1
                        trouble.append("%s: %s made wrong, and nobody noticed" % (who, what))
            if unpredictable and not c.source.startswith("GBATEK"):
                trouble.append("%s: unpredictable (%s), and the source does not say so" % (who, "; ".join(sorted(unpredictable))))
            if not unpredictable and c.source.startswith("GBATEK"):
                trouble.append("%s: the manual defines it, and is not named" % who)
            if unpredictable:
                guessed.add(who)
        if c.v5:
            ran += 1
            r = Run(c, 7, c.starts[0])
            if not (r.stopped or "").startswith("Undefined"):
                trouble.append("%s: it runs on the ARMv4T" % c.name)
    print("the table and the manual: %d cases, %d runs; %d cases, by CPU, where the manual says unpredictable and GBATEK is followed" % (len(T.CASES), ran, len(guessed)))
    print("each expected value made wrong: %d, %d of them not noticed" % (spoilt, unseen))
    print("cases: %d run, %d failed, 0 skipped, 0 incomplete" % (ran, len(trouble)))
    print("\n".join(trouble[:60]))
    return bool(trouble)


if __name__ == "__main__":
    sys.exit(main())
