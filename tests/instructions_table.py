"""The edge cases of ARM and Thumb, by hand: what tests/instructions.py runs and holds every model to.

No expected value was read off a run: ndskit's armemu, the recompiled code and the interpreter must all give them. They
were first written from memory; on 26 December 2026 each was checked against the documents by one of two evaluators written
from the manual's pseudo-code alone, which stay as tests/arm_arm.py: no change of this table escapes them. The documents:

    ARM ARM     the ARM Architecture Reference Manual, DDI 0100, issue I (2005): A2 the programmer's model, A3.2 the
                conditions, A4.1 the ARM instructions by name, A5.1 the shifter, A5.2-A5.4 the addresses, A7.1 the Thumb
                ones. The ARM7TDMI is its ARMv4T, the ARM946E-S its ARMv5TE. Issue E is named where the two differ
    GBATEK      "ARM CPU Reference", for what the ARM ARM leaves UNPREDICTABLE and the DS's CPUs do all the same. A case
                that rests on it says so: its value is GBATEK's word, not the architecture's, and only a DS can settle it
    the CPUs    ARM7TDMI DDI 0029G and ARM7DI DDI 0027D; ARM9E-S DDI 0240B; ARM946E-S DDI 0201D

A case runs twice, from all flags clear and from all set, so a flag that is not written shows as well as one written
wrong. Its flags are five letters, N Z C V Q: 0, 1, or `.` for a flag it must leave as it was (the ARM7 has no Q).
Every register a case does not name must keep its value, and so must every byte of memory it does not name."""

BOTH, ARM9, ARM7 = (9, 7), (9,), (7,)


class At:
    """An address in the case's own block of memory: `off` bytes from its middle."""

    def __init__(self, off):
        self.off = off


class Code:
    """The address of a label of the case's program, plus `plus` (1: as Thumb code is pointed to)."""

    def __init__(self, label, plus=0):
        self.label, self.plus = label, plus


class Case:
    def __init__(self, name, source, cpus, code, regs, out, flags=".....", carry=None, mem=None, mem_out=None, thumb=False,
                 starts=None, entries=(), v5=False, known=None):
        self.name, self.source, self.cpus, self.code, self.thumb = name, source, cpus, code, thumb
        self.regs, self.out, self.flags = regs, out, flags
        self.mem, self.mem_out = mem or {}, mem_out or {}         # {offset: bytes, or an address as a word}
        # the flags to start from, NZCVQ: all clear and all set, but for the carry where it is an operand
        self.starts = starts or ["00%d00" % (carry or 0), "11%d11" % (1 if carry is None else carry)]
        self.entries = entries                                    # labels only a register or memory leads to: (name, Thumb?)
        self.v5 = v5                                              # the ARM7 has no such instruction: it must not decode
        self.known = known or {}                                  # {how it is run: why it is wrong there}: a defect not mended yet


CASES = []
SKIPPED = []                    # (name, cpus, why)


def case(name, source, cpus, code, regs, out, flags=".....", **kw):
    CASES.append(Case(name, source, cpus, code, regs, out, flags, **kw))


def skip(name, cpus, why):
    SKIPPED.append((name, cpus, why))


def v5(name, source, code, regs, out, flags=".....", **kw):
    """An instruction only the ARM9 has: the ARM7 must not decode it. For most the ARMv4T calls the encoding undefined; for
    pld, blx to a constant and Thumb's blx to a register it says UNPREDICTABLE, and not decoding them is a rule of ours."""
    case(name, source, ARM9, code, regs, out, flags, v5=True, **kw)


# ---- the conditions (ARM ARM table A3-1, p. A3-4): a row for each, a column for each NZCV from 0000 to 1111 ------------------------
CONDITIONS = {
    "eq": "0000111100001111",    # Z
    "ne": "1111000011110000",
    "cs": "0011001100110011",    # C
    "cc": "1100110011001100",
    "mi": "0000000011111111",    # N
    "pl": "1111111100000000",
    "vs": "0101010101010101",    # V
    "vc": "1010101010101010",
    "hi": "0011000000110000",    # C and not Z
    "ls": "1100111111001111",
    "ge": "1010101001010101",    # N is V
    "lt": "0101010110101010",
    "gt": "1010000001010000",    # not Z, and N is V
    "le": "0101111110101111",
}


def arm_branch(a, cc):
    a.b("met", cond=cc)
    a.bx(14)
    a.label("met")
    a.dp("mov", 0, 0, rm=1)
    a.bx(14)


def thumb_branch(a, cc):
    a.t_b("met", cond=cc)
    a.t_bx(14)
    a.label("met")
    a.t_mov_hi(0, 8)                                              # (a mov that leaves the flags; of two low registers it is unpredictable)
    a.t_bx(14)


for cc, (cond, row) in enumerate(CONDITIONS.items()):
    for k, met in enumerate(row):
        nzcv = format(k, "04b")
        for form, code, thumb in (("mov", lambda a, cc=cc: a.dp("mov", 0, 0, rm=1, cond=cc), False),
                                  ("b", lambda a, cc=cc: arm_branch(a, cc), False),
                                  ("thumb-b", lambda a, cc=cc: thumb_branch(a, cc), True)):
            case("cond/%s-%s/%s" % (form, cond, nzcv), "ARM ARM table A3-1, " + ("A7.1 B (1)" if thumb else "A4.1 B" if form == "b" else "A4.1 MOV"), BOTH, code, {0: 0x55, 1: 0xAA, 8: 0xAA},
                 {0: 0xAA if met == "1" else 0x55}, thumb=thumb, starts=[nzcv + "0"])


# ---- sums and differences: a, b, the carry in, the result, NZCV ----------------------------------------------------
ADD = (
    ("overflow-positive", 0x7FFFFFFF, 1, None, 0x80000000, "1001"),
    ("carry-out", 0xFFFFFFFF, 1, None, 0, "0110"),
    ("zero", 0, 0, None, 0, "0100"),
    ("overflow-negative", 0x80000000, 0x80000000, None, 0, "0111"),
    ("minus-one-twice", 0xFFFFFFFF, 0xFFFFFFFF, None, 0xFFFFFFFE, "1010"),
    ("no-carry", 0x80000000, 0x7FFFFFFF, None, 0xFFFFFFFF, "1000"),
    ("small", 2, 3, None, 5, "0000"),
)
ADC = (
    ("carry-overflows", 0x7FFFFFFF, 0, 1, 0x80000000, "1001"),
    ("carry-to-zero", 0xFFFFFFFF, 0, 1, 0, "0110"),
    ("all-ones", 0xFFFFFFFF, 0xFFFFFFFF, 1, 0xFFFFFFFF, "1010"),
    ("no-carry-in", 0, 0, 0, 0, "0100"),
    ("overflow-negative", 0x80000000, 0xFFFFFFFF, 0, 0x7FFFFFFF, "0011"),
    ("carry-undoes-overflow", 0x80000000, 0xFFFFFFFF, 1, 0x80000000, "1010"),
    ("carry-meets-both", 0x7FFFFFFF, 0x80000000, 1, 0, "0110"),
)
SUB = (                         # C is "no borrow"
    ("borrow", 0, 1, None, 0xFFFFFFFF, "1000"),
    ("overflow-negative", 0x80000000, 1, None, 0x7FFFFFFF, "0011"),
    ("equal", 5, 5, None, 0, "0110"),
    ("overflow-positive", 0x7FFFFFFF, 0xFFFFFFFF, None, 0x80000000, "1001"),
    ("minus-lowest", 0, 0x80000000, None, 0x80000000, "1001"),
    ("nothing", 0, 0, None, 0, "0110"),
    ("small", 7, 3, None, 4, "0010"),
)
SBC = (                         # a - b - (1 - C)
    ("borrow-in", 0, 0, 0, 0xFFFFFFFF, "1000"),
    ("no-borrow-in", 0, 0, 1, 0, "0110"),
    ("borrow-overflows", 0x80000000, 0, 0, 0x7FFFFFFF, "0011"),
    ("equal-borrow-in", 5, 5, 0, 0xFFFFFFFF, "1000"),
    ("borrow-meets-minus-one", 0, 0xFFFFFFFF, 0, 0, "0100"),
    ("overflow-positive", 0x7FFFFFFF, 0xFFFFFFFF, 1, 0x80000000, "1001"),
)


