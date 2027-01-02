"""Small cartridges, each of one thing a DS does, that say themselves whether it went right:

    python tests/roms.py [NAME ...] [--out DIR] [--frames 120] [--cases] [--blocks] [--melon MDSRUN]

Needs g++ and core/bin/nds-core (Linux or WSL). Each cartridge is made here (ARM9 at 0x02000000, ARM7 at
0x02380000), converted by the core, built with the headless host and run three ways: recompiled, interpreted
(NDS_INTERP) and checked against the interpreter (NDS_CHECK). Its ARM9 writes PASS or FAIL at 0x02300000 and
what it saw after it; the run reads them back (NDS_PEEK). A cartridge that does not finish in time fails too.
Some try many small things, each a case with a number (tests/romkit.py): --cases lists them with what was seen, and
how many there are by CPU, place and width. --melon runs those in melonDS too (tools/mdsrun, built) and says where it
differs from what is expected: for a rule in doubt, not a check. One named "x: ..." is x with a fault put in: it must
fail at the case it names, and passes only then.

  literal_write   a literal written by the program and read again by the same function
  unaligned       ldr, ldrh and ldrsh across their alignment, from the code and from data
  code_copy       a function written over by a copy of another one, then put back
  dma_code        the same by DMA
  code_moved      a block of code copied into the ITCM, to a place worked out as the program runs, and run there, then to
                  another place and to main RAM: recompiled at each (its own addresses are those of where it is, its
                  variable too), and nothing of it interpreted
  moved_changed   the same with an instruction of the copy changed, the block's own copy put back, and another block in
                  its place and back: what runs is what lies there
  moved_within    such a block calls the program, which runs a copy of it elsewhere and changes an instruction of the first
                  meanwhile: the first goes on where it is, as it is now
  cache_flush     an instruction written, the instruction cache invalidated, the function called
  timer_irq       a timer's interrupts counted by a handler of the program's own
  intr_wait       the same, each waited for with the BIOS's IntrWait
  ipc_sync        the ARM9 and the ARM7 answering each other through IPCSYNC
  ipc_fifo        ... through the IPC FIFO
  shared_ram      ... through a word of main RAM, 200 times: each CPU waits in a loop for the other
  dma_vblank      a DMA of each CPU that waits for VBlank
  timer_cascade   timer 2 counting timer 1's overflows
  gx_matrix       the geometry engine: 4x4 and 4x3 multiplications, the clip matrix, POS_TEST, VEC_TEST
  dma_display     a DMA in step with the start of display: a word a line, lines 2-193, then it stops
  mmem_capture    main memory display fed by DMA, captured into VRAM
  card_dma        a card read (512 bytes) taken by a card DMA (mode 5) into main RAM
  card_dma_other  a card DMA whose source is not the card's data port: it runs once, the CPU reads the words
  card_owner      the ARM7 reading the card's data port while the ARM9's read waits for its DMA: it takes nothing
  vcount_write    VCOUNT written: not outside lines 202-212, at the next line inside them, a byte at a time too
  vcount_irq      a VCOUNT written to the line before DISPSTAT's: its match interrupt comes two lines on
  timer_dma_fifo  at once: a timer's overflows counted by another's interrupt, a timer nobody waits on read twice,
                  a repeating VBlank DMA (its count and destination again each time) and the GXFIFO's interrupt
                  (FIFO empty), a level: back when acknowledged while its cause holds, gone while commands wait behind
                  SWAP_BUFFERS, back when the VBlank runs them
  thread_reuse    a thread made again and again on one stack (as the SDK's threads come and go), by a context save
                  and load of the SDK's form: each takes up the context it should, and the runtime's threads (each
                  with its host stack) do not grow with them: some are left for good after a save, some end
  own_switch, own_context, own_mode, own_escape, near_save, own_itcm, own_nowhere, own_many,
  far_jump, own_tasks, own_ring, own_blocks
                  threads and exception returns that are not the SDK's
                  (tests/roms_threads.py says each)
  memory_map      across the alignment, repetitions and ends of each memory, the DTCM over main RAM, on each CPU
  mmio_width      bytes, halves and words into registers: which bits take them, what is acknowledged, what stays
  vram_banks      banks at one address, switched off and back, lent to the ARM7
  maths           DIV and SQRT at their edges, the operands written in either order
  nothing_there   the empty GBA slot, an address past the registers
  timer_rules     when a timer takes its reload value, its prescalers, stopping, counting another's overflows
  dma_units       DMA at once: each channel and direction, by words and halves, the count, the end's interrupt
  dma_tcm         DMA to and from the addresses of the ITCM and the DTCM, which it does not reach
  dma_blocks      many words at once to VRAM, OAM and the palettes, by DMA and stm: over pages, banks and their ends
  dma_modes       DMA at HBlank, to GXFIFO, for the ARM7's card, a count of 0, and those that wait for what is not there
  irq_masks       a request behind IME, IE or the CPSR waits, and is taken once; two are taken one after the other
  irq_own_way     a handler whose jump to the interrupt's function is a call every other time (its lr set on a condition)
  ipc_sync_irq    IPCSYNC's nibble and its interrupt, both ways, allowed and not
  ipc_queue_9to7  the IPC FIFO at its ends: 16 words, a 17th, emptied, read once more, cleared, off; and _7to9
  gx_fifo_level   the GXFIFO's interrupt below half full: with 64 commands waiting, 200, and after them
  gx_fifo_full    the GXFIFO full behind a swap: the CPU waits for room, its DMA too, one in the FIFO's mode goes in parts
  wramcnt_refused the shared WRAM given to the ARM9, which the runtime cannot do: it stops at once and says so
  long_branch     Thumb: a function that goes on, by a bl, in a tail of its own past its end, which returns for it
                  after a call and a branch over 30 instructions; and calls by bl to a leaf of the same size
  known_jumps     a jump through a register that got its address on one of three paths, calls by bl to a leaf that
                  returns by mov pc, lr, and a jump through a table of addresses found from lr: nothing interpreted"""
import argparse
import collections
import concurrent.futures
import functools
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
import build                                            # noqa: E402
import roms_events                                      # noqa: E402
import roms_memory                                      # noqa: E402
import roms_threads                                     # noqa: E402
import runenv                                           # noqa: E402
from romkit import (AL, BASE7, BASE9, CARD_WORDS, EQ, FAIL, GE, IE, IF, IME, LT, NE, PASS, RES, SHARED, TAB,   # noqa: E402
                    Cases, Prog, call, card_read, idle7, ret)

RT = os.path.join(ROOT, "ndskit", "runtime")
HOST = os.path.join(ROOT, "platform", "headless")
RUNTIME = "core interp machine bios mmio system video gpu2d gx png cart spi sound input".split()


# ---- the tests: (ARM9 program, ARM7 program) ---------------------------------------------------
def literal_write():
    a = Prog(BASE9)
    call(a, "F")
    a.dp("mov", 4, 0, rm=0)
    a.li(1, "Flit")
    a.dp("mov", 2, 0, imm=9)
    a.str_(2, 1)
    call(a, "F")
    a.dp("mov", 5, 0, rm=0)
    a.finish([(4, 7, "eq"), (5, 9, "eq")])
    a.label("F")
    a.word(0xE59F0000)                                  # ldr r0, [pc]: the word after bx lr
    a.bx(14)
    a.label("Flit")
    a.word(7)
    return a, idle7()


def unaligned():
    a = Prog(BASE9)
    a.word(0xE59F4001)                                  # ldr r4, [pc, #1]: the word at +8, rotated by 8
    a.b("o1")
    a.word(0x44332211)
    a.label("o1")
    a.word(0xE1DF50B1)                                  # ldrh r5, [pc, #1]: the ARM9 reads the halfword at +8
    a.b("o2")
    a.word(0x44338011)
    a.label("o2")
    a.word(0xE1DF60F3)                                  # ldrsh r6, [pc, #3]: ... at +10
    a.b("o3")
    a.word(0x80112233)
    a.label("o3")
    a.li(1, "data")
    a.dp("add", 1, 1, imm=3)
    a.ldr(7, 1)                                          # ldr r7, [data + 3]: rotated by 24
    a.finish([(4, 0x11443322, "eq"), (5, 0x8011, "eq"), (6, 0xFFFF8011, "eq"), (7, 0x33221144, "eq")])
    a.label("data")
    a.word(0x44332211)
    return a, idle7()


