"""The cartridges of tests/roms.py about memory and its registers (UT6): where each access lands, how wide it is, which
bits of a register take it, the banks of VRAM, the maths unit, addresses with nothing behind them.

Each expected value is written here by hand from the rule named beside it. GBATEK (problemkaputt.de/gbatek.htm) by its
chapters: "Mis-aligned" is ARM CPU Memory Alignments; "VRAM", "GBA slot", "WRAM" are DS Memory Control; "Maths" is DS
Maths; "IRQ" is DS Interrupts; "IPC" is DS Inter Process Communication."""
from romkit import GUARD, IE, IF, IME, SHARED, Cases, Known, cartridge_of, idle7

WORD, SIGNED = 0x44332211, 0x80FF7F01                   # read by ldr and ldrh; by ldrsh
DTCM = 0x02320000                                       # where memory_map moves the DTCM to


# ---- memory_map -------------------------------------------------------------------------------------------------
def misaligned(p, at, wrong):
    """Reads at every place in a word, and stores off it: the words around stay as they are (GBATEK, Mis-aligned; ARM
    ARM A2.7: a store ignores the low bits of its address)."""
    nine = p.cpu == 9

    def reads():
        p.li(4, at + 4)
        p.li(1, WORD)
        p.store(1, 4)
        p.li(1, SIGNED)
        p.store(1, 4, 4)
        for off, want in enumerate((0x44332211, 0x11443322, 0x22114433, 0x33221144)):
            p.load(5, 4, off)
            p.check(5, want, "ldr +%d" % off, 32)
        rule9 = nine or wrong                           # (wrong: the ARM9's rule asked of the ARM7)
        for off, want in ((0, 0x2211), (1, 0x2211 if rule9 else 0x11000022), (2, 0x4433), (3, 0x4433 if rule9 else 0x33000044)):
            p.load(5, 4, off, 16)
            p.check(5, want, "ldrh +%d" % off, 16)
        for off, want in ((0, 0x7F01), (1, 0x7F01 if nine else 0x7F), (2, 0xFFFF80FF), (3, 0xFFFF80FF if nine else 0xFFFFFF80)):
            p.load(5, 4, 4 + off, 16, signed=True)
            p.check(5, want, "ldrsh +%d" % off, 16)
        for off, want in enumerate((0x11, 0x22, 0x33, 0x44)):
            p.load(5, 4, off, 8)
            p.check(5, want, "ldrb +%d" % off, 8)
        for off, want in enumerate((0x01, 0x7F, 0xFFFFFFFF, 0xFFFFFF80)):
            p.load(5, 4, 4 + off, 8, signed=True)
            p.check(5, want, "ldrsb +%d" % off, 8)

    def writes():
        p.li(4, at + 4)
        p.li(1, 0xCAFEBABE)
        p.store(1, 4, 2)
        p.li(1, 0x1234)
        p.store(1, 4, 5, 16)
        p.same(at, "stored%d" % p.cpu, 4, "str +2 and strh +1, and the words around them")
    p.fill(at, GUARD, 4)
    p.part("reads", reads)
    p.mem_is(at, GUARD, "the word before what was read")
    p.mem_is(at + 12, GUARD, "the word after it")
    p.fill(at, GUARD, 4)
    p.part("writes", writes)
    p.data("stored%d" % p.cpu, (GUARD, 0xCAFEBABE, 0xDEAD1234, GUARD))