def rotated(v):
    """Whether an ARM instruction can hold v: 8 bits rotated right by an even number."""
    return any((v << r | v >> (32 - r)) & 0xFFFFFFFF < 256 for r in range(0, 32, 2))


for op, rows, turned in (("add", ADD, False), ("adc", ADC, False), ("sub", SUB, False), ("sbc", SBC, False),
                         ("rsb", SUB, True), ("rsc", SBC, True), ("cmp", SUB, False), ("cmn", ADD, False)):
    compare = op in ("cmp", "cmn")
    for name, x, y, carry, result, nzcv in rows:
        n, m = (y, x) if turned else (x, y)                       # rsb, rsc: the second operand less the first
        src, regs = "ARM ARM A4.1 " + op.upper(), {0: 0x55, 1: n, 2: m}
        out = {} if compare else {0: result}
        full = "%s/%s" % (op if compare else op + "s", name)
        case(full, src, BOTH, lambda a, op=op: a.dp(op, 0, 1, rm=2, s=True), regs, out, nzcv + ".", carry=carry)
        if rotated(m):
            case(full + "/imm", src, BOTH, lambda a, op=op, m=m: a.dp(op, 0, 1, imm=m, s=True), regs, out, nzcv + ".", carry=carry)
        if not compare:
            case("%s/%s/no-s" % (op, name), src, BOTH, lambda a, op=op: a.dp(op, 0, 1, rm=2), regs, out, carry=carry)
        # Thumb
        src, regs = "ARM ARM A7.1 " + op.upper(), {0: x, 1: y}
        full = "thumb-" + full
        if op in ("adc", "sbc", "cmp", "cmn"):
            case(full, src + (" (2)" if op == "cmp" else ""), BOTH, lambda a, op=op: a.t_alu(op, 0, 1), regs, out, nzcv + ".", carry=carry, thumb=True)
        if op in ("add", "sub"):
            minus = op == "sub"
            case(full, src + " (3)", BOTH, lambda a, minus=minus: a.t_add3(2, 0, rm=1, sub=minus), regs, {2: result}, nzcv + ".", thumb=True)
            if y < 8:
                case(full + "/imm3", src + " (1)", BOTH, lambda a, minus=minus, y=y: a.t_add3(2, 0, imm=y, sub=minus), regs, {2: result},
                     nzcv + ".", thumb=True)
            if y < 256:
                case(full + "/imm8", src + " (2)", BOTH, lambda a, minus=minus, y=y: (a.t_subi if minus else a.t_addi)(0, y), regs, out,
                     nzcv + ".", thumb=True)
        if op == "add":
            case("thumb-add-high/" + name, "ARM ARM A7.1 ADD (4)", BOTH, lambda a: a.t_add_hi(8, 9), {8: x, 9: y}, {8: result}, thumb=True)
        if op == "cmp":
            case("thumb-cmp-high/" + name, "ARM ARM A7.1 CMP (3)", BOTH, lambda a: a.t_cmp_hi(8, 9), {8: x, 9: y}, {}, nzcv + ".", thumb=True)
            if y < 256:
                case(full + "/imm8", "ARM ARM A7.1 CMP (1)", BOTH, lambda a, y=y: a.t_cmpi(0, y), regs, {}, nzcv + ".", thumb=True)

for name, x, result, nzcv in (("one", 1, 0xFFFFFFFF, "1000"), ("zero", 0, 0, "0110"), ("lowest", 0x80000000, 0x80000000, "1001"),
                              ("minus-one", 0xFFFFFFFF, 1, "0000")):
    case("thumb-negs/" + name, "ARM ARM A7.1 NEG", BOTH, lambda a: a.t_alu("neg", 0, 1), {0: 0x55, 1: x}, {0: result}, nzcv + ".", thumb=True)
case("adds/shifter-carry-not-used", "ARM ARM A4.1 ADD", BOTH, lambda a: a.dp("add", 0, 1, rm=2, s=True, shift="lsl", amount=1),
     {1: 0, 2: 0x80000001}, {0: 2}, "0000.")
case("adcs/rrx-and-carry", "ARM ARM A4.1 ADC, A5.1.13", BOTH, lambda a: a.dp("adc", 0, 1, rm=2, s=True, shift="ror", amount=0),
     {1: 0, 2: 0x80000001}, {0: 0xC0000001}, "1000.", carry=1)     # both the operand and the sum take the carry

# ---- shifts of 0x80000001 (ARM ARM A5.1.5 to A5.1.13): the amount, the result, N Z and the shifter's carry (`.`: C stays) -----------
V = 0x80000001
SHIFT = {(kind, by): "ARM ARM A5.1.%d" % (5 + 2 * k + by) for k, kind in enumerate(("lsl", "lsr", "asr", "ror")) for by in (0, 1)}  # by a constant, a register
BY_REGISTER = (                 # only the lowest byte of the register counts
    ("lsl", 0, V, "10."), ("lsl", 1, 2, "001"), ("lsl", 31, 0x80000000, "100"), ("lsl", 32, 0, "011"), ("lsl", 33, 0, "010"),
    ("lsl", 255, 0, "010"), ("lsl", 0x100, V, "10."), ("lsl", 0x101, 2, "001"),
    ("lsr", 0, V, "10."), ("lsr", 1, 0x40000000, "001"), ("lsr", 31, 1, "000"), ("lsr", 32, 0, "011"), ("lsr", 33, 0, "010"),
    ("lsr", 255, 0, "010"), ("lsr", 0x100, V, "10."),
    ("asr", 0, V, "10."), ("asr", 1, 0xC0000000, "101"), ("asr", 31, 0xFFFFFFFF, "100"), ("asr", 32, 0xFFFFFFFF, "101"),
    ("asr", 33, 0xFFFFFFFF, "101"), ("asr", 255, 0xFFFFFFFF, "101"), ("asr", 0x100, V, "10."),
    ("ror", 0, V, "10."), ("ror", 1, 0xC0000000, "101"), ("ror", 31, 3, "000"), ("ror", 32, V, "101"), ("ror", 33, 0xC0000000, "101"),
    ("ror", 64, V, "101"), ("ror", 0x100, V, "10."),
)
for kind, n, result, nzc in BY_REGISTER:
    name = "%s-by-register/%s" % (kind, n if n < 256 else hex(n))
    case(name, SHIFT[kind, 1], BOTH, lambda a, kind=kind: a.dp("mov", 0, 0, rm=1, shift=kind, rs=2, s=True), {0: 0x55, 1: V, 2: n},
         {0: result}, nzc + "..")
    case(name + "/no-s", SHIFT[kind, 1], BOTH, lambda a, kind=kind: a.dp("mov", 0, 0, rm=1, shift=kind, rs=2), {0: 0x55, 1: V, 2: n},
         {0: result})
    case("thumb-" + name, "ARM ARM A7.1 " + kind.upper() + (" (2)" if kind != "ror" else ""), BOTH, lambda a, kind=kind: a.t_alu(kind, 0, 1), {0: V, 1: n}, {0: result},
         nzc + "..", thumb=True)
case("asr-by-register/32-positive", SHIFT["asr", 1], BOTH, lambda a: a.dp("mov", 0, 0, rm=1, shift="asr", rs=2, s=True),
     {1: 0x7FFFFFFF, 2: 32}, {0: 0}, "010..")