def copy_words(a, src, dst, n):
    a.li(1, src)
    a.li(2, dst)
    for k in range(n):
        a.ldr(3, 1, 4 * k)
        a.str_(3, 2, 4 * k)


def code_copy():
    a = Prog(BASE9)
    call(a, "F")
    a.dp("mov", 4, 0, rm=0)
    copy_words(a, "G", "F", 2)
    call(a, "F")
    a.dp("mov", 5, 0, rm=0)
    copy_words(a, "H", "F", 2)
    call(a, "F")
    a.dp("mov", 6, 0, rm=0)
    a.finish([(4, 1, "eq"), (5, 2, "eq"), (6, 1, "eq")])
    for name, n in (("F", 1), ("G", 2), ("H", 1)):
        a.label(name)
        a.word(ret(n))
        a.bx(14)
    return a, idle7()


def moved_block(a, n):
    """Code that can be anywhere, from label B to B_end: r0 = 21104 + n (hexadecimal), r1 = its own address. It uses all
    that knows where it is: a call and a jump table in it, a table read and a variable written from pc."""
    def adr(rd, to):                                    # add rd, pc, #...
        a.word(lambda L, pc: 0xE28F0000 | rd << 12 | L[to] - pc - 8 if L[to] >= pc + 8 else 0xE24F0000 | rd << 12 | pc + 8 - L[to])
    B = "B%d" % n
    a.label(B)
    a.push([4, 14])
    a.dp("mov", 4, 0, imm=0)
    a.b(B + "in", link=True)
    a.dp("add", 4, 4, rm=0)                             # n
    a.dp("mov", 1, 0, imm=3)
    a.label(B + "loop")
    a.dp("add", 4, 4, imm=1)
    a.dp("sub", 1, 1, imm=1, s=True)
    a.b(B + "loop", cond=NE)                            # + 3
    adr(2, B + "tab")
    a.ldr(3, 2, 4)
    a.dp("add", 4, 4, rm=3)                             # + 100
    adr(2, B + "var")
    a.ldr(3, 2)
    a.dp("add", 3, 3, imm=1)
    a.str_(3, 2)
    a.dp("add", 4, 4, rm=3)                             # + 1001, the first time in each place
    a.dp("mov", 0, 0, imm=1)
    a.dp("cmp", 0, 0, imm=1)
    a.word(0x908FF100)                                  # addls pc, pc, r0, lsl #2
    a.b(B + "out")
    a.b(B + "c0")
    a.b(B + "c1")
    a.label(B + "c0")
    a.dp("add", 4, 4, imm=0x10000)
    a.b(B + "out")
    a.label(B + "c1")
    a.dp("add", 4, 4, imm=0x20000)
    a.label(B + "out")
    adr(1, B)
    a.dp("mov", 0, 0, rm=4)
    a.pop([4, 15])
    a.label(B + "in")
    a.word(ret(n))
    a.bx(14)
    a.label(B + "tab")
    a.word(0x7FFF)
    a.word(0x100)
    a.label(B + "var")
    a.word(0x1000)
    a.label(B + "end")


def moved_to(a, n, place, into):
    """Block n copied to the place the word at SHARED + 4 * place says, and called: what it gives, and how far its own
    address is from there, into two registers."""
    a.li(3, SHARED + 4 * place)
    a.li(0, "B%d" % n)
    a.ldr(1, 3)
    a.dp("mov", 2, 0, imm=0x84)                         # (its size: what the recompiler goes by, with the source)
    call(a, "copy")
    run_at(a, place, into)


def run_at(a, place, into):
    a.li(3, SHARED + 4 * place)
    a.ldr(3, 3)
    a.bx(3, link=True)
    a.li(3, SHARED + 4 * place)
    a.ldr(3, 3)
    a.dp("mov", into, 0, rm=0)
    a.dp("sub", into + 1, 1, rm=3)


