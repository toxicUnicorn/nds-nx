"""The cartridges of tests/roms.py about what happens by itself (UT7): timers, DMA, interrupts, the IPC and the geometry
FIFO's request. What is looked at is data, order and how many events there were, never how many cycles they took.

Each expected value is written here by hand from the rule named beside it: GBATEK (problemkaputt.de/gbatek.htm), "GBA
Timers", "GBA DMA Transfers", "DS DMA Transfers", "DS Interrupts", "DS Inter Process Communication", "DS 3D Status".

The DMA start modes and where each is tried:
  ARM9  0 dma_units  1 dma_vblank, timer_dma_fifo  2 dma_modes  3 dma_display  4 mmem_capture  5 card_dma, card_dma_other
        6 (GBA slot) dma_modes: there is none, so it never starts  7 dma_modes
  ARM7  0 dma_units  1 dma_vblank  2 dma_modes  3 (wireless, GBA slot) dma_modes: not there, never starts"""
from romkit import EQ, GE, GUARD, HS, IE, IF, IME, LOG, LS, NE, Cases, Known, card_read, cartridge_of, idle7

DISPSTAT = 0x04000004
TIMER = 0x04000100


def line(p, n, what):
    """Until the display is at line n (VCOUNT, the upper half of DISPSTAT's word)."""
    p.until(DISPSTAT, 0x01FF0000, n << 16, "line %d, %s" % (n, what), "VCOUNT")


# ---- timer_rules ------------------------------------------------------------------------------------------------
def timer_rules(wrong=None):
    """GBATEK, GBA Timers, on each CPU. wrong: "cascade": timer 1 runs by itself, and is not at 8 when timer 0 has
    overflowed 8 times; "prescaler": 1/256 where 1/64 is expected."""
    both = [timers(cpu, wrong if cpu == 9 else None) for cpu in (9, 7)]
    fails = {"cascade": (9, "timer 1 as the 8th is taken"), "prescaler": (9, "1/64 counts 4 times 1/256 or more")}
    return cartridge_of(*both, 29, 29, **({"fails": fails[wrong]} if wrong else {}))


def timers(cpu, wrong):
    p = Cases(cpu, "timers")
    kept = 0x02310000 + 0x100 * cpu                     # timers 1 and 2 as the 8th interrupt is taken

    def reload(n, v):
        p.st(TIMER + 4 * n, v, 16)

    def control(n, v):
        p.st(TIMER + 4 * n + 2, v, 16)

    def now(rd, n):
        p.ld(rd, TIMER + 4 * n, 16)

    def eighth():                                       # the handler: at its 8th call timer 0 stops
        p.dp("cmp", 0, 3, imm=8)
        p.b("not the 8th", cond=NE)
        control(0, 0)
        for n in (1, 2):
            now(1, n)
            p.li(0, kept + 4 * n)
            p.store(1, 0)
        p.label("not the 8th")

    def start():
        p.st(LOG[cpu], 0)
        p.st(IF, 0xFFFFFFFF)
        p.st(IE, 8)
        p.st(IME, 1)

    def stop():
        for n in range(4):
            control(n, 0)
        p.st(IME, 0)
    p.handler(eighth)
    p.interrupts(True)

    # 1. timer 1 counts timer 0's overflows, which ask for an interrupt each
    start()
    reload(1, 0)
    control(1, 0x80 if wrong == "cascade" else 0x84)
    reload(0, 0xC000)
    control(0, 0xC0)
    p.until(LOG[cpu], 0xFFFFFFFF, 8, "8 overflows of timer 0")
    p.mem_is(kept + 4, 8, "timer 1 as the 8th is taken", 0)
    p.spin(3000)                                        # (longer than an overflow takes to come)
    p.taken(8, "no 9th after timer 0 was stopped")
    p.mem_is(TIMER + 4, 8, "timer 1 after it", 0, read=16)
    stop()
    # ... without its interrupt: none is taken, timer 1 counts all the same
    start()
    reload(1, 0)
    control(1, 0x84)
    control(0, 0x80)
    p.until(TIMER + 4, 8, 8, "timer 1 at 8 with timer 0's interrupt off")
    p.taken(0, "no interrupt that is off")
    stop()
    # ... and many between two reads are all counted: timer 0 overflows every 64 counts, timer 2 counts at 1/64. Timer 2 is
    # started last and read first
    start()
    reload(1, 0)
    control(1, 0x84)
    reload(2, 0)
    reload(0, 0xFFC0)
    control(0, 0x80)
    control(2, 0x81)
    p.spin(3000)
    now(4, 2)
    now(5, 1)
    p.dp("cmp", 0, 4, imm=32)
    p.flag(6, HS)
    p.check(6, 1, "1/64 at 32 or more after a while")
    p.dp("cmp", 0, 5, rm=4)
    p.flag(6, HS)
    p.check(6, 1, "as many overflows of 64 counts, or more")
    stop()
    reload(0, 0xC000)
    # three in a row, the middle one from FFFE: the third goes on once for two overflows of the first
    start()
    reload(2, 0)
    control(2, 0x84)
    reload(1, 0xFFFE)
    control(1, 0x84)
    control(0, 0xC0)
    p.until(LOG[cpu], 0xFFFFFFFF, 8, "8 overflows under two timers")
    p.mem_is(kept + 8, 4, "timer 2 after 8 overflows of timer 0", 0)
    p.mem_is(kept + 4, 0xFFFE, "timer 1, back at its reload value", 0)
    stop()

    # 2. a new reload value: not in the counter until it starts again
    reload(3, 0)
    control(3, 0x83)
    reload(3, 0x8000)
    now(4, 3)
    p.dp("mov", 4, rm=4, shift="lsr", amount=15)
    p.check(4, 0, "a reload value written while it runs is not in the counter")
    control(3, 0x03)
    control(3, 0x83)
    now(4, 3)
    p.dp("mov", 5, rm=4, shift="lsr", amount=4)
    p.check(5, 0x800, "started again: from the new value")
    # 3. stopped, it stays; "on" written to one that is on starts nothing again
    control(3, 0)
    reload(3, 0)
    control(3, 0x81)
    p.spin(300)
    control(3, 0x01)
    now(4, 3)
    p.spin(300)
    now(5, 3)
    p.dp("cmp", 0, 4, imm=0)
    p.flag(6, NE)
    p.check(6, 1, "it had counted")
    p.dp("cmp", 0, 4, rm=5)
    p.flag(6, EQ)
    p.check(6, 1, "stopped: the same value later")
    control(3, 0x81)
    p.until(TIMER + 12, 0x10, 0x10, "timer 3 past 16")
    reload(3, 0x4000)
    control(3, 0x81)
    now(4, 3)
    p.dp("mov", 5, rm=4, shift="lsr", amount=14)
    p.check(5, 0, "on written again: no reload")
    p.dp("cmp", 0, 4, imm=0x10)
    p.flag(6, HS)
    p.check(6, 1, "... and it went on from where it was")
    control(3, 0)

    # 4. the prescalers. The faster is started first and read last, so it has had the longer time: no tolerance needed
    for n in range(3):
        reload(n, 0)
    for n, v in ((0, 0x82 if wrong == "prescaler" else 0x81), (1, 0x82), (2, 0x83)):
        control(n, v)
    p.until(TIMER + 8, 4, 4, "1/1024 at 4")
    for rd, n in ((4, 2), (5, 1), (6, 0)):
        now(rd, n)
    for slow, fast, what in ((4, 5, "1/256 counts 4 times 1/1024 or more"), (5, 6, "1/64 counts 4 times 1/256 or more")):
        p.dp("mov", 7, rm=slow, shift="lsl", amount=2)
        p.dp("cmp", 0, 7, rm=fast)
        p.flag(8, LS)
        p.check(8, 1, what)
    for n in range(3):
        control(n, 0)

    # 5. timer 0 has no timer below it: its count-up bit is "Not used in TM0CNT_H" (melonDS stops it: TimerStart)
    reload(0, 0)
    control(0, 0x85)
    p.spin(300)
    now(4, 0)
    p.dp("cmp", 0, 4, imm=0)
    p.flag(6, NE)
    p.check(6, 1, "timer 0 counts with its count-up bit set")
    control(0, 0)

    # from FFFF: an overflow at every count. The request comes, the counter is never seen elsewhere, it can be stopped
    p.st(IF, 0xFFFFFFFF)
    reload(3, 0xFFFF)
    control(3, 0xC0)
    p.until(IF, 0x40, 0x40, "timer 3 from FFFF asks", "IF")
    p.mem_is(TIMER + 12, 0xFFFF, "timer 3 from FFFF", 0, read=16)
    control(3, 0)
    p.st(IF, 0xFFFFFFFF)
    p.spin(300)
    p.ld(4, IF)
    p.mask(4, 0x78)
    p.check(4, 0, "all stopped: nobody asks", 0, "IF")
    for n in range(4):
        p.ld(4, TIMER + 4 * n + 2, 16)
        p.mask(4, 0x80)
        p.check(4, 0, "timer %d is off at the end" % n)
    return p