def mirrored(p, where, size, a, b, ends):
    """Two addresses of one place: a value put through each, of every width, is read through the other; the
    place half the memory's size on is another. ends: its last word and an image of it."""
    def both():
        p.st(a, 0xA1B2C3D4)
        p.mem_is(b, 0xA1B2C3D4, "%s: written at %08X, read at %08X" % (where, a, b), 32, where)
        p.st(b, 0x5E6F7081)
        p.mem_is(a, 0x5E6F7081, "%s: ... and the other way" % where, 32, where)
        p.st(b + 2, 0x9ABC, 16)
        p.mem_is(a + 2, 0x9ABC, "%s: a halfword" % where, 16, where)
        p.st(a + 1, 0x3C, 8)
        p.mem_is(b + 1, 0x3C, "%s: a byte" % where, 8, where)
        p.mem_is(b, 0x9ABC3C81, "%s: the word they are in" % where, 32, where)
        p.st(a + size // 2, 0x07070707)
        p.mem_is(b, 0x9ABC3C81, "%s: ... not at %08X too" % (where, a + size // 2), 32, where)
        p.st(ends[0], 0x0E0D0C0B)
        p.mem_is(ends[1], 0x0E0D0C0B, "%s: its last word, %08X and %08X" % (where, *ends), 32, where)
    p.part("mirror %s" % where, both)


def not_mirrored(p):
    """The control: two addresses that are not one place hold two values."""
    def two():
        p.st(SHARED, 0x01010101)
        p.st(SHARED + 0x100, 0x02020202)
        p.ld(4, SHARED)
        p.ld(5, SHARED + 0x100)
        p.check(4, 0x01010101, "02310000 beside 02310100", 32)
        p.check(5, 0x02020202, "02310100 beside 02310000", 32)
    p.part("two places", two)


def dtcm_to(p, base):
    """CP15 c9,c1,0: the DTCM's place, 16 KiB (512 << 5). No call and no stack while it is moved: they are in it."""
    p.li(0, base | 0x0A)
    p.word(0xEE090F11)                                  # mcr p15, 0, r0, c9, c1, 0


def memory_map(wrong=False):
    """Where the bytes of an access are, on each CPU: across the alignment, through the repetitions of each memory
    (GBATEK, DS Memory Map), and with the DTCM moved over main RAM, which wins there for the ARM9 alone."""
    a, b = Cases(9, "main RAM"), Cases(7, "main RAM")
    misaligned(a, 0x02310200, wrong)
    mirrored(a, "main RAM", 0x400000, 0x02310000, 0x02710000, (0x023FFFF0, 0x02FFFFF0))
    mirrored(a, "ITCM", 0x8000, 0x00000100, 0x01FF8100, (0x00007FFC, 0x01FFFFFC))
    not_mirrored(a)
    # the DTCM's last word is at 02323FFC, main RAM's own goes on at 02324000
    a.st(DTCM + 0x3FF8, 0x01D00001)
    a.st(DTCM + 0x3FFC, 0x01D00002)
    a.st(DTCM + 0x4000, 0x01D00003)
    a.st(DTCM + 0x4004, 0x01D00004)
    a.word(0xEE198F11)                                  # mrc p15, 0, r8, c9, c1, 0: where it was
    dtcm_to(a, DTCM)
    a.st(DTCM + 0x3FFC, 0x0D7C0001)
    a.st(DTCM + 0x4000, 0x0A110001)
    a.mem_is(DTCM + 0x3FFC, 0x0D7C0001, "the DTCM's last word", where="DTCM")
    a.mem_is(DTCM + 0x4000, 0x0A110001, "main RAM's word after it")
    a.say(1)
    a.hear(1)
    a.li(0, DTCM + 0x3FF8)
    for k in range(4):
        a.li(4 + k, 0xB10C0001 + k)
    a.ldm(False, 0, (4, 5, 6, 7))
    for k in range(4):
        a.li(4 + k, 0)
    a.ldm(True, 0, (4, 5, 6, 7))
    for k in range(4):
        a.check(4 + k, 0xB10C0001 + k, "ldm across the DTCM's end, word %d" % k, 32, "DTCM" if k < 2 else "main RAM")
    a.say(2)
    a.hear(2)
    a.word(0xEE098F11)                                  # mcr p15, 0, r8, c9, c1, 0: back
    for k, want in enumerate((0x01D00001, 0x01D00002, 0xB10C0003, 0xB10C0004)):
        a.mem_is(DTCM + 0x3FF8 + 4 * k, want, "%08X with the DTCM gone" % (DTCM + 0x3FF8 + 4 * k))
    a.mem_is(0x03003FFC, 0xB10C0002, "the DTCM's last word where it was before", where="DTCM")
    a.say(3)

    b.hear(1)
    b.mem_is(DTCM + 0x3FFC, 0x01D00002, "02323FFC under the ARM9's DTCM")
    b.mem_is(DTCM + 0x4000, 0x0A110001, "02324000 past it")
    b.say(1)
    b.hear(2)
    for k, want in enumerate((0x01D00001, 0x01D00002, 0xB10C0003, 0xB10C0004)):
        b.mem_is(DTCM + 0x3FF8 + 4 * k, want, "%08X after the ARM9's stm" % (DTCM + 0x3FF8 + 4 * k))
    b.say(2)
    b.hear(3)                                           # (the ARM9 is done with the places they share)
    misaligned(b, 0x02318200, wrong)
    mirrored(b, "main RAM", 0x400000, 0x02310000, 0x02710000, (0x023FFFF0, 0x02FFFFF0))
    mirrored(b, "WRAM7", 0x10000, 0x03800100, 0x03810100, (0x0380FFF0, 0x03FFFFF0))
    mirrored(b, "shared WRAM", 0x8000, 0x03000100, 0x03008100, (0x03007FFC, 0x037FFFFC))
    not_mirrored(b)
    return cartridge_of(a, b, 52, 55, **({"fails": (7, "ldrh +1")} if wrong else {}))


# ---- mmio_width -------------------------------------------------------------------------------------------------
def widths(p, reg, name, value, mask=0xFFFFFFFF, seen=None, halves=2, wrong=False):
    """One value put into a register as a word, by halves and by bytes, from 0 each time: the same is read back."""
    seen = value if seen is None else seen

    def after(how, width):
        p.ld(4, reg)
        if mask != 0xFFFFFFFF:
            p.mask(4, mask)
        p.check(4, seen, "%s written %s" % (name, how), width, name)
        p.st(reg, 0)
    p.st(reg, 0)
    p.st(reg, value)
    after("as a word", 32)
    for k in range(halves):
        p.st(reg + 2 * k, value >> 16 * k & 0xFFFF, 16)
    after("by halves", 16)
    for k in range(2 * halves):
        p.st(reg + k, value >> 8 * k & 0xFF, 8)
    after("by bytes", 8)


def registers(p, wrong):
    """What both CPUs have: IE, IF, IME, DISPSTAT, IPCSYNC, KEYINPUT, each its own."""
    p.st(IE, 0x00010008)                                # GBATEK, IRQ: IE is 32 bits, read and written
    p.st(IE + (0 if wrong else 1), 0x40, 8)
    p.mem_is(IE, 0x00014008, "IE: a byte into bits 8-15", 8, "IE", read=32)
    p.st(IE + 2, 0x0004, 16)
    p.mem_is(IE, 0x00044008, "IE: a halfword into bits 16-31", 16, "IE", read=32)
    widths(p, IE, "IE", 0x00014008)
    p.mem_is(IME, 0, "IME as IE was written", 32, "IME")

    # IF: timers 0 and 1 overflow once, then stop. A 1 written takes a request away, a 0 leaves it (GBATEK, IRQ)
    p.st(IF, 0xFFFFFFFF)
    p.st(0x04000100, 0x00C0FF00)                        # timer 0: from FF00, on, its interrupt
    p.st(0x04000104, 0x00C0FF00)                        # timer 1
    p.until(IF, 0x18, 0x18, "timers 0 and 1 ask in IF", "IF")
    p.st(0x04000102, 0, 16)
    p.st(0x04000106, 0, 16)

    def left(want, what, width):
        p.ld(4, IF)
        p.mask(4, 0x18)
        p.check(4, want, what, width, "IF")
    p.st(IF + 1, 0x18, 8)
    left(0x18, "IF: the byte beside, 18 written", 8)
    p.st(IF, 0, 16)
    left(0x18, "IF: 0 written", 16)
    p.st(IF, 0x08, 8)
    left(0x10, "IF: 08 written as a byte", 8)
    p.st(IF, 0, 16)
    left(0x10, "IF: 0 written again", 16)
    p.st(IF, 0x10)
    left(0, "IF: 10 written as a word", 32)

    p.st(IE, 0)
    p.st(IME, 0xFFFF, 16)                               # GBATEK, IRQ: bit 0 alone
    p.mem_is(IME, 1, "IME: FFFF written", 16, "IME")
    p.st(IME, 0xFFFE, 16)
    p.mem_is(IME, 0, "IME: FFFE written", 16, "IME")
    p.st(IME, 1, 8)
    p.mem_is(IME, 1, "IME: 1 written as a byte", 8, "IME", read=32)
    p.st(IE, 0x00014008)
    p.mem_is(IME, 1, "IME is 1 still as IE is written", 32, "IME")
    p.st(IE, 0)
    p.st(IME, 0)

    def dispstat(want, what, width):
        p.ld(4, 0x04000004, 16)
        p.mask(4, 0xFFB8)                               # GBATEK, DISPSTAT: bits 0-2 are the display's, 6 is not used
        p.check(4, want, what, width, "DISPSTAT")
    p.st(0x04000004, 0xFFFF, 16)
    dispstat(0xFFB8, "DISPSTAT: FFFF written", 16)
    p.st(0x04000004, 0, 16)
    dispstat(0, "DISPSTAT: 0 written", 16)
    p.st(0x04000005, 0x64, 8)
    dispstat(0x6400, "DISPSTAT: a byte into its line", 8)
    p.st(0x04000004, 0x20, 8)
    dispstat(0x6420, "DISPSTAT: ... and one into its enables", 8)
    p.st(0x04000004, 0, 16)
    p.st(IF, 0xFFFFFFFF)

    widths(p, 0x04000180, "IPCSYNC", 0x4F0F, 0x4F00, 0x4F00, halves=1)     # GBATEK, IPC: 0-3 come from the other CPU,
    p.st(0x04000180, 0x4F00, 16)                                          # 8-11 and 14 are kept
    p.st(0x04000180, 0x0F, 8)
    p.ld(4, 0x04000180, 16)
    p.mask(4, 0x4F00)
    p.check(4, 0x4F00, "IPCSYNC: a byte into its input", 8, "IPCSYNC")
    p.st(0x04000180, 0, 16)

    p.st(0x04000130, 0, 16)                             # GBATEK, KEYINPUT: read only, 1 is released
    p.mem_is(0x04000130, 0x03FF, "KEYINPUT: 0 written", 16, "KEYINPUT")
    p.st(0x04000130, 0, 8)
    p.mem_is(0x04000130, 0x03FF, "KEYINPUT: 0 written as a byte", 8, "KEYINPUT", read=16)


def mmio_width(wrong=False):
    """Bytes, halves and words into registers: only the bits written, only those that take it, nothing beside.
    wrong: IE's byte goes into the other half of its halfword."""
    a, b = Cases(9), Cases(7)
    registers(a, wrong)
    registers(b, False)
    # two background controls in one word: what goes into one leaves the other
    a.st(0x0400000A, 0x5A5A, 16)
    for width, at, value, want in ((16, 0x04000008, 0x1234, 0x1234), (8, 0x04000008, 0x56, 0x1256), (8, 0x04000009, 0x78, 0x7856)):
        a.st(at, value, width)
        a.mem_is(0x04000008, 0x5A5A0000 | want, "BG0CNT: %X into %08X, BG1CNT beside" % (value, at), width, "BG0CNT", read=32)
    a.st(0x04000008, 0)
    widths(a, 0x040000E0, "DMA0FILL", 0x89ABCDEF)       # GBATEK, DS DMA: plain storage
    # palettes, OAM and VRAM take no byte from the ARM9 (GBATEK, VRAM: "8bit writes are ignored")
    a.st(0x04000240, 0x80, 8)                           # bank A to the CPU
    for at, name in ((0x05000000, "palette"), (0x07000000, "OAM"), (0x06800000, "VRAM")):
        for off in (0, 1):
            # melonDS has it so too (NDS::ARM9Write8)
            known = Known(0x12AA if off == 0 else 0xAA34, "vram_write (ndskit/runtime/mmio.cpp) takes the ARM9's bytes") if name == "VRAM" else None
            a.st(at, 0x1234, 16)
            a.st(at + off, 0xAA, 8)
            a.mem_is(at, 0x1234, "%s: a byte at +%d is ignored" % (name, off), 8, name, known, read=16)
        a.st(at, 0xCAFEBABE)
        a.mem_is(at, 0xCAFEBABE, "%s: a word" % name, 32, name)
    a.st(0x04000240, 0, 8)
    return cartridge_of(a, b, 41, 26, **({"fails": (9, "IE: a byte into bits 8-15")} if wrong else {}))


# ---- vram_banks -------------------------------------------------------------------------------------------------
def vram_banks(wrong=False):
    """VRAM's banks (GBATEK, VRAM): two at one address are read together and written together, a bank switched off is
    not read and keeps what it holds, bank C or D lent to the ARM7 is its memory, bytes too. wrong: a bank switched
    off is expected to be read still."""
    a, b = Cases(9, "VRAM"), Cases(7, "VRAM")
    cnt, bg = 0x04000240, 0x06000000
    A, B, C, D = (0x06800000 + 0x20000 * k for k in range(4))

    def banks(p, q):
        a.st(cnt, p, 8)
        a.st(cnt + 1, q, 8)
    banks(0x80, 0x80)
    a.st(A, 0x0F0F0F0F)
    a.st(B, 0x00FF00FF)
    a.mem_is(A, 0x0F0F0F0F, "bank A to the CPU")
    a.mem_is(B, 0x00FF00FF, "bank B to the CPU")
    banks(0x81, 0x81)
    a.mem_is(bg, 0x0FFF0FFF, "A and B at 06000000: their OR")
    a.mem_is(bg + 2, 0x0FFF, "... a halfword", 16)
    a.mem_is(bg + 1, 0x0F, "... a byte", 8)
    a.mem_is(A, 0, "A is not at 06800000 meanwhile")
    a.st(bg, 0x12345678)
    banks(0x80, 0x80)
    a.mem_is(A, 0x12345678, "a word written to both: in A")
    a.mem_is(B, 0x12345678, "... and in B")
    banks(0x81, 0x89)                                   # B 128 KiB on: each on its own
    a.st(bg + 0x20000, 0x0B0B0B0B)
    a.mem_is(bg, 0x12345678, "A at 06000000, B at 06020000")
    banks(0x00, 0x00)
    a.mem_is(bg, 0x12345678 if wrong else 0, "both off: 06000000")
    a.mem_is(A, 0, "both off: 06800000")
    banks(0x81, 0x80)
    a.mem_is(bg, 0x12345678, "A back at 06000000, what it held")
    a.mem_is(B, 0x0B0B0B0B, "B back at 06820000, what it held")
    banks(0x00, 0x00)

    a.st(cnt + 2, 0x80, 8)
    a.st(cnt + 3, 0x80, 8)
    a.st(C, 0xC0DE0C0C)
    a.st(D, 0xC0DE0D0D)
    a.say(1)
    a.hear(1)
    a.st(cnt + 2, 0x82, 8)                              # C to the ARM7 at 06000000, D at 06020000
    a.st(cnt + 3, 0x8A, 8)
    a.mem_is(C, 0, "C, the ARM7's, for the ARM9")
    a.say(2)
    a.hear(2)
    a.st(cnt + 2, 0, 8)
    a.st(cnt + 3, 0, 8)
    a.say(3)
    a.hear(3)
    a.st(cnt + 2, 0x80, 8)
    a.st(cnt + 3, 0x80, 8)
    a.mem_is(C, 0x9ABC5E11, "C after the ARM7 wrote to it")
    a.mem_is(D, 0x0D0D0001, "D after it")

    def status(want, what):
        b.ld(4, 0x04000240, 8)
        b.check(4, want, what, 8, "VRAMSTAT")           # (all of it: bits 2-7 are always 0)
    b.hear(1)
    status(0, "VRAMSTAT: no bank")
    b.say(1)
    b.hear(2)
    status(3, "VRAMSTAT: C and D")
    b.mem_is(bg, 0xC0DE0C0C, "C at 06000000")
    b.mem_is(bg + 0x20000, 0xC0DE0D0D, "D at 06020000")
    b.st(bg, 0x9ABCDE12)
    b.mem_is(bg, 0x9ABCDE12, "a word written")
    b.st(bg, 0x5E12, 16)
    b.mem_is(bg, 0x9ABC5E12, "a halfword written", 16, read=32)
    b.st(bg, 0x11, 8)
    b.mem_is(bg, 0x9ABC5E11, "a byte written", 8, read=32)
    b.mem_is(bg + 2, 0x9ABC, "a halfword read", 16)
    b.mem_is(bg + 1, 0x5E, "a byte read", 8)
    b.st(bg + 0x20000, 0x0D0D0001)
    b.say(2)
    b.hear(3)
    status(0, "VRAMSTAT: both taken away")
    b.mem_is(bg, 0, "06000000 with no bank")
    b.say(3)
    return cartridge_of(a, b, 19, 14, **({"fails": (9, "both off: 06000000")} if wrong else {}))


# ---- maths ------------------------------------------------------------------------------------------------------
# (mode, numerator, denominator, quotient, remainder, whether DIVCNT.14 is set): GBATEK, Maths. In 32-bit mode a
# result that overflows has its upper half inverted; the error bit looks at all 64 bits of the denominator
# (the remainder of -MAX / -1 is 0 by arithmetic: GBATEK does not say; melonDS leaves the one of the division before)
M64 = (1 << 64) - 1
DIVISIONS = (
    (0, 100, -7, -14, 2, 0),
    (0, -100, 7, -14, -2, 0),
    (0, 5, 0, 0x00000000FFFFFFFF, 5, 1),
    (0, -5, 0, 0xFFFFFFFF00000001, -5, 1),
    (0, 0x80000000, 0xFFFFFFFF, 0x0000000080000000, 0, 0),
    (0, 5, 1 << 32, 0x00000000FFFFFFFF, 5, 0),
    (1, 1 << 32, 3, 0x55555555, 1, 0),
    (1, -5, 0, 1, -5, 1),
    (2, 0x7FFFFFFFFFFFFFFF, 0x100000001, 0x7FFFFFFF, 0x80000000, 0),
    (2, 5, 0, -1, 5, 1),
    (2, 1 << 63, -1, 1 << 63, 0, 0),
)
ROOTS = ((0, 0xFFFFFFFF, 0xFFFF), (0, 0, 0), (0, 0x100000010, 4), (1, 0x4000000000000000, 0x80000000),
         (1, M64, 0xFFFFFFFF), (1, 0x100000000, 0x10000))


def maths(wrong=False):
    """DIV and SQRT at their edges, the operands written low word first and then high word first: what counts is the
    last whole set. wrong: a quotient is asked for that is one off."""
    a = Cases(9)
    div, root = 0x04000280, 0x040002B0
    for order in (0, 4), (4, 0):
        how = "low first" if order[0] == 0 else "high first"
        for k, (mode, n, d, q, r, error) in enumerate(DIVISIONS):
            name = "div %d %s: " % (k + 1, how)
            a.st(div, mode)
            for reg, v in ((0x04000290, n), (0x04000298, d)):
                for half in order:
                    a.st(reg + half, (v & M64) >> 8 * half & 0xFFFFFFFF)
            a.until(div, 0x8000, 0, name + "not busy", "DIV")
            a.ld(4, div, 16)
            a.check(4, mode | error << 14, name + "DIVCNT", 16, "DIV")
            for reg, v, what in ((0x040002A0, q + (wrong and k == 0), "quotient"), (0x040002A8, r, "remainder")):
                for half in (0, 4):
                    a.mem_is(reg + half, (v & M64) >> 8 * half & 0xFFFFFFFF, name + what + (" high" if half else " low"), 32, "DIV")
        for k, (mode, v, want) in enumerate(ROOTS):
            name = "sqrt %d %s: " % (k + 1, how)
            a.st(root, mode)
            for half in order:
                a.st(root + 8 + half, v >> 8 * half & 0xFFFFFFFF)
            a.until(root, 0x8000, 0, name + "not busy", "SQRT")
            a.mem_is(root + 4, want, name + "the root", 32, "SQRT")
    return cartridge_of(a, idle7(), 156, **({"fails": (9, "div 1 low first: quotient low")} if wrong else {}))


# ---- nothing_there ----------------------------------------------------------------------------------------------
def nothing_there():
    """Addresses with nothing behind them. The empty GBA slot (GBATEK, GBA slot): FFFF at its slowest ROM timing, FF in
    its SRAM area, half the address at a quicker timing, 0 for the CPU that does not have the slot. 04002000: 0 is what
    the runtime gives, said once in its log; no document names it (melonDS gives 0 too)."""
    a = Cases(9, "GBA slot")
    slot, sram, exmem = 0x08000000, 0x0A000000, 0x04000204
    a.st(exmem, 0x600C, 16)                             # 18 cycles, the ARM9's
    for at in (slot, slot + 0x1000):
        a.mem_is(at, 0xFFFFFFFF, "%08X: a word" % at)
        a.mem_is(at, 0xFFFF, "%08X: a halfword" % at, 16)
        a.mem_is(at + 1, 0xFF, "%08X: a byte" % (at + 1), 8)
    a.mem_is(sram, 0xFF, "0A000000: a byte", 8)
    for width in (32, 16, 8):
        a.st(slot, 0, width)
        a.mem_is(slot, 0xFFFFFFFF, "08000000 after a write of %d bits" % width, width, read=32)
    a.st(exmem, 0x6004, 16)                             # 8 cycles
    why = "nds_mmio_read (ndskit/runtime/mmio.cpp) does not look at EXMEMCNT"
    a.mem_is(slot + 0x2468, 0x1234, "08002468 at 8 cycles: half the address", 16, known=Known(0xFFFF, why))
    a.st(exmem, 0x6080, 16)                             # the ARM7's
    a.mem_is(slot, 0, "08000000, the slot being the ARM7's", 32, known=Known(0xFFFFFFFF, why))
    a.st(exmem, 0x6000, 16)
    for width, times in ((32, "a word"), (16, "a halfword"), (8, "a byte")):
        a.mem_is(0x04002000, 0, "04002000: " + times, width, "past the registers")
    return cartridge_of(a, idle7(), 15, log=[r"ARM9: 4-byte read of 04002000, outside the I/O registers"])


def wramcnt_refused():
    """WRAMCNT = 0 gives the shared WRAM to the ARM9, which the runtime cannot do: it stops and says so at once. This
    shows a clear refusal, not a DS's behaviour, and is no pass of a cartridge."""
    a = Cases(9)
    a.st(0x04000247, 0, 8)
    a.mem_is(0x04000247, 0, "never reached", 8, "WRAMCNT")
    return cartridge_of(a, idle7(), 1, exit=1, log=[r"WRAMCNT = 0: "])