def moved_end(a, checks, blocks):
    a.finish(checks)
    a.label("copy")                                     # r0 from, r1 to, r2 bytes
    a.dp("sub", 2, 2, imm=4, s=True)
    a.word(0xA4903004)                                  # ldrge r3, [r0], #4
    a.word(0xA4813004)                                  # strge r3, [r1], #4
    a.b("copy", cond=GE)
    a.bx(14)
    for n in blocks:
        moved_block(a, n)
        a.word(lambda L, pc, n=n: 0 if L["B%dend" % n] - L["B%d" % n] == 0x84 else 1 // 0)


def code_moved():
    a = Prog(BASE9)
    for k, at in enumerate((0x01FF9234, 0x01FFA008, 0x02200010)):
        a.put(SHARED + 4 * k, at)
    moved_to(a, 1, 0, 4)
    moved_to(a, 1, 1, 6)
    moved_to(a, 1, 2, 8)
    run_at(a, 2, 9)                                     # (its variable is one more there now)
    moved_end(a, [(4, 0x21105, "eq"), (5, 0, "eq"), (6, 0x21105, "eq"), (7, 0, "eq"), (8, 0x21105, "eq"), (9, 0x21106, "eq"), (10, 0, "eq")], [1])
    return a, idle7(), {"log_not": r"interpreted \(lr"}


def moved_changed():
    a = Prog(BASE9)
    a.put(SHARED, 0x01FF9234)
    moved_to(a, 1, 0, 4)
    a.li(1, SHARED)                                     # its mov r0, #1, in the copy, made mov r0, #7
    a.ldr(1, 1)
    a.li(2, ret(7))
    a.str_(2, 1, 0x70)
    run_at(a, 0, 5)
    moved_to(a, 1, 0, 6)
    moved_to(a, 2, 0, 7)
    moved_to(a, 1, 0, 8)
    moved_end(a, [(4, 0x21105, "eq"), (5, 0x2110C, "eq"), (6, 0x21105, "eq"), (7, 0x21106, "eq"), (8, 0x21105, "eq"), (9, 0, "eq")], [1, 2])
    return a, idle7()


def moved_within():
    a = Prog(BASE9)
    for k, at in enumerate((0x01FF9234, 0x01FFA008)):
        a.put(SHARED + 4 * k, at)
    for k in (0, 1):
        a.li(3, SHARED + 4 * k)
        a.li(0, "N")
        a.ldr(1, 3)
        a.dp("mov", 2, 0, imm=0x84)
        call(a, "copy")
    a.li(0, "meanwhile")                                # the first copy, given this to call
    a.li(3, SHARED)
    a.ldr(3, 3)
    a.bx(3, link=True)
    a.li(3, SHARED)
    a.ldr(3, 3)
    a.dp("mov", 4, 0, rm=0)
    a.dp("sub", 5, 1, rm=3)
    a.li(3, SHARED + 4)
    a.ldr(3, 3)
    a.dp("sub", 6, 6, rm=3)
    moved_end(a, [(4, 61, "eq"), (5, 0, "eq"), (6, 0, "eq")], [])
    a.label("meanwhile")                                # the second copy, given nothing to call; its address in r6
    a.push([4, 14])
    a.dp("mov", 0, 0, imm=0)
    a.li(3, SHARED + 4)
    a.ldr(3, 3)
    a.bx(3, link=True)
    a.dp("mov", 6, 0, rm=1)
    a.li(3, SHARED)                                     # the first copy's add r4, r4, #35 made #36
    a.ldr(3, 3)
    a.li(2, 0xE2844024)
    a.str_(2, 3, 0x70)
    a.pop([4, 15])
    a.pool()
    a.label("N")                                        # r0: what to call half way, or 0. Gives 60 and its own address
    a.push([4, 14])
    a.dp("mov", 4, 0, imm=0)
    for _ in range(13):
        a.dp("add", 4, 4, imm=1)
    a.dp("cmp", 0, 0, imm=0)
    a.b("Nnone", cond=EQ)
    a.bx(0, link=True)
    a.label("Nnone")
    a.dp("mov", 0, 0, imm=12)
    a.label("Nloop")                                    # (a loop, a jump table, and its address: each from where it is)
    a.dp("add", 4, 4, imm=1)
    a.dp("sub", 0, 0, imm=1, s=True)
    a.b("Nloop", cond=NE)
    a.dp("mov", 0, 0, imm=1)
    a.dp("cmp", 0, 0, imm=1)
    a.word(0x908FF100)                                  # addls pc, pc, r0, lsl #2
    a.b("Nout")
    a.b("Nout")
    a.b("Nc1")
    a.label("Nc1")
    a.dp("add", 4, 4, imm=35)
    a.label("Nout")
    a.word(lambda L, pc: 0xE24F1000 | pc + 8 - L["N"])  # sub r1, pc, #...
    a.dp("mov", 0, 0, rm=4)
    a.pop([4, 15])
    a.word(lambda L, pc: 0 if pc - L["N"] == 0x80 else 1 // 0)
    return a, idle7()


def dma_code():
    a = Prog(BASE9)
    call(a, "F")
    a.dp("mov", 4, 0, rm=0)
    a.put(0x040000B0, "G")
    a.put(0x040000B4, "F")
    a.put(0x040000B8, 0x84000002)                       # 2 words, now
    a.wait(0x040000B8, 0x80000000, 0)
    call(a, "F")
    a.dp("mov", 5, 0, rm=0)
    a.finish([(4, 1, "eq"), (5, 2, "eq")])
    for name, n in (("F", 1), ("G", 2)):
        a.label(name)
        a.word(ret(n))
        a.bx(14)
    return a, idle7()


def cache_flush():
    a = Prog(BASE9)
    call(a, "F")
    a.dp("mov", 4, 0, rm=0)
    a.li(1, "F")
    a.li(2, ret(3))
    a.str_(2, 1)
    a.dp("mov", 0, 0, imm=0)
    a.word(0xEE070F15)                                  # mcr p15, 0, r0, c7, c5, 0: the instruction cache let go
    call(a, "F")
    a.dp("mov", 5, 0, rm=0)
    a.finish([(4, 1, "eq"), (5, 3, "eq")])
    a.label("F")
    a.word(ret(1))
    a.bx(14)
    return a, idle7()


def timers(wait):
    a = Prog(BASE9)
    a.put(SHARED, 0)
    a.put(0x03003FFC, "irq")                             # the handler, where the BIOS looks for it
    a.put(0x04000100, 0xC000, half=True)                 # timer 0: from 0xC000, every 16384 cycles
    a.put(0x04000102, 0xC0, half=True)                   # on, with its interrupt
    a.put(IE, 8)
    a.put(IME, 1)
    a.mrs(0)
    a.dp("bic", 0, 0, imm=0x80)
    a.msr(1, rm=0)                                       # interrupts let in
    if wait:
        for _ in range(20):
            a.dp("mov", 0, 0, imm=1)
            a.dp("mov", 1, 0, imm=8)
            a.word(0xEF040000)                           # swi IntrWait
    else:
        a.wait(SHARED, 0xFFFFFFFF, 20, cond=GE)
    a.put(IME, 0)
    a.li(1, SHARED)
    a.ldr(4, 1)
    a.finish([(4, 20, "ge")])
    a.label("irq")                                       # count; acknowledge; tell IntrWait
    a.li(0, SHARED)
    a.ldr(1, 0)
    a.dp("add", 1, 1, imm=1)
    a.str_(1, 0)
    a.put(IF, 8)
    a.li(0, 0x03003FF8)
    a.ldr(1, 0)
    a.dp("orr", 1, 1, imm=8)
    a.str_(1, 0)
    a.bx(14)
    a.pool()
    return a, idle7()


def timer_irq():
    return timers(False)


def intr_wait():
    return timers(True)


def ipc_sync():
    a = Prog(BASE9)
    a.put(0x04000180, 0x500)                             # out: 5
    a.wait(0x04000180, 0xF, 6)                           # in: 6
    a.li(0, 0x04000180)
    a.ldr(4, 0)
    a.dp("and", 4, 4, imm=0xF)
    a.finish([(4, 6, "eq")])
    b = Prog(BASE7)
    b.wait(0x04000180, 0xF, 5)
    b.put(0x04000180, 0x600)
    b.label("end")
    b.b("end")
    b.pool()
    return a, b


def ipc_fifo():
    a = Prog(BASE9)
    a.put(0x04000184, 0x8008)                            # on, the send side emptied
    a.put(0x04000188, 0x1234)
    a.wait(0x04000184, 0x100, 0)                         # until something is received
    a.li(0, 0x04100000)
    a.ldr(4, 0)
    a.finish([(4, 0x1235, "eq")])
    b = Prog(BASE7)
    b.put(0x04000184, 0x8008)
    b.wait(0x04000184, 0x100, 0)
    b.li(0, 0x04100000)
    b.ldr(1, 0)
    b.dp("add", 1, 1, imm=1)
    b.li(0, 0x04000188)
    b.str_(1, 0)
    b.label("end")
    b.b("end")
    b.pool()
    return a, b


def shared_ram():
    """For i in 1..200: the ARM9 writes i at SHARED and waits for i at SHARED + 4, which the ARM7 writes back."""
    a = Prog(BASE9)
    a.put(SHARED + 4, 0)
    a.dp("mov", 4, 0, imm=0)
    a.label("next")
    a.dp("add", 4, 4, imm=1)
    a.li(5, SHARED)
    a.str_(4, 5)
    a.label("wait")
    a.ldr(6, 5, 4)
    a.dp("cmp", 0, 6, rm=4)
    a.b("wait", cond=NE)
    a.dp("cmp", 0, 4, imm=200)
    a.b("next", cond=LT)
    a.finish([(6, 200, "eq")])
    b = Prog(BASE7)
    b.li(5, SHARED)
    b.label("loop")
    b.ldr(6, 5)
    b.ldr(7, 5, 4)
    b.dp("cmp", 0, 6, rm=7)
    b.word(0x15856004)                                   # strne r6, [r5, #4]
    b.b("loop")
    b.pool()
    return a, b


def dma_vblank():
    """DMA 0 of the ARM9 waiting for VBlank: nothing copied at once, the word there after it; the ARM7's DMA 1 too,
    which says what it saw at SHARED + 8, + 12."""
    a = Prog(BASE9)
    a.put(SHARED + 8, 0)
    a.put(SHARED + 12, 0)
    a.put(SHARED + 16, 0)
    a.put(0x040000B0, "src")
    a.put(0x040000B4, SHARED)
    a.put(0x040000B8, 0x8C000001)                       # 1 word, at VBlank (mode 1)
    a.li(0, SHARED)
    a.ldr(4, 0)                                          # not yet
    a.wait(SHARED, 0xFFFFFFFF, 0x12345678)
    a.ldr(5, 0)
    a.wait(SHARED + 16, 0xFFFFFFFF, 1)                   # the ARM7 is done
    a.li(0, SHARED)
    a.ldr(6, 0, 8)
    a.ldr(7, 0, 12)
    a.finish([(4, 0, "eq"), (5, 0x12345678, "eq"), (6, 0, "eq"), (7, 0x9ABCDEF0, "eq")])
    a.label("src")
    a.word(0x12345678)
    b = Prog(BASE7)
    b.put(SHARED + 4, 0)
    b.put(0x040000BC, "src7")
    b.put(0x040000C0, SHARED + 4)
    b.put(0x040000C4, 0x94000001)                       # DMA 1: 1 word at VBlank (mode 1, bits 28-29)
    b.li(0, SHARED + 4)
    b.ldr(6, 0)
    b.li(0, SHARED + 8)
    b.str_(6, 0)
    b.wait(SHARED + 4, 0xFFFFFFFF, 0x9ABCDEF0)
    b.li(0, SHARED + 4)
    b.ldr(6, 0)
    b.li(0, SHARED + 12)
    b.str_(6, 0)
    b.put(SHARED + 16, 1)
    b.label("end")
    b.b("end")
    b.label("src7")
    b.word(0x9ABCDEF0)
    b.pool()
    return a, b


def timer_cascade():
    """Timer 2 counting the overflows of timer 1 (which counts from 0xFFF0): 5 of them at least."""
    a = Prog(BASE9)
    a.put(0x04000104, 0xFFF0, half=True)
    a.put(0x0400010A, 0x84, half=True)                   # timer 2: on, counting timer 1's overflows
    a.put(0x04000106, 0x80, half=True)                   # timer 1: on
    a.label("t")
    a.li(0, 0x04000108)
    a.word(0xE1D040B0)                                   # ldrh r4, [r0]
    a.dp("cmp", 0, 4, imm=5)
    a.b("t", cond=LT)
    a.finish([(4, 5, "ge")])
    return a, idle7()


def fx(v):
    return int(round(v * 4096)) & 0xFFFFFFFF


def gx_matrix():
    """The geometry engine's matrices: the projection made of a 4x4 and a 4x3 multiplication of identity,
    the position matrix identity, read back as the clip matrix; then POS_TEST and VEC_TEST on them."""
    m44 = [[1, 0, 0, 0], [0, 2, 0, 0], [0, 0, 1, 0], [3, 0, 0, 1]]     # rows: a translation by x 3, y scaled by 2
    m43 = [[0, 1, 0], [1, 0, 0], [0, 0, 1], [0, 0, 0.5]]             # x and y swapped, z moved by 0.5
    full43 = [r + [0] for r in m43[:3]] + [m43[3] + [1]]
    def mul(p, q):                                       # DS: the new matrix is parameter x current
        return [[sum(p[i][k] * q[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
    clip = mul(full43, mul(m44, [[float(i == j) for j in range(4)] for i in range(4)]))
    a = Prog(BASE9)
    a.put(0x04000304, 0x820F)                            # POWCNT1: the 3D on
    for mode in (2, 0):
        a.put(0x04000440, mode)                          # MTX_MODE
        a.put(0x04000454, 0)                             # MTX_IDENTITY
    for row in m44:
        for v in row:
            a.put(0x04000460, fx(v))                     # MTX_MULT_4x4
    for row in m43:
        for v in row:
            a.put(0x04000464, fx(v))                     # MTX_MULT_4x3
    a.put(0x040005C4, (fx(1) & 0xFFFF) | (fx(2) & 0xFFFF) << 16)   # POS_TEST (1, 2, -1)
    a.put(0x040005C4, fx(-1) & 0xFFFF)
    a.wait(0x04000600, 1 << 27, 0)                       # GXSTAT: not busy
    a.put(0x040005C8, (256 & 0x3FF) | (-128 & 0x3FF) << 10 | (64 & 0x3FF) << 20)   # VEC_TEST (0.5, -0.25, 0.125)
    a.wait(0x04000600, 1 << 27, 0)
    pos = [sum(v * clip[r][c] for r, v in enumerate([1, 2, -1, 1])) for c in range(4)]
    checks = []
    for r, (i, j) in zip((4, 5, 6, 7), ((0, 0), (0, 1), (3, 0), (3, 3))):
        a.li(0, 0x04000640 + 4 * (4 * i + j))            # CLIPMTX_RESULT, row i, column j
        a.ldr(r, 0)
        checks.append((r, fx(clip[i][j]), "eq"))
    a.li(0, 0x04000620)                                  # POS_RESULT x, y, w
    for r, k in ((8, 0), (9, 1), (10, 3)):
        a.ldr(r, 0, 4 * k)
        checks.append((r, fx(pos[k]), "eq"))
    a.li(0, 0x04000630)                                  # VEC_RESULT x, y (16 bits each): the vector matrix is identity
    a.ldr(1, 0)
    checks.append((1, fx(0.5) & 0xFFFF | (fx(-0.25) & 0xFFFF) << 16, "eq"))
    a.finish(checks)
    return a, idle7()


def dma_display():
    """ARM9 DMA mode 3 (start of display), repeating, one word a line from VBlank on: lines 2-193 give 192 words,
    then it stops by itself (its enable bit clears)."""
    buf = 0x02200000
    a = Prog(BASE9)
    for k in (0, 191, 192):
        a.put(buf + 4 * k, 0)
    a.wait(0x04000004, 0x01FF0000, 200 << 16)            # VCOUNT 200: in VBlank
    a.put(0x040000B0, "word")
    a.put(0x040000B4, buf)
    a.put(0x040000B8, 0x9F000001)                        # on, mode 3, 32-bit, repeat, source fixed, 1 word
    a.wait(0x040000B8, 0x80000000, 0)
    a.li(0, buf)
    a.ldr(4, 0)
    a.ldr(5, 0, 191 * 4)
    a.ldr(6, 0, 192 * 4)
    a.finish([(4, 0xA5A5A5A5, "eq"), (5, 0xA5A5A5A5, "eq"), (6, 0, "eq")])
    a.label("word")
    a.word(0xA5A5A5A5)
    return a, idle7()


def mmem_capture():
    """Main memory display: ARM9 DMA mode 4 feeding DISP_MMEM_FIFO 4 words at a time from a picture in main RAM,
    a display capture of it (source B, the FIFO) into VRAM bank A; three words of it read back."""
    pic, inc, n = 0x02100000, 0x00070005, 256 * 192 // 2
    a = Prog(BASE9)
    a.li(0, pic)                                         # the picture: word k = 0x12345 + k * inc
    a.li(1, 0x12345)
    a.li(2, pic + 4 * n)
    a.li(3, inc)
    a.label("fill")
    a.mem(False, 1, 0, 4, pre=False)
    a.dp("add", 1, 1, rm=3)
    a.dp("cmp", 0, 0, rm=2)
    a.b("fill", cond=LT)
    a.put(0x04000304, 0x820F)                            # POWCNT1
    a.put(0x04000240, 0x80)                              # VRAMCNT_A: bank A on, LCDC
    a.wait(0x04000004, 0x01FF0000, 200 << 16)
    a.put(0x04000000, 0x00030000)                        # DISPCNT: main memory display
    a.put(0x040000B0, pic)
    a.put(0x040000B4, 0x04000068)                        # DISP_MMEM_FIFO
    a.put(0x040000B8, 0xA6400004)                        # on, mode 4, 32-bit, repeat, destination fixed, 4 words
    a.put(0x04000064, 0xA2300000)                        # DISPCAPCNT: on, source B from the FIFO, 256x192, bank A
    a.wait(0x04000064, 0x80000000, 0)
    a.put(0x040000B8, 0)
    checks = []
    for r, px in zip((4, 5, 6), (0, 100 * 256 + 50, 191 * 256 + 254)):
        a.li(0, 0x06800000 + 2 * px)
        a.ldr(r, 0)
        a.li(2, 0x7FFF7FFF)
        a.dp("and", r, r, rm=2)
        checks.append((r, (0x12345 + px // 2 * inc) & 0x7FFF7FFF, "eq"))
    a.finish(checks)
    return a, idle7()


# ---- the card: its words at 0x8000 (cartridge() puts them there) ---------------------------------------------
def card_dma():
    """DMA 3 of the ARM9 in card mode (5), repeating, one word a time from the data port: all 128 words come."""
    buf = 0x02200000
    a = Prog(BASE9)
    a.put(buf, 0)
    a.put(buf + 508, 0)
    a.put(0x040000D4, 0x04100010)
    a.put(0x040000D8, buf)
    a.put(0x040000DC, 0xAF000001)                        # on, mode 5, 32-bit, repeat, source fixed, 1 word
    card_read(a)
    a.wait(0x040001A4, 0x80000000, 0)                    # the read done
    a.li(0, buf)
    a.ldr(4, 0)
    a.ldr(5, 0, 508)
    a.finish([(4, 0xC0DE0000, "eq"), (5, 0xC0DE007F, "eq")])
    return a, idle7()


def card_dma_other():
    """A card-mode DMA whose source is a word of RAM, not the data port: it takes no word from the card, so it is
    not run again for the same word (no endless loop); the ARM9 then reads the 128 words itself."""
    buf = 0x02200000
    a = Prog(BASE9)
    a.put(buf, 0)
    a.put(buf + 4, 0)                                    # (where a second run of the DMA would write)
    a.put(buf + 0x100, 0x5A5A5A5A)
    a.put(0x040000D4, buf + 0x100)
    a.put(0x040000D8, buf)
    a.put(0x040000DC, 0xAF000001)
    card_read(a)
    a.li(6, 0)                                           # r6: the first word read, r5: the last
    a.li(7, 128)
    a.label("rd")
    a.li(0, 0x04100010)
    a.ldr(5, 0)
    a.dp("cmp", 0, 6, imm=0)
    a.dp("mov", 6, rm=5, cond=EQ)
    a.dp("sub", 7, 7, imm=1, s=True)
    a.b("rd", cond=NE)
    a.wait(0x040001A4, 0x80000000, 0)
    a.li(0, buf)
    a.ldr(4, 0)
    a.ldr(8, 0, 4)
    a.finish([(4, 0x5A5A5A5A, "eq"), (6, 0xC0DE0000, "eq"), (5, 0xC0DE007F, "eq"), (8, 0, "eq")])
    return a, idle7()


def card_owner():
    """The ARM9 starts a read for its card DMA and tells the ARM7, which reads the data port at once: the ARM7 takes
    nothing (the card is the ARM9's), the ARM9's DMA gets all 128 words."""
    buf = 0x02200000
    a = Prog(BASE9)
    a.put(SHARED, 0)
    a.put(SHARED + 4, 0)
    a.put(buf, 0)
    a.put(buf + 508, 0)
    a.put(0x040000D4, 0x04100010)
    a.put(0x040000D8, buf)
    a.put(0x040000DC, 0xAF000001)
    card_read(a)
    a.put(SHARED, 1)
    a.wait(SHARED + 4, 0xFFFFFFFF, 1)
    a.wait(0x040001A4, 0x80000000, 0)
    a.li(0, buf)
    a.ldr(4, 0)
    a.ldr(5, 0, 508)
    a.li(0, SHARED)
    a.ldr(6, 0, 8)
    a.finish([(4, 0xC0DE0000, "eq"), (5, 0xC0DE007F, "eq"), (6, 0xFFFFFFFF, "eq")])
    b = Prog(BASE7)
    b.wait(SHARED, 0xFFFFFFFF, 1)
    b.li(0, 0x04100010)
    b.ldr(6, 0)
    b.li(0, SHARED + 8)
    b.str_(6, 0)
    b.put(SHARED + 4, 1)
    b.label("end")
    b.b("end")
    b.pool()
    return a, b


def vcount_now(a, r):
    """r = VCOUNT << 16 (DISPSTAT's word, masked); r0-r2."""
    a.li(0, 0x04000004)
    a.ldr(r, 0)
    a.li(2, 0x01FF0000)
    a.dp("and", r, r, rm=2)


def until_moved(a, r):
    """Until VCOUNT is no longer r (as vcount_now leaves it); then r is the new one."""
    top = "m%d" % len(a.labels)
    a.dp("mov", 8, rm=r)
    a.label(top)
    vcount_now(a, r)
    a.dp("cmp", 0, r, rm=8)
    a.b(top, cond=EQ)


def vcount_write():
    """VCOUNT written at line 201 (outside 202-212): nothing, the next line is 202. At 205 with 210: still 205 when read
    back at once, 210 the next line. At 206 a byte at a time, 211 (0xD3 then 0): 211 the next line."""
    a = Prog(BASE9)
    a.wait(0x04000004, 0x01FF0000, 201 << 16)
    a.put(0x04000006, 150, half=True)
    vcount_now(a, 6)
    until_moved(a, 6)                                    # r6: 202
    a.wait(0x04000004, 0x01FF0000, 205 << 16)
    a.put(0x04000006, 210, half=True)
    vcount_now(a, 4)                                     # r4: 205 still
    a.dp("mov", 5, rm=4)
    until_moved(a, 5)                                    # r5: 210
    a.wait(0x04000004, 0x01FF0000, 206 << 16)
    a.li(0, 0x04000006)
    a.li(1, 0xD3)
    a.mem(False, 1, 0, 0, byte=True)
    a.li(1, 0)
    a.mem(False, 1, 0, 1, byte=True)
    vcount_now(a, 7)
    until_moved(a, 7)                                    # r7: 211
    a.finish([(4, 205 << 16, "eq"), (5, 210 << 16, "eq"), (6, 202 << 16, "eq"), (7, 211 << 16, "eq")])
    return a, idle7()


def vcount_irq():
    """DISPSTAT's line 100 with its interrupt on; VCOUNT written to 99 at line 205: the match (IF bit 2) comes within a
    few lines, not a frame later (timer 0 at 1/1024 counts some 2 a line: fewer than 40)."""
    a = Prog(BASE9)
    a.put(0x04000004, 100 << 8 | 0x20, half=True)        # DISPSTAT: VCOUNT setting 100, its IRQ on
    a.wait(0x04000004, 0x01FF0000, 205 << 16)
    a.put(IF, 4)
    a.put(0x04000006, 99, half=True)
    a.put(0x04000100, 0x00830000)                        # timer 0: from 0, on, 1/1024
    a.wait(IF, 4, 4)
    a.li(0, 0x04000100)
    a.word(0xE1D070B0)                                   # ldrh r7, [r0]
    a.li(2, 1000)
    a.dp("sub", 7, 2, rm=7)                              # 1000 - the count
    a.li(0, IF)
    a.ldr(4, 0)
    a.li(2, 4)
    a.dp("and", 4, 4, rm=2)
    a.finish([(4, 4, "eq"), (7, 960, "ge")])
    return a, idle7()


def ctx_save(a):
    """save(r0 = context): r0-r14 there (r0 as 1), its own resume address as the pc, the CPSR; returns 0 now and 1
    when the context is loaded (the SDK's OS_SaveContext: a function that returns twice). Context: r0-r14, pc, cpsr."""
    a.label("save")
    a.dp("add", 1, 15, imm=32)                           # r1 = here + 8 + 32: "resume", 10 instructions on
    a.str_(1, 0, 60)                                     # the pc: resume
    a.dp("mov", 1, 0, imm=1)
    a.str_(1, 0, 0)                                      # r0 = 1 when loaded
    a.dp("add", 1, 0, imm=8)
    a.word(0xE8817FFC)                                   # stmia r1, {r2-r14}
    a.str_(1, 0, 4)                                      # (r1: nothing of the caller's)
    a.mrs(1)
    a.str_(1, 0, 64)
    a.dp("mov", 0, 0, imm=0)
    a.label("resume")
    a.bx(14)


def ctx_load(a):
    """load(r0 = context): as the SDK's OS_LoadContext, by an exception return: SVC mode, SPSR = its CPSR,
    lr_svc = its pc + 4, ldm r0, {r0-r14}^, subs pc, lr, #4."""
    a.label("load")
    a.msr(1, imm=0xD3)                                   # SVC, interrupts off
    a.ldr(14, 0, 60)
    a.dp("add", 14, 14, imm=4)
    a.ldr(1, 0, 64)
    a.word(0xE16FF001)                                   # msr spsr_fsxc, r1
    a.word(0xE8D07FFF)                                   # ldmia r0, {r0-r14}^
    a.word(0xE1A00000)                                   # nop
    a.word(0xE25EF004)                                   # subs pc, lr, #4


def thread_reuse():
    """For i in 1..60: a worker thread made on the same stack (pc = worker, r0 = i, sp = STACK), switched to; it
    writes i, saves its context and goes back to main. For an even i, main takes the worker up again (by its saved
    context): it writes i a second time and ends, going back to main with nothing saved; an odd i's worker is left
    for good, and the next one saves on the same stack. Main sums what the even ones wrote the second time."""
    main_ctx, work_ctx, stack, n = SHARED + 0x100, SHARED + 0x200, 0x02340000, 60
    a = Prog(BASE9)
    a.put(SHARED, 0)
    a.put(SHARED + 4, 0)
    a.dp("mov", 4, 0, imm=1)                             # r4: i
    a.dp("mov", 6, 0, imm=0)                             # r6: the sum
    a.dp("mov", 7, 0, imm=0)                             # r7: workers that went on before they were taken up
    a.label("loop")
    a.put(SHARED + 4, 0)
    a.li(0, work_ctx)
    a.str_(4, 0, 0)                                      # its r0: i
    a.li(1, stack)
    a.str_(1, 0, 52)                                     # its sp
    a.li(1, "worker")
    a.str_(1, 0, 60)                                     # its pc
    a.mrs(1)
    a.str_(1, 0, 64)                                     # its cpsr: main's
    a.li(0, main_ctx)
    call(a, "save")
    a.dp("cmp", 0, 0, imm=0)
    a.b("back1", cond=NE)
    a.li(0, work_ctx)
    call(a, "load")
    a.label("back1")                                     # the worker saved and came back: nothing written a second time
    a.li(0, SHARED + 4)
    a.ldr(1, 0)
    a.dp("cmp", 0, 1, imm=0)
    a.dp("add", 7, 7, imm=1, cond=NE)
    a.dp("tst", 0, 4, imm=1)
    a.b("next", cond=NE)                                 # odd: it is left
    a.li(0, main_ctx)
    call(a, "save")
    a.dp("cmp", 0, 0, imm=0)
    a.b("back2", cond=NE)
    a.li(0, work_ctx)
    call(a, "load")                                      # the worker again, where it saved
    a.label("back2")
    a.li(0, SHARED + 4)
    a.ldr(1, 0)
    a.dp("add", 6, 6, rm=1)
    a.label("next")
    a.dp("add", 4, 4, imm=1)
    a.dp("cmp", 0, 4, imm=n + 1)
    a.b("loop", cond=NE)
    a.li(0, SHARED)
    a.ldr(5, 0)                                          # r5: the last worker's i
    a.finish([(4, n + 1, "eq"), (5, n, "eq"), (6, sum(range(2, n + 1, 2)), "eq"), (7, 0, "eq")])
    a.label("worker")                                    # r0 = i, on STACK
    a.li(1, SHARED)
    a.str_(0, 1)
    a.dp("mov", 5, 0, rm=0)
    a.li(0, work_ctx)
    call(a, "save")
    a.dp("cmp", 0, 0, imm=0)
    a.b("again", cond=NE)
    a.li(0, main_ctx)
    call(a, "load")                                      # back to main; its context saved here
    a.label("again")                                     # taken up again: write i, end with nothing saved
    a.li(1, SHARED + 4)
    a.str_(5, 1)
    a.li(0, main_ctx)
    call(a, "load")
    ctx_save(a)
    ctx_load(a)
    a.pool()
    return a, idle7(), {"log_not": r"thread \d+ starts at .* MiB of stacks"}


def timer_dma_fifo():
    """Timer 0 (1/64, no interrupt of its own) overflowing into timer 1, which counts them with its interrupt: the
    handler counts 3 at least. Timer 2 runs for nobody: two reads apart differ. DMA 0, at each VBlank, repeating, 2
    words to buf with its destination reloaded: buf[1] filled in two frames, not between them, buf[2] never.
    GXSTAT's interrupt on an empty FIFO, a level: IF bit 21 set, acknowledged and set again at once; 8 commands behind
    SWAP_BUFFERS wait (some in the FIFO, past the 4-command pipe), acknowledged it stays gone; the VBlank runs them
    and the bit is back."""
    buf, word, fifo = 0x02200000, 0x5A5A1234, 1 << 21
    a = Prog(BASE9)
    a.put(SHARED, 0)
    for k in range(3):
        a.put(buf + 4 * k, 0)
    a.put(0x03003FFC, "irq")
    a.put(0x04000100, 0xFF00, half=True)                 # timer 0: from 0xFF00
    a.put(0x04000104, 0xFFFC, half=True)                 # timer 1: from 0xFFFC, so every 4 of timer 0's
    a.put(0x04000106, 0xC4, half=True)                   # on, counting timer 0's overflows, its interrupt
    a.put(0x04000102, 0x81, half=True)                   # timer 0 on, 1/64
    a.put(0x0400010A, 0x80, half=True)                   # timer 2 on, 1/1, nobody waits on it
    a.put(IE, 0x10)
    a.put(IME, 1)
    a.mrs(0)
    a.dp("bic", 0, 0, imm=0x80)
    a.msr(1, rm=0)
    a.put(0x040000B0, "word")
    a.put(0x040000B4, buf)
    a.put(0x040000B8, 0x8F600002)                        # on, VBlank, 32-bit, repeat, source fixed, dest reloaded, 2
    a.wait(0x04000004, 0x01FF0000, 100 << 16)
    a.wait(0x04000004, 0x01FF0000, 193 << 16)
    a.li(0, buf)
    a.ldr(4, 0, 4)                                       # r4: buf[1] after the first VBlank
    a.put(buf, 0)
    a.put(buf + 4, 0)
    a.wait(0x04000004, 0x01FF0000, 100 << 16)
    a.li(0, buf)
    a.ldr(3, 0, 4)                                       # r3: buf[1] before the second VBlank (no DMA since)
    a.put(0x04000600, 0x80000000)                        # GXSTAT: the interrupt on an empty FIFO
    a.put(IF, fifo)                                      # acknowledged: a level, so back at once (the FIFO empty)
    a.li(0, IF)
    a.ldr(6, 0)                                          # r6: IF, the FIFO empty
    a.put(0x04000540, 0)                                 # SWAP_BUFFERS
    for _ in range(8):                                   # MTX_IDENTITY, 8 times: they wait for the VBlank (past
        a.put(0x04000454, 0)                             # the DS's 4-command pipe, some in the FIFO itself)
    a.put(IF, fifo)                                      # acknowledged: not back (commands in the FIFO)
    a.li(0, IF)
    a.ldr(7, 0)                                          # r7: IF, commands waiting
    a.li(0, 0x04000600)
    a.ldr(8, 0)
    a.dp("mov", 8, 0, rm=8, shift="lsr", amount=16)         # r8: the FIFO's count (lsr 16, then 9 bits)
    a.li(2, 0x1FF)
    a.dp("and", 8, 8, rm=2)
    a.li(0, 0x04000108)
    a.word(0xE1D050B0)                                   # ldrh r5, [r0]: timer 2
    a.li(1, 200)
    a.label("spin")
    a.dp("sub", 1, 1, imm=1, s=True)
    a.b("spin", cond=NE)
    a.word(0xE1D010B0)                                   # ldrh r1, [r0]
    a.dp("sub", 5, 1, rm=5)
    a.word(0xE1A05805)                                   # lsl r5, r5, #16
    a.word(0xE1A05825)                                   # lsr r5, r5, #16: r5, how far timer 2 went
    a.wait(0x04000004, 0x01FF0000, 193 << 16)
    a.li(0, IF)
    a.ldr(9, 0)                                          # r9: IF after the VBlank ran the command
    a.li(0, buf)
    a.ldr(10, 0, 4)                                      # r10: buf[1] after the second VBlank
    a.ldr(1, 0, 8)
    a.dp("orr", 3, 3, rm=1)                              # r3: that, and buf[2], never written: 0
    a.wait(SHARED, 0xFFFFFFFF, 3, cond=GE)               # timer 1's interrupts (a hang if they never come)
    a.put(IME, 0)
    a.li(2, fifo)
    for r in (6, 7, 9):
        a.dp("and", r, r, rm=2)
    a.finish([(4, word, "eq"), (10, word, "eq"), (3, 0, "eq"), (6, fifo, "eq"), (7, 0, "eq"), (8, 1, "ge"),
              (9, fifo, "eq"), (5, 1, "ge")])
    a.label("word")
    a.word(word)
    a.label("irq")                                       # count timer 1's; acknowledge
    a.li(0, SHARED)
    a.ldr(1, 0)
    a.dp("add", 1, 1, imm=1)
    a.str_(1, 0)
    a.put(IF, 0x10)
    a.bx(14)
    a.pool()
    return a, idle7()


def long_branch():
    a = Prog(BASE9)
    for k, r in ((0, 4), (2, 5)):                        # G(0): F by its own end; G(2): F by its tail
        a.dp("mov", 0, 0, imm=k)
        call(a, "H")
        a.dp("mov", r, 0, rm=0)
    a.finish([(4, 38, "eq"), (5, 60, "eq")])
    a.label("H")
    a.push([4, 14])
    a.blx_imm("G")
    a.pop([4, 15])
    a.label("G")                                        # (F's callers return too: a return of F's lost is seen)
    a.t_push([4], lr=True)
    a.t_bl("F")
    a.t_addi(0, 1)
    a.t_pop([4], pc=True)
    a.label("F")
    a.t_push([4, 5, 6, 7], lr=True)
    a.half(0xB084)                                      # sub sp, #16
    a.t_mov_hi(4, 0)
    a.t_cmpi(4, 2)
    a.t_b("near", NE)
    a.t_bl("tail")
    a.label("near")
    a.t_mov_hi(0, 4)
    a.t_bl("leaf")
    a.t_addi(0, 10)
    a.half(0xB004)                                      # add sp, #16
    a.t_pop([4, 5, 6, 7], pc=True)
    a.label("leaf")                                     # r0 + 27
    a.t_cmpi(0, 200)
    a.t_b("big", EQ)
    for _ in range(27):
        a.t_addi(0, 1)
    a.label("big")
    a.t_bx(14)
    a.label("tail")
    a.t_mov_hi(0, 4)
    a.t_bl("leaf")
    a.t_cmpi(0, 0)
    a.t_b("done", EQ)
    for _ in range(30):
        a.t_addi(0, 1)
    a.label("done")
    a.half(0xB004)
    a.t_pop([4, 5, 6, 7], pc=True)
    return a, idle7()


def known_jumps():
    a = Prog(BASE9)

    def adr(rd, to):                                    # adr rd, to
        a.half(lambda L, pc: 0xA000 | rd << 8 | L[to] - (pc + 4 & ~3) >> 2)
    for reg, f, thumb in ((4, "F", True), (5, "T", False)):
        a.dp("mov", reg, 0, imm=0)
        for k in range(3):
            a.dp("mov", 0, 0, imm=k)
            a.blx_imm(f) if thumb else call(a, f)
            a.dp("add", reg, 0, rm=reg, shift="lsl", amount=8)   # reg = reg << 8 | r0
    a.finish([(4, 0x0B152B, "eq"), (5, 0x010203, "eq")])
    a.label("F")
    a.t_push([4], lr=True)
    for name, k in (("one", 0), ("two", 1)):
        adr(3, name)
        a.t_cmpi(0, k)
        a.t_b("go", EQ)
    adr(3, "three")
    a.label("go")
    a.t_addi(3, 1)
    a.t_bx(3)
    for name, v in (("one", 10), ("two", 20), ("three", 42)):
        a.align(4)
        a.label(name)
        a.t_movi(0, v)
        a.t_bl("leaf")
        a.t_pop([4], pc=True)
    a.label("leaf")                                     # r0 + 1, a path each for odd and even
    a.t_shift("lsl", 1, 0, 31)
    a.t_b("odd", NE)
    a.t_addi(0, 1)
    a.half(0x46F7)                                      # mov pc, lr
    a.label("odd")
    a.t_addi(0, 2)
    a.half(0x46F7)
    a.align(4)
    a.label("T")
    a.push([14])
    a.word(0xE28FE000)                                  # add lr, pc, #0: the table, no return address
    a.word(0xE79EF100)                                  # ldr pc, [lr, r0, lsl #2]
    for k in range(3):
        a.word(lambda L, pc, k=k: L["case%d" % k])
    for k in range(3):
        a.label("case%d" % k)
        a.dp("mov", 0, 0, imm=k + 1)
        a.pop([15])
    return a, idle7(), {"log_not": r"interpreted \(lr|not known beforehand"}


TESTS = {f.__name__: f for f in (literal_write, unaligned, code_copy, dma_code, code_moved, moved_changed, moved_within, cache_flush, timer_irq, intr_wait,
                                 ipc_sync, ipc_fifo, shared_ram, dma_vblank, timer_cascade, gx_matrix, dma_display,
                                 mmem_capture, card_dma, card_dma_other, card_owner, vcount_write, vcount_irq,
                                 timer_dma_fifo, thread_reuse, long_branch, known_jumps, roms_threads.own_switch, roms_threads.own_context,
                                 roms_threads.own_mode, roms_threads.own_escape, roms_threads.near_save,
                                 roms_threads.own_itcm, roms_threads.own_nowhere, roms_threads.own_many, roms_threads.far_jump, roms_threads.own_tasks, roms_threads.own_ring, roms_threads.own_blocks,
                                 roms_memory.memory_map, roms_memory.mmio_width, roms_memory.vram_banks, roms_memory.maths,
                                 roms_memory.nothing_there, roms_memory.wramcnt_refused, roms_events.timer_rules,
                                 roms_events.dma_units, roms_events.dma_tcm, roms_events.dma_blocks, roms_events.dma_modes, roms_events.irq_masks, roms_events.ipc_sync_irq,
                                 roms_events.ipc_queue_9to7, roms_events.ipc_queue_7to9, roms_events.gx_fifo_level,
                                 roms_events.gx_fifo_full, roms_events.irq_own_way)}
# the negative controls: a cartridge with a fault put in, which must be seen (its option "fails" says at which case)
TESTS.update({name: functools.partial(f, *(how or [True])) for name, f, *how in (
    ("memory_map: the ARM9's ldrh on the ARM7", roms_memory.memory_map),
    ("mmio_width: a byte into the other half", roms_memory.mmio_width),
    ("vram_banks: a bank that is off read still", roms_memory.vram_banks),
    ("maths: a quotient one off", roms_memory.maths),
    ("timer_rules: timer 1 not counting timer 0's overflows", roms_events.timer_rules, "cascade"),
    ("timer_rules: 1 to 256 for 1 to 64", roms_events.timer_rules, "prescaler"),
    ("dma_units: one unit more", roms_events.dma_units),
    ("dma_tcm: the ITCM written by it", roms_events.dma_tcm),
    ("dma_blocks: a word more", roms_events.dma_blocks),
    ("dma_modes: one line more", roms_events.dma_modes),
    ("irq_masks: IE left on", roms_events.irq_masks),
    ("ipc_sync_irq: no request sent", roms_events.ipc_sync_irq),
    ("ipc_queue_9to7: a word left out", roms_events.ipc_queue_9to7),
    ("gx_fifo_level: 100 commands for 200", roms_events.gx_fifo_level),
    ("gx_fifo_full: a command more than were given", roms_events.gx_fifo_full),
    ("irq_own_way: a return more", roms_events.irq_own_way))})


def cartridge(name, arm9, arm7):
    """A cartridge of the two programs: the header, then each at a 0x200 boundary."""
    c9, c7 = arm9.assemble(), arm7.assemble()
    o9 = 0x200
    o7 = o9 + (len(c9) + 0x1FF & ~0x1FF)
    end = max(o7 + (len(c7) + 0x1FF & ~0x1FF), CARD_WORDS + 0x200)   # (the card's words for the card tests at 0x8000)
    h = bytearray(0x200)
    h[:12] = name.upper().encode()[:12].ljust(12, b"\0")
    n = list(TESTS).index(name)
    h[12:16] = b"NX" + bytes([0x54 + n // 26, 0x41 + n % 26])            # (NXTA-NXTZ, then NXUA...: letters only)
    h[0x20:0x40] = struct.pack("<8I", o9, BASE9, BASE9, len(c9), o7, BASE7, BASE7, len(c7))
    h[0x80:0x84] = struct.pack("<I", end)
    out = bytearray(h) + bytes(end - 0x200)
    out[o9:o9 + len(c9)] = c9
    out[o7:o7 + len(c7)] = c7
    if o7 + len(c7) <= CARD_WORDS:                       # (a larger program is no card test)
        out[CARD_WORDS:CARD_WORDS + 0x200] = b"".join(struct.pack("<I", 0xC0DE0000 | k) for k in range(128))
    return bytes(out)


def run_cases(progs, words, code, said):
    """What is wrong with a run of a Cases cartridge (nothing: ""), and [(CPU, its number, the case, what was seen)]."""
    opts = progs[2]
    lines = [x for p in opts.get("log", []) for x in ([y for y in said if re.search(p, y)] or [None])]
    if lines.count(None) or len(lines) != len(opts.get("log", [])):
        return "log: not once each: %s" % ", ".join(opts["log"]), []
    if opts.get("exit"):                                # it must stop, before any verdict
        return "" if code == opts["exit"] and not words else "exit code %d, not %d" % (code, opts["exit"]), []
    if not words or code:
        return "exit code %d: %s" % (code, said[-1] if said else ""), []
    seen, at = [], 5
    first = None
    for cpu, prog in zip((9, 7), progs):
        if not isinstance(prog, Cases):
            continue
        ran, bad, done = words[at:at + 3]
        got = words[at + 4:at + 4 + len(prog.cases)]
        at += 4 + len(prog.cases)
        seen += [(cpu, k + 1, c, v) for k, (c, v) in enumerate(zip(prog.cases, got))]
        if bad and first is None:
            c = prog.cases[bad - 1]
            first = (cpu, c.what)
            why = "ARM%d case %d of %d, %s: %08X, not %08X" % (cpu, bad, len(prog.cases), c.what, got[bad - 1], c.known.now if c.known else c.want)
            if c.known:
                why += " (a known difference that is no longer so: %s)" % c.known.why
    if opts.get("fails"):
        ok = words[0] == FAIL and first == opts["fails"]
        return "" if ok else "it must fail at ARM%d %s; %s" % (*opts["fails"], why if first else "it did not"), seen
    if first:
        return why, seen
    return "" if words[0] == PASS else "%s: counts %s" % ("FAIL" if words[0] == FAIL else "not finished", " ".join("%X" % w for w in words[1:5])), seen


def in_melon(mdsrun, rom, progs, out, frames):
    """The cases where melonDS gives something else than what is expected."""
    os.makedirs(out, exist_ok=True)
    subprocess.run([mdsrun, rom, str(frames)], env=runenv.clean(NDS_OUT=out), check=True, capture_output=True, timeout=300)
    with open(os.path.join(out, "main.bin"), "rb") as f:
        ram = f.read()
    diff = []
    for cpu, prog in zip((9, 7), progs):
        if isinstance(prog, Cases):
            at = TAB[cpu] - BASE9
            ran, bad, done = struct.unpack_from("<3I", ram, at)
            if ran != len(prog.cases):
                diff.append("ARM%d ran %d of %d cases" % (cpu, ran, len(prog.cases)))
            got = struct.unpack_from("<%dI" % len(prog.cases), ram, at + 16)
            diff += ["ARM%d case %d, %s: %08X, not %08X%s" % (cpu, k + 1, c.what, v, c.want, " (as the runtime)" if c.known and c.known.now == v else "")
                     for k, (c, v) in enumerate(zip(prog.cases, got)) if v != c.want]
    return diff


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", default=list(TESTS))
    ap.add_argument("--out")
    ap.add_argument("--frames", type=int, default=120)
    ap.add_argument("--cases", action="store_true")
    ap.add_argument("--blocks", action="store_true", help="the checked run compares basic block by basic block too")
    ap.add_argument("--melon", metavar="MDSRUN")
    a = ap.parse_args()
    unknown = [n for n in a.names if n not in TESTS]
    if unknown:
        ap.error("no such cartridge: %s" % ", ".join(unknown))
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-roms-"))
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    objs = os.path.join(out, "obj")
    os.makedirs(objs, exist_ok=True)
    flags = ["-std=c++20", "-w", "-DNDS_CHECKED", "-DNDS_NO_DEBUG", "-I" + RT]

    def obj(src, folder, opt="-O2"):
        o = os.path.join(folder, os.path.basename(src)[:-4] + ".o")
        if not os.path.exists(o) or os.path.getmtime(o) < max(os.path.getmtime(src), os.path.getmtime(os.path.join(RT, "arm.h"))):
            subprocess.run(["g++", opt, *flags, "-c", src, "-o", o], check=True)
        return o
    srcs = [os.path.join(RT, s + ".cpp") for s in RUNTIME] + [os.path.join(HOST, "host.cpp"), os.path.join(HOST, "coro_x64.cpp")]
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        runtime = list(ex.map(lambda s: obj(s, objs), srcs))

        def one(name):
            d = os.path.join(out, re.sub(r"\W+", "-", name))
            os.makedirs(d, exist_ok=True)
            rom = os.path.join(d, "game.nds" if ":" in name else name + ".nds")
            with open(rom, "wb") as f:
                progs = TESTS[name]()
                f.write(cartridge(name, *progs[:2]))
            log_not = progs[2].get("log_not") if len(progs) > 2 else None   # (a line the run must not write)
            code = os.path.join(d, "code")
            subprocess.run([core, "recompile", rom, "--out", code, "--jobs", "1", "--coverage", os.path.join(d, "coverage.txt")] + ["--blocks"] * a.blocks, check=True, stdout=subprocess.DEVNULL)
            mine = [obj(os.path.join(code, f), d, "-O1") for f in sorted(os.listdir(code)) if f.endswith(".cpp")]
            exe = os.path.join(d, "headless")
            subprocess.run(["g++", *mine, *runtime, "-lpthread", "-o", exe], check=True)
            got, tables = {}, {}
            of_cases = isinstance(progs[0], Cases)
            peek = [RES + 4 * k for k in range(5)]
            if of_cases:
                peek += [TAB[c] + 4 * k for c, p in zip((9, 7), progs) if isinstance(p, Cases) for k in range(4 + len(p.cases))]
            for way, env in (("recompiled", {}), ("interpreted", {"NDS_INTERP": "1"}), ("checked", {"NDS_CHECK": "1"})):
                run = os.path.join(d, way)
                os.makedirs(run, exist_ok=True)
                try:
                    p = subprocess.run([exe, rom, str(a.frames)], capture_output=True, text=True, timeout=60,
                                       env=runenv.clean(NDS_OUT=run, NDS_COVERAGE=os.path.join(run, "coverage.txt"), NDS_PEEK=",".join("%X" % x for x in peek), **env))
                    words = [int(x.split()[2], 16) for x in p.stdout.splitlines() if x.startswith("peek ")]
                    if a.blocks and way == "checked":
                        # (one that is to end early writes no report)
                        blocks[name] = ["(it ends on purpose)"] * bool(len(progs) > 2 and progs[2].get("exit")) + [x for x in p.stdout.splitlines() + p.stderr.splitlines() if x.startswith(("blocks: ", "[blocks]"))]
                    said = (p.stdout + p.stderr).strip().splitlines()
                    if of_cases:
                        bad, tables[way] = run_cases(progs, words, p.returncode, said)
                    if of_cases and (bad or progs[2].get("exit")):
                        got[way] = bad or "PASS"
                    elif not words:
                        got[way] = "exit code %d: %s" % (p.returncode, said[-1] if said else "")
                    elif (words[0] == PASS or of_cases) and p.returncode == 0:
                        # and it ran the way it was meant to: recompiled code in the recompiled and checked runs,
                        # none in the interpreted one, calls compared in the checked one
                        f = runenv.facts(p.stdout)
                        if f["mode"] != way:
                            got[way] = "ran %s, not %s" % (f["mode"], way)
                        elif way != "interpreted" and not f["native"]:
                            got[way] = "no recompiled code ran"
                        elif way == "interpreted" and f["native"]:
                            got[way] = "%d entries into recompiled code" % f["native"]
                        elif way == "checked" and not f["checked"]:
                            got[way] = "PASS, check incomplete"   # (no call could be compared: all touch hardware)
                        else:
                            got[way] = "PASS"
                        bad = [x for x in said if log_not and re.search(log_not, x)]
                        if bad:
                            got[way] = "log: " + bad[0]
                    else:
                        state = {PASS: "PASS", FAIL: "FAIL", 0: "not finished"}.get(words[0], "%08X" % words[0])
                        got[way] = "%s (exit code %d), saw %s" % (state, p.returncode, " ".join("%X" % w for w in words[1:]))
                except subprocess.TimeoutExpired:
                    got[way] = "hangs"
            differ = in_melon(a.melon, rom, progs, os.path.join(d, "melonDS"), a.frames) if a.melon and of_cases and not progs[2].get("exit") and ":" not in name else []
            return name, got, tables, differ
        bad = partial = ran = known = failed = 0
        blocks = {}
        places = collections.Counter()
        for name, got, tables, differ in ex.map(one, a.names):
            ok = all(v in ("PASS", "PASS, check incomplete") for v in got.values())
            half = ok and any(v != "PASS" for v in got.values())
            bad += not ok
            partial += half
            print("%-14s %s" % (name, ("PASS, check incomplete (no call compared)" if half else "PASS") if ok
                                  else "; ".join("%s: %s" % kv for kv in got.items())), flush=True)
            failed += not ok
            for x in blocks.get(name, []):
                print("    " + x)
            seen = next(iter(tables.values()), []) if ":" not in name else []
            ran += max(1, len([c for _, _, c, _ in seen if not c.known]))
            for cpu, n, c, _ in seen:
                known += c.known is not None
                places["ARM%d %s, %s" % (cpu, c.where or "-", "%d bits" % c.width if c.width else "no width")] += 1
                values = [t[k][3] for t in tables.values() for k in [seen.index((cpu, n, c, _))] if len(t) == len(seen)]
                if a.cases:
                    print("    ARM%d %3d %-60s want %08X, saw %s" % (cpu, n, c.what, c.want, " ".join("%08X" % v for v in values)))
                if c.known:
                    print("    known: ARM%d, %s: %08X, and on the DS %08X: %s" % (cpu, c.what, c.known.now, c.want, c.known.why))
            for x in differ:
                print("    melonDS: " + x)
    if a.blocks:
        none = [n for n in a.names if not any(x.startswith(("blocks: ", "(")) for x in blocks.get(n, []))]
        whole = sum(int(x.split()[1]) for v in blocks.values() for x in v if x.startswith("blocks: "))
        print("%d basic blocks compared; no report of %s" % (whole, ", ".join(none) or "none"))
        bad += len(none) + (not whole)
    if a.cases:
        print("\n".join("  %4d  %s" % (n, k) for k, n in sorted(places.items())))
    print("cases: %d run, %d failed, %d skipped, %d incomplete (cartridges of one case and the cases of the others, each run "
          "three ways; skipped: the known differences; incomplete: cartridges)" % (ran, failed, known, partial))
    print("%d of %d pass, %d of them with no call compared by the checked run (%s)" % (len(a.names) - bad, len(a.names), partial, out))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