# ---- DMA --------------------------------------------------------------------------------------------------------
WORDS = (0x11111111, 0x22222222, 0x33333333, 0x44444444)
UP, DOWN, FIXED = 0, 1, 2


def dma(p, ch, src, dst, control):
    p.st(0x040000B0 + 12 * ch, src)
    p.st(0x040000B4 + 12 * ch, dst)
    p.st(0x040000B8 + 12 * ch, control)


def dma_units(wrong=False):
    """A DMA that starts at once, on each channel of each CPU: what lies at the destination and beside it, the enable
    bit gone by itself, the interrupt bit 8 + channel if asked for (GBATEK, GBA DMA Transfers). wrong: a count one too
    large, which must be seen in the word after the buffer."""
    a, b = (units(cpu, wrong and cpu == 9) for cpu in (9, 7))
    return cartridge_of(a, b, 76, 76, **({"fails": (9, "channel 0, up to up: the words")} if wrong else {}))


def units(cpu, wrong):
    p = Cases(cpu, "DMA")
    to = 0x02310004 if cpu == 9 else 0x02318004
    one, two, three, four = WORDS
    kinds = (                                           # source, destination, how they go, bits, units, what comes of it
        ("up to up", 0, 0, UP, UP, 32, 4, WORDS),
        ("down to up", 12, 0, DOWN, UP, 32, 4, WORDS[::-1]),
        ("fixed to up", 0, 0, FIXED, UP, 32, 4, (one,) * 4),
        ("up to down", 0, 12, UP, DOWN, 32, 4, WORDS[::-1]),
        ("up to fixed", 0, 0, UP, FIXED, 32, 4, (four, GUARD, GUARD, GUARD)),
        ("3 halfwords", 0, 0, UP, UP, 16, 3, (one, 0xDEAD2222, GUARD, GUARD)))
    p.data("src", (0x5A5A5A5A, *WORDS, 0xA5A5A5A5))      # (a word too many must not look like the guard)
    for k, kind in enumerate(kinds):
        p.data("want%d" % k, (GUARD, *kind[7], GUARD))
    for ch in range(4):
        def run(control, sat, dat):
            p.fill(to - 4, GUARD, 6)
            p.st(IF, 0xF00)
            dma(p, ch, ("src", 4 + sat), to + dat, control)

        def asked(want, what):
            p.ld(4, IF)
            p.mask(4, 0xF00)
            p.check(4, want, "channel %d, %s" % (ch, what), 0, "IF")
        for k, (name, sat, dat, sgo, dgo, bits, n, _) in enumerate(kinds):
            control = 0xC0000000 | (bits == 32) << 26 | sgo << 23 | dgo << 21 | n
            run(control + (wrong and ch == 0 and k == 0), sat, dat)
            p.same(to - 4, "want%d" % k, 6, "channel %d, %s: the words" % (ch, name), width=bits)
            p.mem_is(0x040000B8 + 12 * ch, control & 0x7FFFFFFF, "channel %d, %s: its control" % (ch, name), 0)
            asked(0x100 << ch, name + ": its interrupt alone")
        run(0x84000004, 0, 0)
        asked(0, "no interrupt that is off")
    return p