BY_CONSTANT = (                 # the amount as written: 32 (lsr, asr) is encoded as 0, and so is ror's rrx
    ("lsl", 0, V, "10."), ("lsl", 1, 2, "001"), ("lsl", 31, 0x80000000, "100"),
    ("lsr", 1, 0x40000000, "001"), ("lsr", 31, 1, "000"), ("lsr", 32, 0, "011"),
    ("asr", 1, 0xC0000000, "101"), ("asr", 31, 0xFFFFFFFF, "100"), ("asr", 32, 0xFFFFFFFF, "101"),
    ("ror", 1, 0xC0000000, "101"), ("ror", 31, 3, "000"),
)
for kind, n, result, nzc in BY_CONSTANT:
    name = "%s-by-constant/%d" % (kind, n)
    case(name, SHIFT[kind, 0], BOTH, lambda a, kind=kind, n=n: a.dp("mov", 0, 0, rm=1, shift=kind, amount=n, s=True), {0: 0x55, 1: V},
         {0: result}, nzc + "..")
    case(name + "/no-s", SHIFT[kind, 0], BOTH, lambda a, kind=kind, n=n: a.dp("mov", 0, 0, rm=1, shift=kind, amount=n), {0: 0x55, 1: V},
         {0: result})
    if kind != "ror":
        case("thumb-" + name, "ARM ARM A7.1 " + kind.upper() + " (1)", BOTH, lambda a, kind=kind, n=n: a.t_shift(kind, 0, 1, n), {0: 0x55, 1: V},
             {0: result}, nzc + "..", thumb=True)
for name, v, carry, result, nzc in (("carry-clear", V, 0, 0x40000000, "001"), ("carry-set", V, 1, 0xC0000000, "101"),
                                    ("even", 2, 1, 0x80000001, "100"), ("one-to-zero", 1, 0, 0, "011")):
    case("rrx/" + name, "ARM ARM A5.1.13", BOTH, lambda a: a.dp("mov", 0, 0, rm=1, shift="ror", amount=0, s=True), {0: 0x55, 1: v},
         {0: result}, nzc + "..", carry=carry)
    case("rrx/%s/no-s" % name, "ARM ARM A5.1.13", BOTH, lambda a: a.dp("mov", 0, 0, rm=1, shift="ror", amount=0), {0: 0x55, 1: v},
         {0: result}, carry=carry)

# ---- logic: V stays, C is the shifter's ------------------------------------------------------------------------------
for op, name, x, y, result, nz in (
        ("and", "zero", 0xFFFF0000, 0x0000FFFF, 0, "01"), ("and", "negative", 0xF0000000, 0x80000000, 0x80000000, "10"),
        ("and", "plain", 0xFF, 0x3C, 0x3C, "00"),
        ("eor", "zero", 0xAAAAAAAA, 0xAAAAAAAA, 0, "01"), ("eor", "all-ones", 0x55555555, 0xAAAAAAAA, 0xFFFFFFFF, "10"),
        ("orr", "zero", 0, 0, 0, "01"), ("orr", "negative", 0x80000000, 1, 0x80000001, "10"),
        ("bic", "zero", 0xFFFFFFFF, 0xFFFFFFFF, 0, "01"), ("bic", "negative", 0xFFFFFFFF, 0x7FFFFFFF, 0x80000000, "10"),
        ("tst", "zero", 0xFFFF0000, 0x0000FFFF, None, "01"), ("tst", "negative", 0xF0000000, 0x80000000, None, "10"),
        ("teq", "zero", 0xAAAAAAAA, 0xAAAAAAAA, None, "01"), ("teq", "negative", 0x55555555, 0xAAAAAAAA, None, "10"),
        ("mov", "zero", 0x55, 0, 0, "01"), ("mov", "negative", 0x55, 0x80000000, 0x80000000, "10"),
        ("mvn", "zero", 0x55, 0xFFFFFFFF, 0, "01"), ("mvn", "all-ones", 0x55, 0, 0xFFFFFFFF, "10")):
    compare, rn = result is None, 0 if op in ("mov", "mvn") else 1
    full, src = "%s/%s" % (op if compare else op + "s", name), "ARM ARM A4.1 " + op.upper()
    case(full, src, BOTH, lambda a, op=op, rn=rn: a.dp(op, 0, rn, rm=2, s=True), {0: 0x55, 1: x, 2: y},
         {} if compare else {0: result}, nz + "...")
    if not compare:
        case("%s/%s/no-s" % (op, name), src, BOTH, lambda a, op=op, rn=rn: a.dp(op, 0, rn, rm=2), {0: 0x55, 1: x, 2: y}, {0: result})
    if op not in ("teq", "mov"):
        case("thumb-" + full, "ARM ARM A7.1 " + op.upper(), BOTH, lambda a, op=op: a.t_alu(op, 0, 1), {0: x, 1: y},
             {} if compare else {0: result}, nz + "...", thumb=True)
CONSTANT = "ARM ARM A5.1.3, a constant's carry"                   # bit 31 when the constant is rotated, else C stays
case("movs-constant/zero", CONSTANT, BOTH, lambda a: a.dp("mov", 0, 0, imm=0, s=True), {0: 0x55}, {0: 0}, "01...")
case("movs-constant/top-bit", CONSTANT, BOTH, lambda a: a.dp("mov", 0, 0, imm=0x80000000, s=True), {0: 0x55}, {0: 0x80000000}, "101..")
case("movs-constant/rotated-low", CONSTANT, BOTH, lambda a: a.dp("mov", 0, 0, imm=0x100, s=True), {0: 0x55}, {0: 0x100}, "000..")
case("movs-constant/4-rotated-by-30", CONSTANT, BOTH, lambda a: a.word(0xE3B00F01), {0: 0x55}, {0: 4}, "000..")
case("ands-constant/not-rotated", CONSTANT, BOTH, lambda a: a.dp("and", 0, 1, imm=0xFF, s=True), {0: 0x55, 1: 0x1234}, {0: 0x34}, "00...")
case("ands-constant/rotated", CONSTANT, BOTH, lambda a: a.dp("and", 0, 1, imm=0xFF000000, s=True), {0: 0x55, 1: 0x12345678}, {0: 0x12000000},
     "001..")
case("tst-constant/top-bit", CONSTANT, BOTH, lambda a: a.dp("tst", 0, 1, imm=0x80000000), {1: 1}, {}, "011..")
case("mvns-constant/rotated", CONSTANT, BOTH, lambda a: a.dp("mvn", 0, 0, imm=0xFF000000, s=True), {0: 0x55}, {0: 0x00FFFFFF}, "001..")
case("ands/shifted-operand", "ARM ARM A4.1 AND, A5.1.5", BOTH, lambda a: a.dp("and", 0, 1, rm=2, s=True, shift="lsl", amount=1),
     {1: 0xFFFFFFFF, 2: 0x80000000}, {0: 0}, "011..")
case("thumb-movs/zero", "ARM ARM A7.1 MOV (1)", BOTH, lambda a: a.t_movi(0, 0), {0: 0x55}, {0: 0}, "01...", thumb=True)
case("thumb-movs/255", "ARM ARM A7.1 MOV (1)", BOTH, lambda a: a.t_movi(0, 255), {0: 0x55}, {0: 255}, "00...", thumb=True)
case("thumb-movs/low-registers", "ARM ARM A7.1 MOV (2)", BOTH, lambda a: a.t_add3(0, 1, imm=0), {0: 0x55, 1: 0x80000000},
     {0: 0x80000000}, "1000.", thumb=True)                        # it is add rd, rn, #0: C and V are cleared
case("thumb-mov-high/no-flags", "ARM ARM A7.1 MOV (3)", BOTH, lambda a: a.t_mov_hi(8, 1), {1: 0x80000000, 8: 0x55}, {8: 0x80000000}, thumb=True)


# ---- multiplies --------------------------------------------------------------------------------------------------------
def arm7_carry(a, v=True):
    """C, and after a long multiply V (`v`): the ARMv4T leaves them undefined after a multiply that sets the flags. Made 0
    through r12, so nothing here says what they were. r12 is 0 after. (V after mul and mla stays: A4.1 MUL, MLA.)"""
    a.mrs(12)
    a.dp("bic", 12, 12, imm=0x30000000 if v else 0x20000000)
    a.msr(8, rm=12)
    a.dp("mov", 12, 0, imm=0)


