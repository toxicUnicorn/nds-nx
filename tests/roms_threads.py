"""tests/roms.py's cartridges about threads that are not the SDK's: the runtime knows the SDK's context save and load by
their shape (machine.cpp, discover.rs: saves_itself), and a program may have its own.

  own_switch      two threads that hand over to each other by a switch of the program's own (push r4-r11 and lr, change
                  sp, pop them into pc), %d times: no exception return, no address stored
  own_context     the same by contexts and an exception return, with a save that is nearly the SDK's: the address kept is
                  the caller's (lr), not one of its own
  own_mode        exception returns that switch no thread: from SVC mode to a label, to a function, and an SDK's context
                  loaded in the thread that saved it
  own_escape      an interrupt's handler that writes another place into the frame it returns by, in the middle of a
                  function, and one that is a function's entry, 1000 times: the runtime's threads do not grow with them
  near_save       a function that stores an address of its own code as the SDK's save does, and saves nothing: the
                  address is called later, in its middle
  own_itcm        code the program wrote into the ITCM below 0x01000000, gone to by an exception return, by the frame an
                  interrupt returns by, and by the return of a thread's own function, in ARM and in Thumb each
  own_nowhere     the ARM7 to the same address, where it has no memory: it stops at once and says where
  own_many        20 threads that a handler interrupts and takes up again, their contexts in no form the runtime knows,
                  while it leaves another 600 for good: none of the 20 is taken for a new one, and the 600 go
  far_jump        the C library's setjmp and longjmp, as a game's own scheduler has them: %d tasks, each on a stack of its
                  own and two calls deep, end by a longjmp to the loop that called them: the host's stack does not grow
  own_tasks       three tasks with a stack each, which a loop goes to in turn by a change of stacks of the game's own, and
                  which come back to it from two calls deep, %d times in all: nor does it here
  own_ring        three such tasks that go to one another in a ring, by one function for all and from one place, so that
                  each comes back to the address the others wait at, with another sp
  own_blocks      three that keep their registers, sp and lr in a block each, %d times round: two begin, give way and end, and
                  are made again, one keeps its pc too: a host stack each, and no more of them, nothing interpreted"""
from roms_memory import cartridge_of
from romkit import BASE7, BASE9, EQ, GE, IE, IF, IME, LT, NE, SHARED, Cases, Prog, call, idle7