def dma_tcm(wrong=False):
    """The ARM9's DMA and the TCMs, which are the core's own and not on its bus (GBATEK, "Cache and TCM"; melonDS reads 0
    where only the ITCM is): a DMA into the ITCM (a null pointer among them) changes nothing there and ends as any other,
    one out of it gives 0; under the DTCM it finds main RAM. The CPU's own stores do reach both. wrong: the ITCM's word is
    taken to be the DMA's."""
    p, moved = Cases(9, "DMA"), 0x02320000
    out, one = 0x02310000, WORDS[0]
    p.data("src", WORDS)
    p.data("ones", (0x17C00001,) * 4)
    p.data("none", (0,) * 4)
    for ch in range(4):
        for bits, control in ((32, 0xC4000004), (16, 0xC0000008)):
            for place in (0, 0x00002000, 0x01FF8100):
                how = "channel %d, %d bits, %08X" % (ch, bits, place)
                p.fill(place, 0x17C00001, 4)
                p.st(IF, 0xF00)
                dma(p, ch, "src", place, control)
                p.same(place, "src" if wrong and not (ch or place) and bits == 32 else "ones", 4, how + ": the ITCM as the CPU left it", width=bits)
                p.mem_is(0x040000B8 + 12 * ch, control & 0x7FFFFFFF, how + ": the DMA over", 0)
                p.ld(4, IF)
                p.mask(4, 0xF00)
                p.check(4, 0x100 << ch, how + ": its interrupt", 0, "IF")
        p.fill(out, GUARD, 4)
        dma(p, ch, 0x00002000, out, 0x84000004)
        p.same(out, "none", 4, "channel %d out of the ITCM: 0" % ch, width=32)
    # main RAM with the DTCM over it, as the DMA and as the CPU have it (no call while it is moved: words one by one)
    p.st(moved + 0x100, 0x3A130001)
    p.st(moved + 0x104, 0x3A130002)
    p.word(0xEE198F11)                                  # mrc p15, 0, r8, c9, c1, 0: where it is
    p.li(0, moved | 0x0A)
    p.word(0xEE090F11)                                  # mcr p15, 0, r0, c9, c1, 0
    p.st(moved + 0x100, 0x0D7C0001)
    p.st(moved + 0x104, 0x0D7C0002)
    dma(p, 3, moved + 0x100, out, 0x84000001)
    dma(p, 3, "src", moved + 0x104, 0x84000001)
    p.mem_is(out, 0x3A130001, "a DMA out of main RAM under the DTCM")
    p.mem_is(moved + 0x104, 0x0D7C0002, "a DMA there: the DTCM as it was", where="DTCM")
    p.word(0xEE098F11)                                  # back
    p.mem_is(moved + 0x104, one, "a DMA there: main RAM has it")
    p.mem_is(moved + 0x100, 0x3A130001, "main RAM under the CPU's store")
    p.st(0x03000100, 0x0D7C0003)                        # (where the BIOS leaves the DTCM, over the shared WRAM)
    dma(p, 3, "src", 0x03000100, 0x84000001)
    p.mem_is(0x03000100, 0x0D7C0003, "a DMA to 03000100 under the DTCM: the DTCM as it was", where="DTCM")
    p.st(0x00002000, 0x0C900001)
    p.mem_is(0x01FFA000, 0x0C900001, "the CPU's store into the ITCM", where="ITCM")
    return cartridge_of(p, idle7(), 82, **({"fails": (9, "channel 0, 32 bits, 00000000: the ITCM as the CPU left it")} if wrong else {}))


def dma_blocks(wrong=False):
    """Many words at once to VRAM, OAM and the palettes, by DMA and by stm: all of them land as one after another would
    (GBATEK, VRAM; OAM and the palettes repeat each 2 KB) across the pages of a bank and from one bank into the next, where
    two banks lie at one address, where none does, past the repetition's end, by halfwords, one value for all. wrong: a word
    past the end is expected to be written."""
    p, src, cnt = Cases(9, "blocks"), 0x02310000, 0x04000240
    words = 0x60
    p.fill(src, 0x10203040, words, ramp=True)
    p.fill(src + 0x400, 0x55AA1234, words)              # (what a DMA of one value gives)
    p.fill(src + 0x800, 0, words)
    p.st(src + 0xC00, 0x55AA1234)
    p.st(cnt, 0x80808981)                               # A at 06000000, B behind it at 06020000, C and D the LCDC's
    p.st(0x04000304, 0x820F)                            # (both engines on: OAM and the palettes are there)

    def sent(name, to, control, n, source=src, want=src):
        p.fill(to - 4, GUARD, n + 2)
        dma(p, 3, source, to, control)
        p.same(to, want, n, name)
        p.mem_is(to + 4 * n, 0x10203040 + n if wrong and name == "in a page" else GUARD, name + ": the word after")
        p.mem_is(to - 4, GUARD, name + ": the word before")
    sent("in a page", 0x06000100, 0x84000000 | words, words)
    sent("over the end of a page", 0x06003F80, 0x84000000 | words, words)
    sent("over the end of a bank", 0x0601FF40, 0x84000000 | words, words)
    sent("by halfwords", 0x06007F42 - 2, 0x80000000 | 2 * words, words)
    sent("one value for all", 0x06003FC0, 0x85000000 | words, words, src + 0xC00, src + 0x400)
    sent("to the LCDC's address", 0x0685FF80, 0x84000000 | words, words)
    # by stm: eight registers over the end of a page
    p.fill(0x0600BFE0, GUARD, 16)
    p.li(0, src)
    p.word(0xE8900FF0)                                  # ldmia r0, {r4-r11}
    p.li(0, 0x0600BFF0)
    p.word(0xE8800FF0)                                  # stmia r0, {r4-r11}
    p.same(0x0600BFF0, src, 8, "stm over the end of a page")
    p.mem_is(0x0600BFEC, GUARD, "stm: the word before")
    p.mem_is(0x0600C010, GUARD, "stm: the word after")
    # ... and into the DTCM, which begins there: a store of the CPU's own finds it
    p.st(0x06004000, GUARD)
    p.word(0xEE198F11)                                  # mrc p15, 0, r8, c9, c1, 0: where it is
    p.li(1, 0x0600400A)
    p.li(2, 0x5A5A0001)
    p.li(3, 0x5A5A0002)
    p.li(0, 0x06003FFC)
    p.word(0xEE091F11)                                  # mcr p15, 0, r1, c9, c1, 0
    p.word(0xE880000C)                                  # stmia r0, {r2, r3}
    p.word(0xE5909004)                                  # ldr r9, [r0, #4]
    p.word(0xEE098F11)                                  # back
    p.check(9, 0x5A5A0002, "stm over the DTCM's beginning: in the DTCM", 32, "DTCM")
    p.mem_is(0x06003FFC, 0x5A5A0001, "... in VRAM before it")
    p.mem_is(0x06004000, GUARD, "... and not under it")
    # from a bank to where none is: B is off
    p.st(cnt, 0x80808081)
    p.fill(0x0601FF00, GUARD, 0x40)
    dma(p, 3, src, 0x0601FF80, 0x84000000 | words)
    p.same(0x0601FF80, src, 0x20, "out of the last bank: what lands")
    p.same(0x06020000, src + 0x800, 0x40, "... nothing behind it")
    # two banks at one address: in both
    p.st(cnt, 0x80808181)
    dma(p, 3, src, 0x06003F80, 0x84000000 | words)
    p.st(cnt, 0x80808080)
    p.same(0x06803F80, src, words, "two banks: in A")
    p.same(0x06823F80, src, words, "... and in B")
    # OAM and the palettes, past their end
    for name, at in (("OAM", 0x07000000), ("the palettes", 0x05000000)):
        p.fill(at, GUARD, 0x200)
        dma(p, 3, src, at + 0x780, 0x84000000 | words)
        p.same(at + 0x780, src, 0x20, name + ": up to the end")
        p.same(at, src + 0x80, words - 0x20, name + ": the rest at the beginning")
        p.mem_is(at + 4 * (words - 0x20), GUARD, name + ": the word after")
        dma(p, 3, src + 0xC00, at + 0x100, 0x81000000 | 2 * words)
        p.mem_is(at + 0x100, 0x12341234, name + ": one halfword for all")
        p.mem_is(at + 0x100 + 4 * words - 4, 0x12341234, name + ": ... the last")
        p.mem_is(at + 0x100 + 4 * words, GUARD, name + ": ... and no more")
    return cartridge_of(p, idle7(), 40, **({"fails": (9, "in a page: the word after")} if wrong else {}))