def multiply(name, op, regs, out, nz, **fields):
    """`op`s: N and Z on both CPUs; C stays on the ARM9 alone, and so does V of a long one. And the form without s."""
    src, long = "ARM ARM A4.1 " + op.upper(), op not in ("mul", "mla")

    def on_arm7(a):
        a.mul(op, s=True, **fields)
        arm7_carry(a, long)
    case("%ss/%s" % (op, name), src, ARM9, lambda a: a.mul(op, s=True, **fields), regs, out, nz + "...")
    case("%ss/%s" % (op, name), src, ARM7, on_arm7, regs, {**out, 12: 0}, nz + ("00." if long else "0.."))
    case("%s/%s/no-s" % (op, name), src, BOTH, lambda a: a.mul(op, **fields), regs, out)


multiply("zero", "mul", {1: 0x10000, 2: 0x10000}, {0: 0}, "01", rd=0, rm=1, rs=2)
multiply("negative", "mul", {1: 0xFFFFFFFF, 2: 1}, {0: 0xFFFFFFFF}, "10", rd=0, rm=1, rs=2)
multiply("minus-one-squared", "mul", {1: 0xFFFFFFFF, 2: 0xFFFFFFFF}, {0: 1}, "00", rd=0, rm=1, rs=2)
multiply("sum-wraps", "mla", {1: 0xFFFFFFFF, 2: 1, 3: 1}, {0: 0}, "01", rd=0, rm=1, rs=2, rn=3)
multiply("negative", "mla", {1: 2, 2: 3, 3: 0x7FFFFFFF}, {0: 0x80000005}, "10", rd=0, rm=1, rs=2, rn=3)
LONG = dict(rd=1, rn=0, rm=2, rs=3)                               # r1:r0
multiply("largest", "umull", {2: 0xFFFFFFFF, 3: 0xFFFFFFFF}, {1: 0xFFFFFFFE, 0: 1}, "10", **LONG)
multiply("low-word-zero", "umull", {2: 0x80000000, 3: 2}, {1: 1, 0: 0}, "00", **LONG)       # Z is of all 64 bits
multiply("bit-31-is-no-sign", "umull", {2: 0x80000000, 3: 1}, {1: 0, 0: 0x80000000}, "00", **LONG)
multiply("zero", "umull", {2: 0, 3: 0xFFFFFFFF}, {1: 0, 0: 0}, "01", **LONG)
multiply("lowest-squared", "smull", {2: 0x80000000, 3: 0x80000000}, {1: 0x40000000, 0: 0}, "00", **LONG)
multiply("minus-one-squared", "smull", {2: 0xFFFFFFFF, 3: 0xFFFFFFFF}, {1: 0, 0: 1}, "00", **LONG)
multiply("negative", "smull", {2: 0xFFFFFFFF, 3: 1}, {1: 0xFFFFFFFF, 0: 0xFFFFFFFF}, "10", **LONG)
multiply("carry-between-words", "umlal", {0: 0xFFFFFFFF, 1: 5, 2: 1, 3: 1}, {1: 6, 0: 0}, "00", **LONG)
multiply("wraps", "umlal", {0: 0xFFFFFFFF, 1: 0xFFFFFFFF, 2: 0xFFFFFFFF, 3: 0xFFFFFFFF}, {1: 0xFFFFFFFE, 0: 0}, "10", **LONG)
multiply("to-zero", "smlal", {0: 1, 1: 0, 2: 0xFFFFFFFF, 3: 1}, {1: 0, 0: 0}, "01", **LONG)
multiply("negative", "smlal", {0: 0, 1: 0, 2: 0xFFFFFFFF, 3: 1}, {1: 0xFFFFFFFF, 0: 0xFFFFFFFF}, "10", **LONG)


def thumb_mul_arm7(a):
    a.t_alu("mul", 0, 1)
    a.align(4, 0x46C0)
    a.t_bx(15)                                                    # on in ARM, where the flags can be written
    a.half(0x46C0)
    arm7_carry(a, False)
    a.bx(14)


for name, x, y, result, nz in (("zero", 0x10000, 0x10000, 0, "01"), ("negative", 0xFFFFFFFF, 1, 0xFFFFFFFF, "10")):
    case("thumb-muls/" + name, "ARM ARM A7.1 MUL", ARM9, lambda a: a.t_alu("mul", 0, 1), {0: x, 1: y}, {0: result}, nz + "...", thumb=True)
    case("thumb-muls/" + name, "ARM ARM A7.1 MUL", ARM7, thumb_mul_arm7, {0: x, 1: y}, {0: result, 12: 0}, nz + "0..", thumb=True)
skip("muls/carry", ARM7, "C after a multiply that sets the flags is unpredictable on the ARMv4T (ARM ARM A4.1 MUL)")
skip("umulls/carry-and-overflow", ARM7, "C and V after a long multiply that sets the flags are unpredictable on the ARMv4T (A4.1 UMULL)")
skip("mul/rd-is-rm", BOTH, "unpredictable in issue E of the ARM ARM (A4.1.33); issue I (p. A4-81) says that it was described so, and is not known to matter")
skip("umull/one-register-for-both-words", BOTH, "unpredictable (ARM ARM A4.1 UMULL)")

# ---- the ARMv5TE's saturating and 16-bit arithmetic: the ARM9 alone --------------------------------------------------
for name, op, m, n, result, q in (
        ("above", "qadd", 0x7FFFFFFF, 1, 0x7FFFFFFF, "1"), ("below", "qadd", 0x80000000, 0xFFFFFFFF, 0x80000000, "1"),
        ("just-fits", "qadd", 0x7FFFFFFE, 1, 0x7FFFFFFF, "."), ("lowest-fits", "qadd", 0x80000001, 0xFFFFFFFF, 0x80000000, "."),
        ("below", "qsub", 0x80000000, 1, 0x80000000, "1"), ("minus-lowest", "qsub", 0, 0x80000000, 0x7FFFFFFF, "1"),
        ("fits", "qsub", 0, 1, 0xFFFFFFFF, "."),
        ("doubling-only", "qdadd", 0xFFFFFFFF, 0x40000000, 0x7FFFFFFE, "1"), ("fits", "qdadd", 1, 3, 7, "."),
        ("both", "qdadd", 1, 0x7FFFFFFF, 0x7FFFFFFF, "1"),
        ("doubling-only", "qdsub", 0xFFFFFFFF, 0x80000000, 0x7FFFFFFF, "1"), ("sum-only", "qdsub", 0, 0xC0000000, 0x7FFFFFFF, "1"),
        ("fits", "qdsub", 1, 3, 0xFFFFFFFB, ".")):
    v5("%s/%s" % (op, name), "ARM ARM A4.1 " + op.upper(), lambda a, op=op: a.qarith(op, 0, 1, 2), {1: m, 2: n}, {0: result}, "...." + q)


def q_stays(a):
    a.qarith("qadd", 0, 1, 2)                                     # saturates
    a.qarith("qadd", 3, 2, 2)                                     # does not


v5("qadd/q-stays-set", "ARM ARM A4.1 QADD (it only ever sets Q); issue E, A10.4: \"The Q flag is sticky\"", q_stays, {1: 0x7FFFFFFF, 2: 1}, {0: 0x7FFFFFFF, 3: 2}, "....1")
case("msr/clears-q", "ARM ARM A4.1 MSR", ARM9, lambda a: a.msr(8, imm=0), {}, {}, "00000")
HALVES = {1: 0x00020003, 2: 0x00050007}
for xy, result in (("bb", 21), ("bt", 15), ("tb", 14), ("tt", 10)):
    v5("smul%s/which-halves" % xy, "ARM ARM A4.1 SMUL<x><y>", lambda a, op="smul" + xy: a.dsp(op, 0, 1, 2), HALVES, {0: result})
    v5("smla%s/which-halves" % xy, "ARM ARM A4.1 SMLA<x><y>", lambda a, op="smla" + xy: a.dsp(op, 0, 1, 2, 3), {**HALVES, 3: 100}, {0: result + 100})
    v5("smlal%s/which-halves" % xy, "ARM ARM A4.1 SMLAL<x><y>", lambda a, op="smlal" + xy: a.dsp(op, 4, 1, 2, 3),
       {**HALVES, 3: 0xFFFFFFFF, 4: 8}, {3: result - 1, 4: 9})