TURNS, JUMPS = 3000, 60000
__doc__ %= (TURNS, JUMPS, JUMPS, JUMPS // 3)
STACK = 0x02340000
SVC, SYS = 0xD3, 0xDF                                   # interrupts off


def handing_over(a, start, over):
    """main (r4: turns, r5: a sum) and a second thread (r4 its own turns, r6 its step): each adds to SHARED in turn and
    hands over; every register a switch must keep is held to what it was. start() makes the thread, over(me, other)
    hands over."""
    a.put(SHARED, 0)
    a.put(SHARED + 4, 0)
    a.dp("mov", 4, 0, imm=0)
    for r in range(5, 12):
        a.dp("mov", r, 0, imm=r)
    start()
    a.label("main_loop")
    a.li(0, SHARED)
    a.ldr(1, 0)
    a.dp("add", 1, 1, imm=1)
    a.str_(1, 0)
    over(0, 1)
    a.dp("add", 4, 4, imm=1)
    a.li(1, TURNS)
    a.dp("cmp", 0, 4, rm=1)
    a.b("main_loop", cond=NE)
    a.dp("mov", 0, 0, imm=0)
    for r in range(5, 12):                              # what main had, summed: 5 + ... + 11
        a.dp("add", 0, 0, rm=r)
    a.dp("mov", 5, 0, rm=0)
    a.li(0, SHARED)
    a.ldr(6, 0)
    a.ldr(7, 0, 4)
    a.finish([(4, TURNS, "eq"), (5, sum(range(5, 12)), "eq"), (6, TURNS, "eq"), (7, TURNS * 0x21, "eq")])
    a.label("second")                                   # never returns
    a.dp("mov", 4, 0, imm=0x20)
    a.dp("mov", 11, 0, imm=1)
    a.label("second_loop")
    a.li(0, SHARED)
    a.ldr(1, 0, 4)
    a.dp("add", 1, 1, rm=4)
    a.dp("add", 1, 1, rm=11)
    a.str_(1, 0, 4)
    over(1, 0)
    a.b("second_loop")


def own_switch():
    a = Prog(BASE9)
    sps = SHARED + 0x100                                # each thread's sp while it does not run

    def start():
        a.li(1, STACK - 36)
        a.li(0, "second")
        a.str_(0, 1, 32)                                # its frame: r4-r11, then where it goes
        a.li(0, sps)
        a.str_(1, 0, 4)

    def over(me, other):
        a.li(0, sps + 4 * me)
        a.li(1, sps + 4 * other)
        call(a, "switch")
    handing_over(a, start, over)
    a.label("switch")                                   # switch(r0: where to keep sp, r1: where the other's is)
    a.word(0xE92D4FF0)                                  # push {r4-r11, lr}
    a.str_(13, 0)
    a.ldr(13, 1)
    a.word(0xE8BD8FF0)                                  # pop {r4-r11, pc}
    a.pool()
    return a, idle7()


def far_jump():
    a = Prog(BASE9)
    buf = SHARED + 0x100
    a.li(4, JUMPS)
    a.dp("mov", 5, 0, imm=0)                            # r5: a sum of what longjmp gave
    a.dp("mov", 6, 0, rm=13)
    a.label("loop")
    a.li(0, buf)
    call(a, "setjmp")
    a.dp("cmp", 0, 0, imm=0)
    a.dp("add", 5, 5, rm=0)
    a.b("ended", cond=NE)
    call(a, "task")
    a.li(5, 0)                                          # (a task never returns)
    a.label("ended")
    a.dp("sub", 4, 4, imm=1, s=True)
    a.b("loop", cond=NE)
    a.dp("sub", 6, 6, rm=13)                            # sp as it was
    a.finish([(4, 0, "eq"), (5, JUMPS, "eq"), (6, 0, "eq")])
    a.label("task")
    a.li(1, STACK)
    a.dp("mov", 13, 0, rm=1)
    a.dp("mov", 4, 0, imm=0)                            # (longjmp gives the loop's back)
    a.dp("mov", 5, 0, imm=0)
    a.word(0xE92D4008)                                  # push {r3, lr}
    call(a, "deeper")
    a.word(0xE8BD8008)                                  # pop {r3, pc}
    a.label("deeper")
    a.word(0xE92D4008)
    a.li(0, buf)
    a.dp("mov", 1, 0, imm=0)                            # (0 comes back as 1)
    call(a, "longjmp")
    a.word(0xE8BD8008)
    a.label("setjmp")
    a.word(0xE8A06FF0)                                  # stmia r0!, {r4-r11, sp, lr}
    a.dp("mov", 0, 0, imm=0)
    a.bx(14)
    a.label("longjmp")
    a.word(0xE8B06FF0)                                  # ldmia r0!, {r4-r11, sp, lr}
    a.dp("mov", 0, 0, rm=1, s=True)
    a.dp("mov", 0, 0, imm=1, cond=EQ)
    a.bx(14)
    a.pool()
    return a, idle7()


def own_tasks():
    a = Prog(BASE9)
    slots, now = [SHARED + 0x100 + 16 * k for k in range(3)], SHARED + 0x140       # (sp, pc of each; the loop's sp, the one gone to)
    for k, at in enumerate(slots):
        a.put(at, STACK + 0x1000 * k)
        a.li(1, "task%d" % k)
        a.li(0, at)
        a.str_(1, 0, 4)
        a.put(SHARED + 4 * k, 0)
    a.li(4, JUMPS // 3)
    a.dp("mov", 5, 0, imm=5)
    a.dp("mov", 6, 0, rm=13)
    a.label("loop")
    for at in slots:
        a.li(0, at)
        call(a, "go")
    a.dp("sub", 4, 4, imm=1, s=True)
    a.b("loop", cond=NE)
    a.dp("sub", 6, 6, rm=13)                            # sp as it was
    for k in range(3):
        a.li(0, SHARED + 4 * k)
        a.ldr(7 + k, 0)
    a.finish([(4, 0, "eq"), (5, 5, "eq"), (6, 0, "eq")] + [(7 + k, JUMPS // 3 * (k + 1), "eq") for k in range(3)])
    for k in range(3):
        a.label("task%d" % k)                           # never returns
        a.dp("mov", 4, 0, imm=k + 1)
        a.li(5, SHARED + 4 * k)
        a.label("more%d" % k)
        a.ldr(0, 5)
        a.dp("add", 0, 0, rm=4)
        a.str_(0, 5)
        call(a, "deep%d" % k)
        a.b("more%d" % k)
        a.label("deep%d" % k)
        a.word(0xE92D4008)                              # push {r3, lr}
        call(a, "back")
        a.word(0xE8BD8008)                              # pop {r3, pc}
    a.label("go")                                       # go(r0: a slot), back when that one is
    a.word(0xE52DE004)                                  # push {lr}
    a.word(0xE92D0FF0)                                  # push {r4-r11}
    a.li(3, now)
    a.word(0xE583D000)                                  # str sp, [r3]
    a.str_(0, 3, 4)
    a.ldr(1, 0, 4)
    a.ldr(2, 0)
    a.word(0xE1A0D002)                                  # mov sp, r2
    a.word(0xE8BD0FF0)                                  # pop {r4-r11}
    a.bx(1)
    a.label("back")
    a.word(0xE92D0FF0)
    a.li(3, now)
    a.ldr(0, 3, 4)
    a.word(0xE580D000)                                  # str sp, [r0]
    a.str_(14, 0, 4)
    a.word(0xE593D000)                                  # ldr sp, [r3]
    a.word(0xE8BD0FF0)
    a.word(0xE49D1004)                                  # pop {r1}
    a.bx(1)
    a.pool()
    return a, idle7()


def own_ring():
    a = Prog(BASE9)
    slots = [SHARED + 0x100 + 4 * k for k in range(3)]  # (the sp of each)
    for k in range(3):
        a.put(SHARED + 4 * k, 0)
    for k in (1, 2):                                    # as "swap" leaves one: r4-r11, then where it goes on
        at = STACK + 0x1000 * k
        a.li(0, at)
        a.li(1, "task%d" % k)
        a.str_(1, 0, 32)
        a.put(slots[k], at)
    a.li(4, JUMPS // 3)
    a.dp("mov", 5, 0, imm=5)
    a.dp("mov", 6, 0, rm=13)
    a.label("loop")
    a.li(0, slots[0])
    a.li(1, slots[1])
    call(a, "hop")
    a.dp("sub", 4, 4, imm=1, s=True)
    a.b("loop", cond=NE)
    a.dp("sub", 6, 6, rm=13)
    for k in (1, 2):
        a.li(0, SHARED + 4 * k)
        a.ldr(6 + k, 0)
    a.finish([(4, 0, "eq"), (5, 5, "eq"), (6, 0, "eq")] + [(6 + k, JUMPS // 3 * (k + 1), "eq") for k in (1, 2)])
    for k in (1, 2):
        a.label("task%d" % k)
        a.dp("mov", 4, 0, imm=k + 1)
        a.li(5, SHARED + 4 * k)
        a.label("more%d" % k)
        a.ldr(0, 5)
        a.dp("add", 0, 0, rm=4)
        a.str_(0, 5)
        a.li(0, slots[k])
        a.li(1, slots[(k + 1) % 3])
        call(a, "hop")
        a.b("more%d" % k)
    a.label("hop")                                      # hop(r0: whose sp to keep, r1: whose to take)
    a.word(0xE92D4008)                                  # push {r3, lr}
    call(a, "swap")
    a.word(0xE8BD8008)                                  # pop {r3, pc}
    a.label("swap")
    a.word(0xE92D4FF0)                                  # push {r4-r11, lr}
    a.word(0xE580D000)                                  # str sp, [r0]
    a.word(0xE591D000)                                  # ldr sp, [r1]
    a.word(0xE8BD8FF0)                                  # pop {r4-r11, pc}
    a.pool()
    return a, idle7()


def load(a):
    """load(r0): r0-r14, pc, cpsr, by an exception return (roms.ctx_load, the SDK's)."""
    a.label("load")
    a.msr(1, imm=SVC)
    a.ldr(14, 0, 60)
    a.dp("add", 14, 14, imm=4)
    a.ldr(1, 0, 64)
    a.word(0xE16FF001)                                  # msr spsr_fsxc, r1
    a.word(0xE8D07FFF)                                  # ldmia r0, {r0-r14}^
    a.word(0xE1A00000)
    a.word(0xE25EF004)                                  # subs pc, lr, #4


def own_context():
    a = Prog(BASE9)
    ctx = [SHARED + 0x100, SHARED + 0x200]

    def start():
        a.li(0, ctx[1])
        a.li(1, STACK)
        a.str_(1, 0, 52)
        a.li(1, "second")
        a.str_(1, 0, 60)
        a.mrs(1)
        a.str_(1, 0, 64)

    def over(me, other):
        n = a.n
        a.li(0, ctx[me])
        call(a, "save")
        a.dp("cmp", 0, 0, imm=0)
        a.b("on%d" % n, cond=NE)
        a.li(0, ctx[other])
        call(a, "load")
        a.label("on%d" % n)
    handing_over(a, start, over)
    a.label("save")                                     # save(r0): 0 now, 1 when it is loaded
    a.str_(14, 0, 60)                                   # (the SDK's keeps an address of its own code here)
    a.dp("mov", 1, 0, imm=1)
    a.str_(1, 0, 0)
    a.dp("add", 1, 0, imm=8)
    a.word(0xE8817FFC)                                  # stmia r1, {r2-r14}
    a.mrs(1)
    a.str_(1, 0, 64)
    a.dp("mov", 0, 0, imm=0)
    a.bx(14)
    load(a)
    a.pool()
    return a, idle7()


def own_mode():
    from roms import ctx_save
    a = Prog(BASE9)
    a.dp("mov", 4, 0, imm=0)
    a.dp("mov", 5, 0, imm=0)
    a.dp("mov", 8, 0, rm=13)
    a.label("turn")
    a.msr(1, imm=SVC)                                   # to a label: movs pc, lr
    a.li(1, SYS)
    a.word(0xE16FF001)                                  # msr spsr_fsxc, r1
    a.li(14, "label")
    a.word(0xE1B0F00E)                                  # movs pc, lr
    a.dp("add", 5, 5, imm=100)                          # (never)
    a.label("label")
    a.dp("add", 5, 5, imm=1)
    a.dp("add", 4, 4, imm=1)
    a.dp("cmp", 0, 4, imm=50)
    a.b("turn", cond=NE)
    a.mrs(6)
    a.dp("and", 6, 6, imm=0x1F)
    a.dp("sub", 8, 8, rm=13)                            # 0: the same sp, the mode's own
    a.li(0, SHARED + 0x100)                             # a context saved, and loaded in the same thread
    call(a, "save")
    a.dp("mov", 7, 0, rm=0)
    a.dp("cmp", 0, 0, imm=0)
    a.b("loaded", cond=NE)
    a.li(0, SHARED + 0x100)
    call(a, "load")
    a.label("loaded")
    a.finish([(4, 50, "eq"), (5, 50, "eq"), (6, 0x1F, "eq"), (7, 1, "eq"), (8, 0, "eq")])
    ctx_save(a)
    load(a)
    a.pool()
    return a, idle7()


def own_escape():
    a = Prog(BASE9)
    a.dp("mov", 4, 0, imm=0)
    a.dp("mov", 5, 0, imm=0)
    a.li(0, 0x04000004)
    a.dp("mov", 1, 0, imm=0x10)                         # DISPSTAT: the HBlank's interrupt
    a.strh(1, 0)
    a.li(0, 0x03003FFC)                                 # the DTCM's end, where the BIOS leaves it: the handler's address
    a.li(1, "handler")
    a.str_(1, 0)
    a.put(IE, 2)
    a.put(IME, 1)
    a.label("turn")
    a.msr(1, imm=0x1F)
    a.label("wait")                                     # nothing here ends it
    a.b("wait")
    a.label("escaped")
    a.dp("add", 5, 5, imm=1)
    a.label("both")
    a.dp("add", 4, 4, imm=1)
    a.dp("cmp", 0, 4, imm=1000)
    a.b("turn", cond=NE)
    a.put(IME, 0)
    a.finish([(4, 1000, "eq"), (5, 750, "eq")])
    a.label("entry")                                    # (called by nobody the core sees, found by its pointer)
    a.word(0xE92D4000)                                  # push {lr}
    a.dp("add", 13, 13, imm=4)
    a.dp("add", 5, 5, imm=0)
    a.b("both")
    a.label("handler")                                  # r0-r3, r12, lr lie at sp
    a.li(0, IF)
    a.dp("mov", 1, 0, imm=2)
    a.str_(1, 0)
    a.dp("and", 1, 4, imm=3)
    a.dp("cmp", 0, 1, imm=3)
    a.li(1, ("escaped", 4))
    a.li(2, ("entry", 4))
    a.dp("mov", 1, 0, rm=2, cond=0)
    a.str_(1, 13, 20)
    a.bx(14)
    a.pool()
    return a, idle7(), {"log_not": r"thread (1[6-9]|[2-9]\d) starts at"}


def near_save():
    a = Prog(BASE9)
    a.dp("mov", 4, 0, imm=0)
    a.dp("mov", 5, 0, imm=0)
    a.label("turn")
    a.li(0, SHARED)
    a.dp("mov", 1, 0, imm=0)
    call(a, "keeps")                                    # returns 5, SHARED: its middle
    a.dp("add", 5, 5, rm=0)
    a.li(2, SHARED)
    a.ldr(2, 2)
    a.dp("mov", 0, 0, imm=2)
    a.word(0xE12FFF32)                                  # blx r2: 2 + 4
    a.dp("add", 5, 5, rm=0)
    a.dp("add", 4, 4, imm=1)
    a.dp("cmp", 0, 4, imm=50)
    a.b("turn", cond=NE)
    a.finish([(4, 50, "eq"), (5, 50 * (5 + 6), "eq")])
    a.label("keeps")
    a.dp("add", 1, 15, imm=4)                           # r1 = here + 8 + 4: "middle"
    a.str_(1, 0)
    a.dp("mov", 0, 0, imm=1)
    a.label("middle")
    a.dp("add", 0, 0, imm=4)
    a.bx(14)
    a.pool()
    return a, idle7()


def own_itcm():
    from roms import ctx_save
    a = Prog(BASE9)
    main, worker = SHARED + 0x100, SHARED + 0x200
    a.put(0x200, 0xE2855001)                            # ARM: add r5, r5, #1; bx r9
    a.put(0x204, 0xE12FFF19)
    a.put(0x280, 0x47483510)                            # Thumb: add r5, #16; bx r9
    a.put(0x300, 0xE2855C01)                            # ARM: add r5, r5, #256; bx r9
    a.put(0x304, 0xE12FFF19)
    a.put(0x340, 0xE2888001)                            # ARM: add r8, r8, #1; bx r9
    a.put(0x344, 0xE12FFF19)
    a.put(0x380, 0x46C04748)                            # Thumb: bx r9; nop
    a.dp("mov", 5, 0, imm=0)
    for at, mode, on in ((0x200, SYS, "arm_on"), (0x280, SYS | 0x20, "thumb_on")):
        a.msr(1, imm=SVC)                               # an exception return of its own
        a.li(1, mode)
        a.word(0xE16FF001)                              # msr spsr_fsxc, r1
        a.li(9, on)
        a.li(14, at)
        a.word(0xE1B0F00E)                              # movs pc, lr
        a.dp("add", 5, 5, imm=0x1000)                   # (never)
        a.label(on)
    a.li(0, 0x04000004)                                 # an interrupt's handler that writes the place into its frame
    a.dp("mov", 1, 0, imm=0x10)
    a.strh(1, 0)
    a.li(0, 0x03003FFC)
    a.li(1, "handler")
    a.str_(1, 0)
    a.li(9, "irq_on")
    a.put(IE, 2)
    a.put(IME, 1)
    a.msr(1, imm=0x1F)
    a.label("wait")
    a.b("wait")
    a.label("irq_on")
    a.put(IME, 0)
    for reg, lr, on in ((6, 0x340, "arm_left"), (7, 0x381, "thumb_left")):
        a.put(SHARED, 0)                                # a new thread whose function returns there
        a.li(0, worker)
        for off, v in ((32, 7), (36, on), (52, STACK), (56, lr), (60, "worker"), (64, SYS)):
            a.li(1, v)
            a.str_(1, 0, off)
        a.li(0, main)
        call(a, "save")
        a.dp("cmp", 0, 0, imm=0)
        a.b(on + "_main", cond=NE)
        a.li(0, worker)
        call(a, "load")
        a.label(on)
        a.li(0, SHARED)
        a.str_(8, 0)
        a.li(0, main)
        call(a, "load")
        a.label(on + "_main")
        a.li(0, SHARED)
        a.ldr(reg, 0)
    a.finish([(5, 0x111, "eq"), (6, 9, "eq"), (7, 8, "eq")])
    a.label("worker")
    a.word(0xE92D4010)                                  # push {r4, lr}
    a.dp("add", 8, 8, imm=1)
    a.word(0xE8BD8010)                                  # pop {r4, pc}
    a.label("handler")
    a.put(IE, 0)
    a.put(IF, 2)
    a.li(1, 0x304)
    a.str_(1, 13, 20)
    a.bx(14)
    ctx_save(a)
    load(a)
    a.pool()
    return a, idle7()


def own_nowhere():
    a, b = Cases(9), Prog(BASE7)
    a.until(SHARED, 1, 1, "never")                      # (the ARM7 stops the run first)
    b.msr(1, imm=SVC)
    b.li(1, SYS)
    b.word(0xE16FF001)
    b.li(14, 0x200)
    b.word(0xE1B0F00E)                                  # movs pc, lr
    b.pool()
    return cartridge_of(a, b, 1, exit=1, log=[r"a context goes to 00000200 .*no thread saved there, nor memory"])


LIVE = 20                                               # threads that must go on, more than kManyThreads
LOST = 600                                              # threads left by a handler for good


def own_many():
    """Contexts of the handler's own at CTX + 64 i: r0-r3, r12 and where to go on (the BIOS's frame), r4-r11, sp, lr.
    Main is 0; each interrupt of it goes on at `escaped`, so what it was doing is lost; a worker goes on where it was."""
    ctx, cur, nxt, still, slots = SHARED + 0x400, SHARED, SHARED + 4, SHARED + 8, SHARED + 0x100
    a = Prog(BASE9)
    a.put(cur, ctx)
    a.put(nxt, ctx)
    a.put(still, 0)
    for r in (3, 4, 5, 6, 7):                           # the workers' contexts
        a.dp("mov", r, 0, imm=0)
    a.li(0, ctx + 64)
    a.li(1, STACK)
    a.li(2, ("live", 4))
    a.dp("mov", 3, 0, imm=1)
    a.label("make")
    a.str_(2, 0, 20)
    a.str_(3, 0, 24)                                    # its r4: which it is
    a.str_(1, 0, 56)
    a.dp("add", 0, 0, imm=64)
    a.dp("add", 1, 1, imm=0x100)
    a.dp("add", 3, 3, imm=1)
    a.dp("cmp", 0, 3, imm=LIVE + 1)
    a.b("make", cond=NE)
    a.dp("mov", 4, 0, imm=0)
    a.li(0, 0x04000004)
    a.dp("mov", 1, 0, imm=0x10)                         # DISPSTAT: the HBlank's interrupt
    a.strh(1, 0)
    a.li(0, 0x03003FFC)
    a.li(1, "handler")
    a.str_(1, 0)
    a.put(IE, 2)
    a.put(IME, 1)
    a.msr(1, imm=0x1F)
    a.label("wait")
    a.b("wait")
    a.label("escaped")
    a.dp("add", 4, 4, imm=1)
    a.li(0, LOST)
    a.dp("cmp", 0, 4, rm=0)
    a.b("wait", cond=LT)
    a.put(IME, 0)
    a.dp("mov", 5, 0, imm=0)                            # r5: workers that ran on, r6: begun once, r7: faults
    a.dp("mov", 6, 0, imm=0)
    a.dp("mov", 7, 0, imm=0)
    a.li(0, slots + 16)
    a.dp("mov", 3, 0, imm=LIVE)
    a.label("sum")
    a.ldr(1, 0)                                         # its turns: at least one for each time it was let run
    a.dp("cmp", 0, 1, imm=LOST // LIVE)
    a.dp("add", 5, 5, imm=1, cond=GE)
    a.ldr(1, 0, 4)
    a.dp("add", 6, 6, rm=1)
    a.ldr(1, 0, 8)
    a.dp("add", 7, 7, rm=1)
    a.dp("add", 0, 0, imm=16)
    a.dp("sub", 3, 3, imm=1, s=True)
    a.b("sum", cond=NE)
    a.li(0, still)                                      # interrupts of a worker that had not run on: none
    a.ldr(8, 0)
    a.finish([(4, LOST, "eq"), (5, LIVE, "eq"), (6, LIVE, "eq"), (7, 0, "eq"), (8, 0, "eq")])
    a.label("live")                                     # a worker: r4 which, r5 its turns, r6 three times that
    a.word(0xE92D4000)                                  # push {lr}
    a.li(10, slots)
    a.dp("add", 10, 10, rm=4, shift="lsl", amount=4)
    a.ldr(0, 10, 4)
    a.dp("add", 0, 0, imm=1)
    a.str_(0, 10, 4)
    a.dp("mov", 5, 0, imm=0)
    a.dp("mov", 6, 0, imm=0)
    a.label("live_loop")
    a.dp("add", 5, 5, imm=1)
    a.dp("add", 6, 6, imm=3)
    call(a, "triple")                                   # r0 = 3 r5
    a.dp("cmp", 0, 0, rm=6)
    a.dp("add", 7, 7, imm=1, cond=NE)
    a.str_(5, 10)
    a.str_(7, 10, 8)
    a.b("live_loop")
    a.label("triple")
    a.dp("add", 0, 5, rm=5, shift="lsl", amount=1)
    a.bx(14)
    a.label("handler")                                  # r0-r3, r12, lr lie at sp
    a.put(IF, 2)
    a.li(0, cur)
    a.ldr(1, 0)
    a.li(3, ctx)
    a.dp("cmp", 0, 1, rm=3)
    a.b("ran", cond=0)
    a.ldr(2, 1, 28)                                     # a worker: did its r5 go on since its last interrupt?
    a.dp("cmp", 0, 2, rm=5)
    a.b("ran", cond=NE)
    a.li(2, still)
    a.ldr(3, 2)
    a.dp("add", 3, 3, imm=1)
    a.str_(3, 2)
    a.label("ran")
    a.dp("add", 2, 1, imm=24)
    a.word(0xE8A20FF0)                                  # stmia r2!, {r4-r11}
    a.word(0xE8C26000)                                  # stmia r2, {sp, lr}^
    a.word(0xE1A00000)
    a.word(0xE89D03F0)                                  # ldmia sp, {r4-r9}
    a.li(3, ctx)
    a.dp("cmp", 0, 1, rm=3)
    a.li(12, ("escaped", 4))
    a.dp("mov", 9, 0, rm=12, cond=0)                    # main: what it was doing is lost
    a.word(0xE88103F0)                                  # stmia r1, {r4-r9}
    a.dp("mov", 1, 0, rm=3)                             # a worker's turn is over: main's
    a.b("go", cond=NE)
    a.li(2, nxt)
    a.ldr(1, 2)
    a.dp("add", 1, 1, imm=64)
    a.li(12, ctx + 64 * (LIVE + 1))
    a.dp("cmp", 0, 1, rm=12)
    a.dp("add", 1, 3, imm=64, cond=0)
    a.str_(1, 2)
    a.label("go")
    a.str_(1, 0)
    a.word(0xE89103F0)                                  # ldmia r1, {r4-r9}
    a.word(0xE88D03F0)                                  # stmia sp, {r4-r9}
    a.dp("add", 2, 1, imm=24)
    a.word(0xE8B20FF0)                                  # ldmia r2!, {r4-r11}
    a.word(0xE8D26000)                                  # ldmia r2, {sp, lr}^
    a.word(0xE1A00000)
    a.bx(14)
    a.pool()
    return a, idle7(), {"log_not": r"thread ([4-9]\d|\d{3,}) starts at"}


def own_blocks():
    """Coroutines kept in a block each (discover.rs, exchange). Two that are begun, go back by an address out of memory and
    end, every fourth time, by a way that keeps nothing, and are made again; one of the other form, that keeps its pc."""
    a = Prog(BASE9)
    main, now, other = SHARED + 0x100, SHARED + 0x180, SHARED + 0x200      # (who is here: from, to)
    blocks, last = [SHARED + 0x300 + 0x40 * k for k in range(2)], SHARED + 0x400
    turns = JUMPS // 3
    for k in range(3):
        a.put(SHARED + 4 * k, 0)
        a.put(blocks[k] + 32 if k < 2 else last + 32, STACK + 0x1000 * k)
        a.li(1, "begin%d" % k)
        a.li(0, blocks[k] + 36 if k < 2 else last + 40)
        a.str_(1, 0)
    a.li(4, turns)
    a.dp("mov", 5, 0, imm=5)
    a.dp("mov", 6, 0, rm=13)
    a.label("loop")
    for k, at in enumerate(blocks):
        a.li(0, main)
        a.li(1, at)
        call(a, "enter")
        a.dp("cmp", 0, 0, imm=1)                        # over: made again
        a.b("on%d" % k, cond=NE)
        a.put(at + 32, STACK + 0x1000 * k)
        a.li(1, "begin%d" % k)
        a.li(0, at + 36)
        a.str_(1, 0)
        a.label("on%d" % k)
    a.li(1, other)
    a.li(2, last)
    call(a, "swap")
    a.dp("sub", 4, 4, imm=1, s=True)
    a.b("loop", cond=NE)
    a.dp("sub", 6, 6, rm=13)
    for k in range(3):
        a.li(0, SHARED + 4 * k)
        a.ldr(7 + k, 0)
    a.finish([(4, 0, "eq"), (5, 5, "eq"), (6, 0, "eq"), (7, turns // 4 * 3, "eq"), (8, turns // 4 * 6, "eq"), (9, turns, "eq")])
    for k in range(3):
        a.label("begin%d" % k)
        a.word(0xE92D41F0)                              # push {r4-r8, lr}
        a.dp("mov", 4, 0, imm=3)
        a.li(5, SHARED + 4 * k)
        a.dp("mov", 8, 0, imm=k + 1 if k < 2 else 1)
        a.label("more%d" % k)
        a.ldr(0, 5)
        a.dp("add", 0, 0, rm=8)
        a.str_(0, 5)
        call(a, "deep%d" % k)
        if k < 2:
            a.dp("sub", 4, 4, imm=1, s=True)
            a.b("more%d" % k, cond=NE)
            call(a, "over")
        else:
            a.b("more%d" % k)
        a.label("deep%d" % k)
        a.word(0xE92D4008)                              # push {r3, lr}
        if k < 2:
            call(a, "give")
        else:
            a.li(1, last)
            a.li(2, other)
            call(a, "swap")
        a.word(0xE8BD8008)                              # pop {r3, pc}
    a.pool()
    a.label("enter")
    a.li(12, now)
    a.str_(0, 12)
    a.str_(1, 12, 4)
    a.word(0xE8A06FF0)                                  # stmia r0!, {r4-r11, sp, lr}
    a.word(0xE8B16FF0)                                  # ldmia r1!, {r4-r11, sp, lr}
    a.bx(14)
    a.label("give")
    a.li(12, now)
    a.dp("mov", 0, 0, imm=0)
    a.ldr(1, 12, 4)
    a.word(0xE8A16FF0)
    a.ldr(1, 12)
    a.word(0xE8B16FF0)
    a.bx(14)
    a.label("over")
    a.li(12, now)
    a.dp("mov", 0, 0, imm=1)
    a.ldr(1, 12)
    a.word(0xE8B16FF0)
    a.bx(14)
    a.label("swap")
    a.word(0xE8816FF0)                                  # stmia r1, {r4-r11, sp, lr}
    a.word(0xE28F3004)                                  # add r3, pc, #4
    a.word(0xE5813028)                                  # str r3, [r1, #40]
    a.word(0xE892EFF0)                                  # ldmia r2, {r4-r11, sp, lr, pc}
    a.bx(14)
    a.pool()
    return a, idle7(), {"log_not": r"thread \d+ starts|not known beforehand"}