def dma_modes(wrong=False):
    """DMA that waits for something, and a count of 0. ARM9: HBlank (lines 0-191 only: "paused during V-Blank"), with
    repeat and without, stopped before the first; GXFIFO; the GBA slot, which is not there. ARM7: a count of 0 is 4000h
    units, 10000h on channel 3; a word at a time from the card; the GBA slot. The ARM9's count of 0, 200000h units, would
    go over the program: tests/dma_count.cpp. wrong: a repeating HBlank DMA is stopped only after a line of the frame
    after."""
    a, b = Cases(9, "DMA"), Cases(7, "DMA")
    src, to = 0x02311004, 0x02312004
    a.st(0x04000204, 0x6880, 16)                        # EXMEMCNT: the card and the GBA slot to the ARM7
    a.say(1)
    a.fill(src, 0, 200, ramp=True)

    def armed(control, words=194):
        a.fill(to - 4, GUARD, words)
        line(a, 200, "to start %08X" % control)
        dma(a, 0, src, to, control)

    def enabled(p, ch, want, what):
        p.ld(4, 0x040000B8 + 12 * ch)
        p.dp("mov", 4, rm=4, shift="lsr", amount=31)
        p.check(4, want, what)
    # one word a line, for a frame
    armed(0x96000001)
    line(a, 210, "still in the VBlank")
    a.mem_is(to, GUARD, "HBlank: nothing in the VBlank")
    line(a, 100, "HBlank DMA under way")
    line(a, 2 if wrong else 195, "HBlank DMA over")
    enabled(a, 0, 1, "HBlank, repeating: on until it is stopped")
    a.st(0x040000B8, 0)
    a.same(to, src, 192, "HBlank, repeating: a word for each of 192 lines")
    a.mem_is(to + 4 * 192, GUARD, "HBlank, repeating: no 193rd")
    a.mem_is(to - 4, GUARD, "HBlank, repeating: the word before")
    # once
    armed(0x94000001)
    line(a, 101, "after HBlank DMA once")
    a.mem_is(to, 0, "HBlank, once: its word")
    a.mem_is(to + 4, GUARD, "HBlank, once: no other")
    enabled(a, 0, 0, "HBlank, once: off by itself")
    # stopped before the first HBlank it could take
    armed(0x96000002)
    a.st(0x040000B8, 0)
    line(a, 102, "after HBlank DMA stopped before it began")
    a.mem_is(to, GUARD, "HBlank, stopped at once: no word")

    # seven words to GXFIFO: MTX_MODE 0, MTX_IDENTITY, MTX_MODE 2, MTX_IDENTITY, MTX_SCALE 2, 3, 4
    a.st(0x04000304, 0x820F, 16)
    a.data("commands", (0x15101510, 0, 2, 0x0000001B, 0x2000, 0x3000, 0x4000))
    dma(a, 1, "commands", 0x04000400, 0xBC400007)
    a.until(0x040000C4, 0x80000000, 0, "the GXFIFO's DMA done")
    a.until(0x04000600, 1 << 27, 0, "the geometry engine done", "GXSTAT")
    for i in range(4):
        for j in range(4):
            a.mem_is(0x04000640 + 16 * i + 4 * j, ((0x2000, 0x3000, 0x4000, 0x1000)[i] if i == j else 0),
                     "GXFIFO: the clip matrix, row %d, column %d" % (i, j), 32, "GXFIFO")
    # the GBA slot asks for nothing
    a.fill(to - 4, GUARD, 6)
    dma(a, 2, src, to, 0xB4000004)
    for n in (193, 103, 194):
        line(a, n, "ARM9 mode 6 waiting")
    a.fill(to + 0x100, GUARD, 6)
    a.same(to - 4, to + 0x100, 6, "ARM9 mode 6: no word in two VBlanks")
    enabled(a, 2, 1, "ARM9 mode 6: waiting still")
    a.st(0x040000D0, 0)

    # ---- the ARM7
    b.hear(1)
    big, dest = 0x02200000, 0x02240000
    b.fill(big, 0x5EED0000, 0x8001, ramp=True)
    for ch, half_words in ((0, 0x4000), (3, 0x10000)):
        n = half_words // 2
        b.st(dest - 4, GUARD)
        b.fill(dest, 0, n)
        b.st(dest + 4 * n, GUARD)
        dma(b, ch, big, dest, 0x80000000)
        b.same(dest, big, n, "ARM7 channel %d, a count of 0: %X halfwords" % (ch, half_words), width=16)
        b.mem_is(dest + 4 * n, GUARD, "ARM7 channel %d, a count of 0: none after them" % ch)
        b.mem_is(dest - 4, GUARD, "ARM7 channel %d, a count of 0: none before" % ch)
    # the card's words, one a time
    b.fill(dest, GUARD, 130)
    b.fill(big, 0xC0DE0000, 128, ramp=True)
    dma(b, 3, 0x04100010, dest, 0xA7000001)
    card_read(b)
    b.until(0x040001A4, 0x80000000, 0, "the card's read done", "card")
    b.same(dest, big, 128, "ARM7 mode 2: the card's 128 words", "card")
    b.mem_is(dest + 512, GUARD, "ARM7 mode 2: no 129th", 32, "card")
    b.st(0x040000DC, 0)
    # channel 1: the GBA slot, channel 0: the wireless; neither asks
    b.fill(dest, GUARD, 12)
    for ch in (0, 1):
        dma(b, ch, big, dest + 16 * ch, 0xB4000004)
    for n in (193, 103, 194):
        line(b, n, "ARM7 mode 3 waiting")
    b.fill(dest + 0x100, GUARD, 12)
    b.same(dest, dest + 0x100, 12, "ARM7 mode 3: no word in two VBlanks")
    for ch in (0, 1):
        enabled(b, ch, 1, "ARM7 mode 3, channel %d: waiting still" % ch)
        b.st(0x040000B8 + 12 * ch, 0)
    return cartridge_of(a, b, 40, 16, **({"fails": (9, "HBlank, repeating: no 193rd")} if wrong else {}))