v5("smulbb/lowest-squared", "ARM ARM A4.1 SMUL<x><y>", lambda a: a.dsp("smulbb", 0, 1, 2), {1: 0x8000, 2: 0x8000}, {0: 0x40000000})
v5("smultb/negative", "ARM ARM A4.1 SMUL<x><y>", lambda a: a.dsp("smultb", 0, 1, 2), {1: 0xFFFF0001, 2: 0x7FFF}, {0: 0xFFFF8001})
v5("smlabb/overflow-wraps", "ARM ARM A4.1 SMLA<x><y>", lambda a: a.dsp("smlabb", 0, 1, 2, 3), {1: 0x8000, 2: 0x8000, 3: 0x40000000},
   {0: 0x80000000}, "....1")
v5("smlalbb/negative", "ARM ARM A4.1 SMLAL<x><y>", lambda a: a.dsp("smlalbb", 4, 1, 2, 3), {1: 0xFFFF, 2: 1, 3: 0, 4: 0},
   {3: 0xFFFFFFFF, 4: 0xFFFFFFFF})
v5("smulwb/lowest-squared", "ARM ARM A4.1 SMULW<y>", lambda a: a.dsp("smulwb", 0, 1, 2), {1: 0x80000000, 2: 0x8000}, {0: 0x40000000})
v5("smulwb/rounds-down", "ARM ARM A4.1 SMULW<y>", lambda a: a.dsp("smulwb", 0, 1, 2), {1: 0xFFFFFFFF, 2: 1}, {0: 0xFFFFFFFF})
v5("smulwt/top-half", "ARM ARM A4.1 SMULW<y>", lambda a: a.dsp("smulwt", 0, 1, 2), {1: 0x00030000, 2: 0x00050007}, {0: 15})
v5("smlawb/overflow-wraps", "ARM ARM A4.1 SMLAW<y>", lambda a: a.dsp("smlawb", 0, 1, 2, 3), {1: 0x80000000, 2: 0x8000, 3: 0x40000000},
   {0: 0x80000000}, "....1")
v5("smlawt/top-half", "ARM ARM A4.1 SMLAW<y>", lambda a: a.dsp("smlawt", 0, 1, 2, 3), {1: 0x00030000, 2: 0x00050007, 3: 1}, {0: 16})
for v, n in ((0, 32), (1, 31), (0xFFFF, 16), (0x7FFFFFFF, 1), (0x80000000, 0)):
    v5("clz/%X" % v, "ARM ARM A4.1 CLZ", lambda a: a.clz(0, 1), {1: v}, {0: n})

# ---- loads: alignment and signs ------------------------------------------------------------------------------------------
WORD = {0: b"\x11\x22\x33\x44\x55\x66\x77\x88"}                   # the word 0x44332211
A41, A71 = "ARM ARM A4.1 ", "ARM ARM A7.1 "
ROTATED = "GBATEK, Mis-aligned LDR,SWP (rotated read)"           # Thumb's is unpredictable in the ARM ARM (A7.1 LDR); ARM's is defined
for off, value in enumerate((0x44332211, 0x11443322, 0x22114433, 0x33221144)):
    case("ldr/unaligned-%d" % off, A41 + "LDR", BOTH, lambda a: a.mem(True, 0, 1), {1: At(off)}, {0: value}, mem=WORD)
    case("thumb-ldr/unaligned-%d" % off, ROTATED if off else A71 + "LDR (1)", BOTH, lambda a: a.t_memi("ldr", 0, 1, 0), {1: At(off)}, {0: value}, mem=WORD, thumb=True)
    case("thumb-ldr-register/unaligned-%d" % off, ROTATED if off else A71 + "LDR (2)", BOTH, lambda a: a.t_mem("ldr", 0, 1, 2), {1: At(0), 2: off}, {0: value}, mem=WORD,
         thumb=True)
    case("ldrb/byte-%d" % off, A41 + "LDRB", BOTH, lambda a: a.mem(True, 0, 1, byte=True), {1: At(off)}, {0: 0x11 * (off + 1)}, mem=WORD)
    case("swp/unaligned-%d" % off, A41 + "SWP", BOTH, lambda a: a.swp(0, 2, 1), {1: At(off), 2: 0xCAFEF00D}, {0: value}, mem=WORD,
         mem_out={0: b"\x0D\xF0\xFE\xCA"})
    case("swpb/byte-%d" % off, A41 + "SWPB", BOTH, lambda a: a.swp(0, 2, 1, byte=True), {1: At(off), 2: 0xCAFEF0AB}, {0: 0x11 * (off + 1)},
         mem=WORD, mem_out={off: b"\xAB"})
# Unpredictable in the ARM ARM (A4.1 and A7.1 LDRH, LDRSH). The ARM9's value is in DDI 0240B, table 3-10, as well; the ARM7's is
# GBATEK's alone, and DDI 0029G, table 3-7, shows no rotation: to be tried on a DS.
UNALIGNED = "GBATEK, Mis-aligned LDRH and LDRSH"
for form, code, thumb in (("ldrh", lambda a: a.half_mem("ldrh", 0, 1), False), ("thumb-ldrh", lambda a: a.t_memi("ldrh", 0, 1, 0), True)):
    case(form + "/aligned", A71 + "LDRH (1)" if thumb else A41 + "LDRH", BOTH, code, {1: At(0)}, {0: 0x2211}, mem=WORD, thumb=thumb)
    case(form + "/unaligned-1", UNALIGNED, ARM9, code, {1: At(1)}, {0: 0x2211}, mem=WORD, thumb=thumb)
    case(form + "/unaligned-1", UNALIGNED, ARM7, code, {1: At(1)}, {0: 0x11000022}, mem=WORD, thumb=thumb)
SIGNED = {0: b"\x34\x92"}
for form, code, thumb in (("ldrsh", lambda a: a.half_mem("ldrsh", 0, 1, rm=2), False), ("thumb-ldrsh", lambda a: a.t_mem("ldrsh", 0, 1, 2), True)):
    case(form + "/unaligned-1", UNALIGNED, ARM9, code, {1: At(1), 2: 0}, {0: 0xFFFF9234}, mem=SIGNED, thumb=thumb)
    case(form + "/unaligned-1", UNALIGNED, ARM7, code, {1: At(1), 2: 0}, {0: 0xFFFFFF92}, mem=SIGNED, thumb=thumb)
for op, data, value in (("ldrsb", b"\x7F", 0x7F), ("ldrsb", b"\x80", 0xFFFFFF80), ("ldrsh", b"\xFF\x7F", 0x7FFF), ("ldrsh", b"\x00\x80", 0xFFFF8000),
                        ("ldrh", b"\x00\x80", 0x8000)):
    name = "%s/%X" % (op, int.from_bytes(data, "little"))
    case(name, A41 + op.upper(), BOTH, lambda a, op=op: a.half_mem(op, 0, 1), {1: At(0)}, {0: value}, mem={0: data})
    case("thumb-" + name, A71 + op.upper(), BOTH, lambda a, op=op: a.t_mem(op, 0, 1, 2), {1: At(0), 2: 0}, {0: value}, mem={0: data}, thumb=True)
case("ldrb/80-has-no-sign", A41 + "LDRB", BOTH, lambda a: a.mem(True, 0, 1, byte=True), {1: At(0)}, {0: 0x80}, mem={0: b"\x80"})

