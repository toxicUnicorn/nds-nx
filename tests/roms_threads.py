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
                  address is called later, in its middle"""
from romkit import BASE9, IE, IF, IME, NE, SHARED, Prog, call, idle7

TURNS = 3000
__doc__ %= TURNS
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