# ---- irq_masks --------------------------------------------------------------------------------------------------
def irq_masks(wrong=False):
    """GBATEK, DS Interrupts: a request is in IF whether it is allowed or not; it is taken when IME, IE and the CPSR
    all let it, once. wrong: IE is left on where it should hold the request back."""
    a, b = (masks(cpu, wrong and cpu == 9) for cpu in (9, 7))
    return cartridge_of(a, b, 27 if wrong else 28, 28, **({"fails": (9, "IE = 0: not taken")} if wrong else {}))


def masks(cpu, wrong):
    p = Cases(cpu, "interrupts")

    def ask(timers):
        """One request of each of these timers, which are stopped then."""
        p.st(IF, 0xFFFFFFFF)
        for n in timers:
            p.st(TIMER + 4 * n, 0x00C0FF00)
        return sum(8 << n for n in timers)

    def asked(bits, what):
        p.until(IF, bits, bits, what + ": in IF", "IF")
        for n in range(2):
            p.st(TIMER + 4 * n + 2, 0, 16)

    def left(what):
        p.ld(4, IF)
        p.mask(4, 0x18)
        p.check(4, 0, what, 0, "IF")
    p.handler()
    for k, what in enumerate(("IME = 0", "IE = 0", "CPSR.I = 1")):
        p.interrupts(k != 2)
        p.st(IE, 8 if k != 1 or wrong else 0)
        p.st(IME, int(k != 0))
        bits = ask((0,))
        if k == 1 and wrong:                            # (it is taken at once: nothing is left in IF to wait for)
            p.spin(300)
            p.st(TIMER + 2, 0, 16)
        else:
            asked(bits, what)
            p.spin(300)
        p.taken(k, what + ": not taken")
        if k == 0:
            p.st(IME, 1)
        elif k == 1:
            p.st(IE, 8)
        else:
            p.interrupts(True)
        p.spin(300)
        p.taken(k + 1, what + " no more: taken")
        p.mem_is(LOG[cpu] + 4 * (k + 1), 8, what + ": as timer 0's", 0)
        left(what + ": gone from IF")
        p.spin(300)
        p.taken(k + 1, what + ": once")
    # two at once: the handler acknowledges the lower one alone, and is called again for the other
    p.st(IME, 0)
    p.st(IE, 0x18)
    asked(ask((0, 1)), "two at once")
    p.st(IME, 1)
    p.spin(300)
    p.taken(5, "two at once: two calls")
    p.mem_is(LOG[cpu] + 16, 0x18, "two at once: the first sees both", 0)
    p.mem_is(LOG[cpu] + 20, 0x10, "two at once: the second the one left", 0)
    left("two at once: both gone")
    # one that nobody allowed is not lost and not taken
    p.st(IE, 0x10)
    asked(ask((0,)), "beside IE")
    p.spin(300)
    p.taken(5, "beside IE: not taken")
    p.ld(4, IF)
    p.mask(4, 0x18)
    p.check(4, 8, "beside IE: still in IF", 0, "IF")
    p.st(IF, 8)
    p.st(IE, 8)
    p.spin(300)
    p.taken(5, "acknowledged before it is allowed: never taken")
    left("... and gone")
    return p


# ---- IPC --------------------------------------------------------------------------------------------------------
IPCSYNC, FIFOCNT, SEND, RECV = 0x04000180, 0x04000184, 0x04000188, 0x04100000


def bits_of(p, reg, mask, want, what, where):
    p.ld(4, reg)
    p.mask(4, mask)
    p.check(4, want, what, 0, where)