# ---- stores: the bytes around stay ---------------------------------------------------------------------------------------
STORED = {0: 0xA1B2C3D4}
FORCED = "GBATEK, Mis-aligned STR and STRH (forced align)"         # STRH's is unpredictable in the ARM ARM; STR's is defined
for off in range(4):
    case("str/unaligned-%d" % off, A41 + "STR", BOTH, lambda a: a.mem(False, 0, 1), {**STORED, 1: At(off)}, {},
         mem_out={0: b"\xD4\xC3\xB2\xA1"})
    case("strb/byte-%d" % off, A41 + "STRB", BOTH, lambda a: a.mem(False, 0, 1, byte=True), {**STORED, 1: At(off)}, {}, mem_out={off: b"\xD4"})
    case("strh/offset-%d" % off, A41 + "STRH" if off % 2 == 0 else FORCED, BOTH, lambda a: a.half_mem("strh", 0, 1), {**STORED, 1: At(off)}, {},
         mem_out={off & 2: b"\xD4\xC3"})
for op, data in (("str", b"\xD4\xC3\xB2\xA1"), ("strh", b"\xD4\xC3"), ("strb", b"\xD4")):
    case("thumb-%s/neighbours" % op, A71 + op.upper(), BOTH, lambda a, op=op: a.t_memi(op, 0, 1, 4), {**STORED, 1: At(0)}, {}, mem_out={4: data}, thumb=True)
    case("thumb-%s-register/neighbours" % op, A71 + op.upper(), BOTH, lambda a, op=op: a.t_mem(op, 0, 1, 2), {**STORED, 1: At(0), 2: 4}, {},
         mem_out={4: data}, thumb=True)
case("str/the-base-itself", A41 + "STR", BOTH, lambda a: a.mem(False, 1, 1), {1: At(0)}, {}, mem_out={0: At(0)})
case("ldr/into-its-base", A41 + "LDR", BOTH, lambda a: a.mem(True, 1, 1), {1: At(0)}, {1: 0x44332211}, mem=WORD)
skip("str/pc", BOTH, "what is stored, 8 or 12 past the instruction, is implementation defined (ARM ARM A2.4.3)")

# ---- the addresses: offset, before, after, written back or not (ARM ARM A5.2, A5.3) ------------------------------------
AROUND = {-16: b"".join(bytes([k]) * 4 for k in range(0x10, 0x19))}     # the words 10101010 ... 18181818 from -16 to +16