def ipc_sync_irq(wrong=False):
    """IPCSYNC (GBATEK, IPC): four bits to the other CPU, and an interrupt there if it is sent (bit 13) and allowed (bit
    14 of the other's). First to the ARM7, then to the ARM9. wrong: the first is sent without its request."""
    a, b = Cases(9, "IPCSYNC"), Cases(7, "IPCSYNC")
    for p in (a, b):
        p.handler()
        p.st(IPCSYNC, 0)
        p.st(IF, 0xFFFFFFFF)
        p.st(IE, 1 << 16)
        p.interrupts(True)
        p.st(IME, 1)

    def one_way(s, r, at, nibbles):
        # (what is sent, whether the other one allows the interrupt, how many it has taken then, why)
        rounds = ((0x2000, 0x4000, 1, "sent and allowed"), (0x2000, 0, 1, "sent, not allowed"), (0, 0x4000, 1, "allowed, not sent"))
        for k, ((send, allow, count, what), v) in enumerate(zip(rounds, nibbles)):
            r.st(IPCSYNC, allow)
            r.say(at + 2 * k)
            s.hear(at + 2 * k)
            s.st(IPCSYNC, (0 if wrong and at == 1 and k == 0 else send) | v << 8)
            s.say(at + 2 * k)
            r.hear(at + 2 * k)
            r.spin(300)
            bits_of(r, IPCSYNC, 0xF, v, what + ": the four bits", "IPCSYNC")
            r.taken(count, what + ": interrupts so far")
            bits_of(r, IF, 1 << 16, 0, what + ": none waits in IF", "IF")
            r.say(at + 2 * k + 1)
            s.hear(at + 2 * k + 1)
            s.say(at + 2 * k + 1)
            r.hear(at + 2 * k + 1)
        r.mem_is(LOG[r.cpu] + 4, 1 << 16, "what was taken is IF 16", 0, "interrupts")
        s.taken(0 if at == 1 else 1, "the sender takes none")
        r.say(at + 6)                                   # (answered before the other direction begins)
        s.hear(at + 6)
    one_way(a, b, 1, (5, 6, 7))
    one_way(b, a, 11, (0xA, 0xB, 0xC))
    return cartridge_of(a, b, 24, 24, **({"fails": (7, "sent and allowed: interrupts so far")} if wrong else {}))


def ipc_queue_9to7(wrong=False):
    return ipc_queue(9, wrong)


def ipc_queue_7to9(wrong=False):
    return ipc_queue(7, wrong)


def ipc_queue(sender, wrong):
    """The IPC FIFO from one CPU to the other (GBATEK, IPC): 16 words are kept in order, a 17th is refused with an error;
    "not empty" is asked once for all of them, "empty" once after the last; a read of an empty one gives the last word
    again, with an error; cleared, it holds nothing; off, it takes nothing. wrong: the 9th word is left out, 16 sent all
    the same."""
    s, r = Cases(sender, "IPC FIFO"), Cases(16 - sender, "IPC FIFO")

    def state(p, mask, want, what):
        bits_of(p, FIFOCNT, mask, want, what, "IPC FIFO")
    for p, bit in ((s, 17), (r, 18)):
        p.handler()
        p.st(IF, 0xFFFFFFFF)
        p.st(IE, 1 << bit)
        p.interrupts(True)
        p.st(IME, 1)
    r.st(FIFOCNT, 0xC408, 16)                           # on, "not empty" asked for, errors acknowledged
    r.say(1)

    s.hear(1)
    s.st(FIFOCNT, 0x4008, 16)                           # off
    s.st(SEND, 0xBAD)
    state(s, 0x4003, 1, "off: a word sent is not kept, and no error")
    s.say(1)
    r.hear(1)
    r.spin(300)
    state(r, 0x4300, 0x100, "the sender off: nothing comes")
    r.taken(0, "the sender off: nothing is asked")
    r.say(2)

    s.hear(2)
    s.st(FIFOCNT, 0xC008, 16)
    for k in range(1, 18):
        s.st(SEND, k + (wrong and k > 8))
        if k == 1:
            state(s, 0x4003, 0, "1 word: neither empty nor full")
            s.say(2)                                    # (taken by the receiver before the others come)
            s.hear(3)
        if k == 15:
            state(s, 0x4003, 0, "15 words: not full")
        if k == 16:
            state(s, 0x4003, 2, "16 words: full, no error")
    state(s, 0x4003, 0x4002, "a 17th: an error")
    s.st(FIFOCNT, 0x8004, 16)                           # "empty" asked for (the error stays: no 1 is written to it)
    state(s, 0xC407, 0xC006, "\"empty\" asked for while it is full")
    s.spin(300)
    s.taken(0, "... and it is not empty")
    s.say(3)
    r.hear(2)
    r.spin(300)
    r.taken(1, "\"not empty\" at the first word")
    r.say(3)
    r.hear(3)
    r.spin(300)
    r.taken(1, "\"not empty\" once for 16 words")
    state(r, 0x4300, 0x200, "the receiver sees it full")
    r.dp("mov", 5, imm=0)
    for k in range(1, 17):
        if k == 16:
            r.say(4)
            r.hear(4)
        r.ld(4, RECV)
        r.dp("add", 5, 5, rm=4)
        r.check(4, k, "word %d" % k, 32)
        if k == 1:
            state(r, 0x4300, 0, "one read: neither full nor empty")

    s.hear(4)
    s.spin(300)
    s.taken(0, "15 read: \"empty\" is not asked yet")
    s.say(4)

    r.check(5, 136, "their sum")
    state(r, 0x4300, 0x100, "all read: empty, no error")
    r.mem_is(RECV, 16, "read once more: the last word again")
    state(r, 0x4300, 0x4100, "... and an error")
    r.st(FIFOCNT, 0xC400, 16)
    state(r, 0xC700, 0x8500, "the error acknowledged, the rest as it was")
    r.taken(1, "no more \"not empty\" while it was read")
    r.say(5)

    s.hear(5)
    s.spin(300)
    s.taken(1, "\"empty\" once, after the last word")
    s.mem_is(LOG[sender] + 4, 1 << 17, "... as IF 17", 0, "interrupts")
    s.st(FIFOCNT, 0xC000, 16)
    state(s, 0xC407, 0x8001, "the sender's error acknowledged")
    for k in range(3):
        s.st(SEND, 0xA1 + k)
    state(s, 0x4003, 0, "3 words more")
    s.st(FIFOCNT, 0x8008, 16)
    state(s, 0x4003, 1, "cleared: empty")
    s.say(5)
    r.hear(5)
    r.spin(300)
    state(r, 0x4300, 0x100, "cleared: empty for the receiver")
    r.taken(2, "the 3 words asked once")
    r.mem_is(LOG[r.cpu] + 8, 1 << 18, "... as IF 18", 0, "interrupts")
    # "or ZERO (... if the FIFO was cleared via IPCFIFOCNT.3)"
    r.mem_is(RECV, 0, "cleared: a read gives 0", known=Known(16, "ipc_write (ndskit/runtime/system.cpp) keeps the last word through a clear"))
    state(r, 0x4300, 0x4100, "... and an error, nothing more")
    a, b = (s, r) if sender == 9 else (r, s)
    n = (18, 38) if sender == 9 else (38, 18)
    return cartridge_of(a, b, *n, **({"fails": (16 - sender, "word 9")} if wrong else {}))


# ---- gx_fifo_level ----------------------------------------------------------------------------------------------
def gx_fifo_level(wrong=False):
    """The geometry FIFO's request "less than half full" is a level (GBATEK, DS 3D Status): it cannot be acknowledged
    while its cause holds. Commands wait behind SWAP_BUFFERS until the VBlank: 64 leave the FIFO below half, 200 do
    not. Where exactly the half is (127 or 128, and the 4 commands ahead of the FIFO) is not said here. wrong: 100
    commands where 200 are expected."""
    a = Cases(9, "GXFIFO")

    def commands(n):
        a.li(0, 0x04000454)                             # MTX_IDENTITY, by its port
        a.dp("mov", 1, imm=0)
        a.li(2, n)
        top = "g%d" % len(a.labels)
        a.label(top)
        a.store(1, 0)
        a.dp("sub", 2, 2, imm=1, s=True)
        a.b(top, cond=NE)

    def asked(want, what):
        a.st(IF, 1 << 21)
        bits_of(a, IF, 1 << 21, want << 21, what, "IF")
    a.st(0x04000304, 0x820F, 16)
    a.st(0x04000600, 0)
    asked(0, "not allowed in GXSTAT: gone when acknowledged")
    a.st(0x04000600, 0x40000000)
    asked(1, "empty: back at once")
    line(a, 10, "far from a VBlank")
    a.st(0x04000540, 0)                                 # SWAP_BUFFERS
    commands(64)
    asked(1, "64 commands wait: back at once")
    bits_of(a, 0x04000600, 1 << 26, 0, "64 commands: not empty", "GXFIFO")
    commands(36 if wrong else 136)
    asked(0, "200 commands wait: gone")
    bits_of(a, 0x04000600, 3 << 25, 0, "200 commands: neither empty nor below half", "GXFIFO")
    line(a, 100, "before the VBlank")
    asked(0, "still gone before the VBlank")
    line(a, 200, "after it")
    a.until(0x04000600, 1 << 26, 1 << 26, "the commands have run")
    bits_of(a, IF, 1 << 21, 1 << 21, "it asks again by itself", "IF")
    asked(1, "empty again: back at once")
    a.st(0x04000600, 0)
    asked(0, "no longer allowed: gone")
    return cartridge_of(a, idle7(), 14, **({"fails": (9, "200 commands wait: gone")} if wrong else {}))