def word(off):
    return 0x01010101 * (0x14 + off // 4)


ADDRESSES = (                   # name, the arguments of Asm.mem or mem_reg, r2, where, the base after
    ("offset-up", dict(off=4), None, 4, 0), ("offset-down", dict(off=-4), None, -4, 0),
    ("before-up", dict(off=8, wb=True), None, 8, 8), ("before-down", dict(off=-8, wb=True), None, -8, -8),
    ("after-up", dict(off=4, pre=False), None, 0, 4), ("after-down", dict(off=-4, pre=False), None, 0, -4),
    ("register-up", dict(rm=2), 4, 4, 0), ("register-down", dict(rm=2, up=False), 4, -4, 0),
    ("register-before-down", dict(rm=2, up=False, wb=True), 8, -8, -8), ("register-after-up", dict(rm=2, pre=False), 12, 0, 12),
    ("register-lsl-2", dict(rm=2, amount=2), 3, 12, 0), ("register-before-lsl-2", dict(rm=2, amount=2, up=False, wb=True), 3, -12, -12),
    ("register-lsr-32", dict(rm=2, shift="lsr"), 0x80000004, 0, 0),              # encoded as lsr #0: the offset is 0
    ("register-asr-1", dict(rm=2, shift="asr", amount=1), 0xFFFFFFF0, -8, 0),
    ("register-ror-30", dict(rm=2, shift="ror", amount=30), 2, 8, 0),
    ("register-rrx", dict(rm=2, shift="ror"), 8, 4, 0),                          # with C clear
)
for name, how, index, where, after in ADDRESSES:
    fn, src = "mem_reg" if "rm" in how else "mem", "ARM ARM A5.2"
    regs = {1: At(0)} if index is None else {1: At(0), 2: index}
    base = {1: At(after)} if after else {}
    kw = dict(carry=0) if name == "register-rrx" else {}
    case("ldr/" + name, src, BOTH, lambda a, fn=fn, how=how: getattr(a, fn)(True, 0, 1, **how), regs, {0: word(where), **base}, mem=AROUND, **kw)
    case("str/" + name, src, BOTH, lambda a, fn=fn, how=how: getattr(a, fn)(False, 0, 1, **how), {**regs, **STORED}, base, mem=AROUND,
         mem_out={where: b"\xD4\xC3\xB2\xA1"}, **kw)
    case("ldrb/" + name, src, BOTH, lambda a, fn=fn, how=how: getattr(a, fn)(True, 0, 1, byte=True, **how), regs, {0: word(where) & 0xFF, **base},
         mem=AROUND, **kw)
    if "shift" in how or "amount" in how:
        continue                                                  # the halfword forms do not shift
    for op, value in (("ldrh", word(where) & 0xFFFF), ("ldrsh", word(where) & 0xFFFF), ("ldrsb", word(where) & 0xFF)):
        case("%s/%s" % (op, name), "ARM ARM A5.3", BOTH, lambda a, op=op, how=how: a.half_mem(op, 0, 1, **how), regs, {0: value, **base}, mem=AROUND)
    case("strh/" + name, "ARM ARM A5.3", BOTH, lambda a, how=how: a.half_mem("strh", 0, 1, **how), {**regs, **STORED}, base, mem=AROUND,
         mem_out={where: b"\xD4\xC3"})
for name, how, index, where, after in (
        ("offset-up", dict(off=8), None, 8, 0), ("offset-down", dict(off=-16), None, -16, 0),
        ("before-up", dict(off=8, wb=True), None, 8, 8), ("before-down", dict(off=-8, wb=True), None, -8, -8),
        ("after-up", dict(off=8, pre=False), None, 0, 8), ("after-down", dict(off=-8, pre=False), None, 0, -8),
        ("register-down", dict(rm=2, up=False), 8, -8, 0), ("register-after-up", dict(rm=2, pre=False), 16, 0, 16)):
    regs = {1: At(0)} if index is None else {1: At(0), 2: index}
    base = {1: At(after)} if after else {}
    v5("ldrd/" + name, A41 + "LDRD, A5.3", lambda a, how=how: a.half_mem("ldrd", 8, 1, **how), regs, {8: word(where), 9: word(where + 4), **base}, mem=AROUND)
    v5("strd/" + name, A41 + "STRD, A5.3", lambda a, how=how: a.half_mem("strd", 8, 1, **how), {**regs, 8: 0xA1B2C3D4, 9: 0x01020304}, base, mem=AROUND,
       mem_out={where: b"\xD4\xC3\xB2\xA1\x04\x03\x02\x01"})
skip("ldr/writeback-into-its-base", BOTH, "rd is the base that is written back: unpredictable (ARM ARM A4.1 LDR, operand restrictions)")
skip("ldrd/address-not-a-multiple-of-8", ARM9, "unpredictable on the ARMv5TE (ARM ARM A4.1 LDRD)")
v5("pld/changes-nothing", A41 + "PLD", lambda a: a.word(0xF5D1F004), {1: At(0)}, {}, mem=WORD)      # pld [r1, #4]
skip("ldrd/odd-register", ARM9, "undefined in the text of ARM ARM A4.1 LDRD, unpredictable in its pseudo-code")

# ---- blocks (ARM ARM A5.4): the lowest register at the lowest address, whatever the direction ------------------------------
FIRST = {                       # the offset of the first word, by how many registers there are
    "ia": {1: 0, 2: 0, 4: 0}, "ib": {1: 4, 2: 4, 4: 4}, "da": {1: 0, 2: -4, 4: -12}, "db": {1: -4, 2: -8, 4: -16},
}
VALUES = {1: 0x11223344, 2: 0x55667788, 5: 0x99AABBCC, 9: 0xDDEEFF00}


def le(v):
    return v.to_bytes(4, "little")


for mode, first in FIRST.items():
    for n, at in first.items():
        regs = (1, 2, 5, 9)[:n]
        end = {"i": 4 * n, "d": -4 * n}[mode[0]]
        loaded = {r: word(at + 4 * k) for k, r in enumerate(regs)}
        stored = {at: b"".join(le(VALUES[r]) for r in regs)}
        for wb in (False, True):
            name, base = "%s-%d%s" % (mode, n, "-wb" if wb else ""), {0: At(end)} if wb else {}
            case("ldm/" + name, "ARM ARM A5.4", BOTH, lambda a, m=mode, regs=regs, wb=wb: a.ldm(True, 0, regs, m, wb), {0: At(0)}, {**loaded, **base},
                 mem=AROUND)
            case("stm/" + name, "ARM ARM A5.4", BOTH, lambda a, m=mode, regs=regs, wb=wb: a.ldm(False, 0, regs, m, wb), {0: At(0), **VALUES}, base,
                 mem=AROUND, mem_out=stored)
# Unpredictable in the ARM ARM (A4.1 LDM (1), STM (1)). The ARM7's is in DDI 0027D, 4.8.6, as well; the ARM9's is GBATEK's alone.
BLOCK = "GBATEK, Writeback with Rb included in Rlist"
case("ldm/base-in-list-no-wb", A41 + "LDM (1)", BOTH, lambda a: a.ldm(True, 1, (0, 1, 2)), {1: At(0)}, {0: word(0), 1: word(4), 2: word(8)}, mem=AROUND)
for name, regs, loaded, after in (("only", (1,), {}, 4), ("first", (1, 2), {2: word(4)}, 8), ("middle", (0, 1, 2), {0: word(0), 2: word(8)}, 12)):
    full, code = "ldm/base-%s-in-list-wb" % name, lambda a, regs=regs: a.ldm(True, 1, regs, "ia", True)
    case(full, BLOCK, ARM9, code, {1: At(0)}, {**loaded, 1: At(after)}, mem=AROUND)
    case(full, BLOCK, ARM7, code, {1: At(0)}, {**loaded, 1: word(4 * regs.index(1))}, mem=AROUND)
case("ldm/base-last-in-list-wb", BLOCK, BOTH, lambda a: a.ldm(True, 1, (0, 1), "ia", True), {1: At(0)}, {0: word(0), 1: word(4)}, mem=AROUND)
for form, code, thumb in (("stm", lambda a, regs: a.ldm(False, 1, regs, "ia", True), False), ("thumb-stm", lambda a, regs: a.t_block(False, 1, regs), True)):
    regs = {0: 0x11223344, 1: At(0), 2: 0x55667788}
    for cpus, base in ((ARM9, At(0)), (ARM7, At(12))):            # the ARM7 stores the base it has already moved
        case(form + "/base-not-lowest-wb", BLOCK, cpus, lambda a, code=code: code(a, (0, 1, 2)), regs, {1: At(12)},
             mem_out={0: le(0x11223344), 4: base, 8: le(0x55667788)}, thumb=thumb)
    case(form + "/base-lowest-wb", A41 + "STM (1), A7.1 STMIA", BOTH, lambda a, code=code: code(a, (1, 2)), regs, {1: At(8)},
         mem_out={0: At(0), 4: le(0x55667788)}, thumb=thumb)
case("ldm/unaligned-base", A41 + "LDM (1)", BOTH, lambda a: a.ldm(True, 0, (1, 2), "ia", True), {0: At(2)}, {0: At(10), 1: word(0), 2: word(4)}, mem=AROUND)
case("stm/unaligned-base", A41 + "STM (1)", BOTH, lambda a: a.ldm(False, 0, (1, 2), "db", True), {0: At(3), 1: 0x11223344, 2: 0x55667788}, {0: At(-5)},
     mem=AROUND, mem_out={-8: le(0x11223344) + le(0x55667788)})
case("thumb-ldm/two", A71 + "LDMIA", BOTH, lambda a: a.t_block(True, 0, (1, 2)), {0: At(0)}, {0: At(8), 1: word(0), 2: word(4)}, mem=AROUND, thumb=True)
case("thumb-ldm/base-in-list", A71 + "LDMIA", BOTH, lambda a: a.t_block(True, 1, (0, 1, 2)), {1: At(0)}, {0: word(0), 1: word(4), 2: word(8)},
     mem=AROUND, thumb=True)                                      # no writeback, on either CPU
case("thumb-push/two", A71 + "PUSH", BOTH, lambda a: a.t_push((1, 5)), {13: At(0), **VALUES}, {13: At(-8)}, mem=AROUND,
     mem_out={-8: le(VALUES[1]) + le(VALUES[5])}, thumb=True)
case("thumb-pop/two", A71 + "POP", BOTH, lambda a: a.t_pop((1, 5)), {13: At(-8)}, {13: At(0), 1: word(-8), 5: word(-4)}, mem=AROUND, thumb=True)
skip("ldm/empty-list", BOTH, "unpredictable (ARM ARM A4.1 LDM)")
skip("ldm/base-is-pc", BOTH, "unpredictable (ARM ARM A4.1 LDM)")


# ---- from ARM to Thumb and back: r4 collects a mark at each step (r4 x 16 + the step), r8 keeps the way back ------------
def mark(a, k):
    a.dp("mov", 4, 0, rm=4, shift="lsl", amount=4)
    a.dp("add", 4, 4, imm=k)


def t_mark(a, k):
    a.t_shift("lsl", 4, 4, 4)
    a.t_addi(4, k)                                                # (the flags after it: 0000)


def switch(name, source, cpus, code, regs, marks, out, flags="0000.", **kw):
    case("switch/" + name, source, cpus, code, {4: 0, **regs}, {4: marks, 8: 0xFFFFFFF0, **out}, flags, **kw)


def bx_round(a):
    a.dp("mov", 8, 0, rm=14)
    mark(a, 1)
    a.bx(0)
    a.label("thumb")
    t_mark(a, 2)
    a.t_bx(1)
    a.align(4)
    a.label("arm")
    mark(a, 3)
    a.bx(8)


switch("bx-arm-thumb-arm", A41 + "BX, A7.1 BX", BOTH, bx_round, {0: Code("thumb", 1), 1: Code("arm")}, 0x123, {}, entries=(("thumb", 1), ("arm", 0)))


def blx_register(a, reg):
    a.dp("mov", 8, 0, rm=14)
    if reg == 14:
        a.dp("mov", 14, 0, rm=0)
    mark(a, 1)
    a.bx(reg, link=True)
    a.label("next")
    mark(a, 3)
    a.bx(8)
    a.label("thumb")
    t_mark(a, 2)
    a.t_bx(14)


for name, reg in (("blx-register", 0), ("blx-lr", 14)):           # blx lr reads where to before it writes lr
    switch(name, A41 + "BLX (2)", ARM9, lambda a, reg=reg: blx_register(a, reg), {0: Code("thumb", 1)}, 0x123, {14: Code("next")},
           entries=(("thumb", 1),), v5=True)


def blx_constant(a, odd):
    a.dp("mov", 8, 0, rm=14)
    a.blx_imm("thumb")
    a.label("next")
    mark(a, 3)
    a.bx(8)
    if odd:
        a.half(0x46C0)                                            # the target at 2 mod 4: the H bit
    a.label("thumb")
    t_mark(a, 2)
    a.t_bx(14)


for odd in (0, 1):
    switch("blx-to-%d-mod-4" % (2 * odd), A41 + "BLX (1)", ARM9, lambda a, odd=odd: blx_constant(a, odd), {}, 0x23, {14: Code("next")}, v5=True)


def arm_bl(a, cond=14):
    a.dp("mov", 8, 0, rm=14)
    a.b("sub", link=True, cond=cond)
    a.label("next")
    mark(a, 3)
    a.bx(8)
    a.label("sub")
    mark(a, 2)
    a.bx(14)


switch("bl-arm", A41 + "B, BL", BOTH, arm_bl, {}, 0x23, {14: Code("next")}, ".....")
switch("bl-not-taken-keeps-lr", A41 + "B, BL", BOTH, lambda a: arm_bl(a, 0), {}, 3, {}, ".....", starts=["00000", "10111"])


KNOWN_SAYS = {}                                                   # {why, as in Case.known: all that the run says, a pattern}


def mov_lr_pc(a):
    a.dp("mov", 8, 0, rm=14)
    a.dp("mov", 14, 0, rm=15)                                     # pc reads 8 on: past the bx
    a.bx(0)
    a.label("next")
    mark(a, 3)
    a.bx(8)
    a.label("thumb")
    t_mark(a, 2)
    a.t_bx(14)


switch("mov-lr-pc-bx", "ARM ARM A2.4.3", BOTH, mov_lr_pc, {0: Code("thumb", 1)}, 0x23, {14: Code("next")}, entries=(("thumb", 1),))


def mov_lr_pc_stack(a):
    a.push([14])
    a.dp("mov", 14, 0, rm=15)
    a.bx(0)
    a.label("next")
    mark(a, 3)
    a.pop([14])
    a.bx(14)
    a.label("thumb")
    t_mark(a, 2)
    a.t_bx(14)


case("switch/mov-lr-pc-bx-stack", "ARM ARM A2.4.3", BOTH, mov_lr_pc_stack, {0: Code("thumb", 1), 4: 0, 13: At(0)}, {4: 0x23}, "0000.",
     mem_out={-4: le(0xFFFFFFF0)}, entries=(("thumb", 1),))


def thumb_bl(a, odd, to_arm):
    """bl or blx at an address 0 or 2 mod 4, and back with bx lr."""
    a.t_mov_hi(8, 14)
    if not odd:
        a.half(0x46C0)
    a.t_bl("sub", exchange=to_arm)
    a.label("next")
    t_mark(a, 3)
    a.t_bx(8)
    a.align(4, 0x46C0)
    a.label("sub")
    if to_arm:
        mark(a, 2)
        a.bx(14)
    else:
        t_mark(a, 2)
        a.t_bx(14)


for odd in (0, 1):
    switch("thumb-bl-at-%d-mod-4" % (2 * odd), A71 + "BL", BOTH, lambda a, odd=odd: thumb_bl(a, odd, False), {}, 0x23, {14: Code("next", 1)}, thumb=True)
    switch("thumb-blx-at-%d-mod-4" % (2 * odd), A71 + "BLX (1)", ARM9, lambda a, odd=odd: thumb_bl(a, odd, True), {}, 0x23, {14: Code("next", 1)},
           thumb=True, v5=True)


def thumb_blx_register(a):
    a.t_mov_hi(8, 14)
    a.t_bx(0, link=True)
    a.label("next")
    t_mark(a, 3)
    a.t_bx(8)
    a.align(4, 0x46C0)
    a.label("arm")
    mark(a, 2)
    a.bx(14)


switch("thumb-blx-register", A71 + "BLX (2)", ARM9, thumb_blx_register, {0: Code("arm")}, 0x23, {14: Code("next", 1)}, thumb=True,
       entries=(("arm", 0),), v5=True)


def thumb_bx_pc(a):
    a.t_mov_hi(8, 14)
    t_mark(a, 1)
    a.align(4, 0x46C0)
    a.t_bx(15)
    a.half(0x46C0)
    mark(a, 2)
    a.bx(8)


switch("thumb-bx-pc", A71 + "BX", BOTH, thumb_bx_pc, {}, 0x12, {}, thumb=True)


# A pop into pc is a function's return: the recompiled code hands pc back to its C++ caller, so each of these has one.
def returns(a, sub, thumb=True):
    """A call of the label `sub`, and what `sub` returns to; sub(a) is the function, `thumb` the caller's state."""
    if thumb:
        a.t_mov_hi(8, 14)
        a.t_bl("sub", exchange=sub is arm_pops)
        a.label("next")
        t_mark(a, 3)
        a.t_bx(8)
    else:
        a.dp("mov", 8, 0, rm=14)
        if sub is thumb_pops:
            a.blx_imm("sub")
        else:
            a.b("sub", link=True)
        a.label("next")
        mark(a, 3)
        a.bx(8)
    a.align(4, 0x46C0)
    a.label("sub")
    sub(a)


def thumb_pops(a):
    a.t_push((), lr=True)
    t_mark(a, 2)
    a.t_pop((), pc=True)


def thumb_pops_even(a):
    a.t_mov_hi(5, 14)
    a.t_subi(5, 1)                                                # the address of `next`, bit 0 clear
    a.t_push((5,))
    t_mark(a, 2)
    a.t_pop((), pc=True)


def arm_pops(a):
    a.push([5, 14])
    mark(a, 2)
    a.pop([5, 15])


def arm_pops_odd(a):
    a.dp("add", 14, 14, imm=1)                                    # the address of `next`, bit 0 set
    arm_pops(a)


OUT = {14: Code("next")}, {14: Code("next", 1)}
switch("thumb-pop-pc-bit-0-clear", A71 + "POP", ARM9, lambda a: returns(a, thumb_pops, False), {13: At(0)}, 0x23, OUT[0],
       mem_out={-4: Code("next")})                                # the ARMv5: back to ARM
switch("thumb-pop-pc-bit-0-clear", A71 + "POP", ARM7, lambda a: returns(a, thumb_pops_even), {13: At(0)}, 0x23, {**OUT[1], 5: Code("next")}, thumb=True,
       mem_out={-4: Code("next")})                                # the ARMv4T: bit 0 says nothing, still Thumb
switch("thumb-pop-pc-bit-0-set", A71 + "POP", BOTH, lambda a: returns(a, thumb_pops), {13: At(0)}, 0x23, OUT[1], thumb=True,
       mem_out={-4: Code("next", 1)})
switch("ldm-pc-to-arm", A41 + "LDM (1)", BOTH, lambda a: returns(a, arm_pops, False), {5: 0x12345678, 13: At(0)}, 0x23, OUT[0], ".....",
       mem_out={-8: le(0x12345678), -4: Code("next")})
switch("ldm-pc-to-thumb", A41 + "LDM (1)", ARM9, lambda a: returns(a, arm_pops), {5: 0x12345678, 13: At(0)}, 0x23, OUT[1], thumb=True,
       mem_out={-8: le(0x12345678), -4: Code("next", 1)})        # (with bit 15 of CP15's control register clear: DDI 0201D, 2.3)
switch("ldm-pc-bit-0-stays-arm", A41 + "LDM (1)", ARM7, lambda a: returns(a, arm_pops_odd, False), {5: 0x12345678, 13: At(0)}, 0x23, OUT[1], ".....",
       mem_out={-8: le(0x12345678), -4: Code("next", 1)})        # the ARMv4T: bits 1-0 say nothing, still ARM


def arm_to_pc(a, how, to_thumb):
    a.dp("mov", 8, 0, rm=14)
    mark(a, 1)
    how(a)
    a.label("there")
    if to_thumb:
        t_mark(a, 3)
        a.t_bx(8)
    else:
        mark(a, 2)
        a.bx(8)


switch("ldr-pc-to-arm", A41 + "LDR", BOTH, lambda a: arm_to_pc(a, lambda a: a.mem(True, 15, 13), False), {13: At(0)}, 0x12, {}, ".....",
       mem={0: Code("there")}, entries=(("there", 0),))
switch("ldr-pc-to-thumb", A41 + "LDR", ARM9, lambda a: arm_to_pc(a, lambda a: a.mem(True, 15, 13), True), {13: At(0)}, 0x13, {},
       mem={0: Code("there", 1)}, entries=(("there", 1),))
switch("ldr-pc-bit-0-stays-arm", A41 + "LDR", ARM7, lambda a: arm_to_pc(a, lambda a: a.mem(True, 15, 13), False), {13: At(0)}, 0x12, {}, ".....",
       mem={0: Code("there", 1)}, entries=(("there", 0),))
switch("mov-pc-stays-arm", A41 + "MOV", BOTH, lambda a: arm_to_pc(a, lambda a: a.dp("mov", 15, 0, rm=0), False), {0: Code("there")}, 0x12, {}, ".....",
       entries=(("there", 0),))
skip("switch/bx-to-2-mod-4", BOTH, "bx to an address with bits 1-0 = 10 is unpredictable (ARM ARM A4.1 BX)")