# ---- gx_fifo_full -----------------------------------------------------------------------------------------------
def gx_fifo_full(wrong=False):
    """The geometry FIFO holds 256 entries, a parameter each (GBATEK, DS 3D Geometry Commands): while a SWAP_BUFFERS waits for
    the VBlank a CPU that gives more is kept waiting, and so is one whose DMA gives them at once; a DMA in the FIFO's mode
    gives 112 words when it is below half full, and the CPU goes on meanwhile. Time goes on, and nothing is lost: each
    command moves the position matrix by one. Several swaps a frame take a VBlank each. wrong: a command more is expected."""
    a = Cases(9, "GXFIFO")
    BUSY, moved = 1 << 27, [0]

    def start(what):
        a.until(0x04000600, BUSY, 0, "the last swap done: " + what)
        line(a, 10, what)
        a.st(0x04000540, 0)                             # SWAP_BUFFERS

    def port(n):
        a.li(0, 0x04000470)                             # MTX_TRANS, by its port
        a.dp("mov", 1, imm=1)
        a.dp("mov", 4, imm=0)
        a.li(2, n)
        top = "g%d" % len(a.labels)
        a.label(top)
        for r in (1, 4, 4):
            a.store(r, 0)
        a.dp("sub", 2, 2, imm=1, s=True)
        a.b(top, cond=NE)
        moved[0] += n

    def all_there(what):
        a.until(0x04000600, BUSY, 0, "the engine done: " + what)
        a.mem_is(0x04000640 + 48, moved[0] + wrong, "none lost: " + what)
    a.st(0x04000304, 0x820F, 16)
    a.st(0x04000600, 0)
    for mode in (0, 1):                                 # MTX_MODE, MTX_IDENTITY
        a.st(0x04000440, mode)
        a.st(0x04000454, 0)
    start("80 commands")
    port(80)
    bits_of(a, 0x04000600, BUSY, BUSY, "240 entries: the CPU goes on", "GXFIFO")
    all_there("80 commands")
    start("300 commands")
    a.st(0x04000004, 0x10, 16)                          # DISPSTAT: an interrupt each HBlank
    a.st(IF, 0xFFFFFFFF)
    port(300)
    bits_of(a, 0x04000600, BUSY, 0, "900 entries: the CPU has waited", "GXFIFO")
    bits_of(a, IF, 2, 2, "HBlanks have passed meanwhile", "IF")
    a.st(0x04000004, 0, 16)
    all_there("300 commands")
    start("by stm")
    a.li(0, 0x04000400)
    a.li(4, 0x1C)                                       # MTX_TRANS, and no other command in the word
    a.dp("mov", 5, imm=1)
    a.dp("mov", 6, imm=0)
    a.dp("mov", 7, imm=0)
    a.li(2, 100)
    a.label("stm")
    a.word(0xE88000F0)                                  # stm r0, {r4-r7}
    a.dp("sub", 2, 2, imm=1, s=True)
    a.b("stm", cond=NE)
    moved[0] += 100
    bits_of(a, 0x04000600, BUSY, 0, "300 entries by stm: the CPU has waited", "GXFIFO")
    all_there("by stm")
    # DMA: 520 words, 160 commands
    a.data("many", (0x1C1C1C1C, *(1, 0, 0) * 4) * 40)
    start("DMA at once")
    dma(a, 1, "many", 0x04000400, 0x84400000 | 520)
    bits_of(a, 0x04000600, BUSY, 0, "DMA at once: the CPU has waited", "GXFIFO")
    bits_of(a, 0x040000C4, 1 << 31, 0, "DMA at once: off", "DMA")
    moved[0] += 160
    all_there("DMA at once")
    start("DMA by the FIFO")
    a.st(IF, 0xFFFFFFFF)
    dma(a, 1, "many", 0x04000400, 0xFC400000 | 520)
    bits_of(a, 0x04000600, BUSY, BUSY, "DMA by the FIFO: the CPU goes on", "GXFIFO")
    bits_of(a, 0x040000C4, 1 << 31, 1 << 31, "DMA by the FIFO: under way", "DMA")
    bits_of(a, IF, 1 << 9, 0, "DMA by the FIFO: no interrupt yet", "IF")
    bits_of(a, 0x04000600, 1 << 25, 0, "DMA by the FIFO: no longer below half", "GXFIFO")
    a.until(0x040000C4, 1 << 31, 0, "DMA by the FIFO: done", "DMA")
    bits_of(a, IF, 1 << 9, 1 << 9, "DMA by the FIFO: its interrupt", "IF")
    moved[0] += 160
    all_there("DMA by the FIFO")
    # 130 words of three MTX_PUSH each, which have no parameters: one part of it is more than there is room for. The CPU waits
    # inside of the DMA, and the VBlank that makes room does not begin it again: the stack has as many as were given
    a.data("pushes", (0x00111111,) * 130)
    start("DMA by the FIFO, packed")
    dma(a, 1, "pushes", 0x04000400, 0xFC400000 | 130)
    a.until(0x040000C4, 1 << 31, 0, "DMA by the FIFO, packed: done", "DMA")
    all_there("DMA by the FIFO, packed")
    bits_of(a, 0x04000600, 0x1F << 8, 3 * 130 % 32 << 8, "DMA by the FIFO, packed: each command once", "GXFIFO")
    # a swap after a swap: each waits for its own VBlank (a timer of 1024 cycles a step: 546 a frame)
    start("six swaps")
    a.st(0x04000100, 0x00830000)
    for k in range(6):
        if k:
            a.st(0x04000540, 0)
        port(100)
    a.ld(4, 0x04000100, 16)
    a.li(5, 5 * 546)
    a.dp("cmp", 0, 4, rm=5)
    a.flag(4, GE)
    a.check(4, 1, "six swaps: five frames and more")
    a.st(0x04000100, 0)
    all_there("six swaps")
    return cartridge_of(a, idle7(), 43, **({"fails": (9, "none lost: 80 commands")} if wrong else {}))


# ---- irq_own_way ------------------------------------------------------------------------------------------------
def irq_own_way(wrong=False):
    """A handler that goes to the interrupt's own function by a jump, and takes a return address of its own for it on a
    condition only (`ldrne lr, =after; bx r2`): then the function comes back to the handler, else straight to the BIOS.
    Both ways, 200 times, on each CPU; what was interrupted has its registers and flags again. wrong: one return more."""
    def program(cpu, wrong):
        a = Cases(cpu, "interrupts")
        base = LOG[cpu]

        # the handler as it is, with no more around it (a part of the kit's would be wrapped in a push and a pop)
        def count(off):
            a.li(0, base + off)
            a.ldr(1, 0)
            a.dp("add", 1, 1, imm=1)
            a.str_(1, 0)
        a.b("program")
        a.pool()
        a.label("irq")
        a.li(0, IE)
        a.ldr(1, 0)
        a.str_(1, 0, 4)                                 # (the timer's alone: acknowledged)
        count(0)
        a.li(2, "own")
        a.dp("and", 1, 1, imm=1, s=True)
        a.mem(False, 14, 13, -4, wb=True, cond=NE)
        a.ldr_lit(14, "back", NE)
        a.bx(2)
        a.label("back")
        a.word(lambda L, pc: L["after"])
        a.pool()
        a.label("own")
        count(4)
        a.bx(14)
        a.pool()
        a.label("after")
        count(8)
        a.mem(True, 14, 13, 4, pre=False)
        a.bx(14)
        a.pool()
        a.label("program")
        a.put(0x03003FFC if cpu == 9 else 0x0380FFFC, "irq")
        for off in (0, 4, 8):
            a.put(base + off, 0)
        a.st(IF, 0xFFFFFFFF)
        a.st(IE, 1 << 3)
        a.st(IME, 1)
        a.interrupts(True)
        for r in (4, 5, 6, 7, 8):
            a.li(r, 0x11111111 * r)
        a.st(TIMER, 0x00C00000 | 0x10000 - 2000)
        a.label("turn")
        a.li(0, base)
        a.ldr(1, 0)
        a.dp("cmp", 0, 1, imm=200)
        a.b("turn", cond=LS)
        a.st(IME, 0)
        a.st(TIMER, 0)
        for r in (4, 5, 6, 7, 8):
            a.check(r, 0x11111111 * r, "r%d as it was" % r)
        a.ld(4, base)
        a.ld(5, base + 4)
        a.dp("sub", 5, 4, rm=5)
        a.check(5, 0, "the function ran each time")
        a.ld(5, base + 8)
        a.dp("add", 4, 4, imm=1 + 2 * wrong)
        a.dp("rsb", 5, 5, rm=4, shift="lsr", amount=1)
        a.check(5, 0, "back in the handler every other time")
        return a
    a, b = program(9, wrong), program(7, False)
    return cartridge_of(a, b, 7, 7, **({"fails": (9, "back in the handler every other time")} if wrong else {}))
