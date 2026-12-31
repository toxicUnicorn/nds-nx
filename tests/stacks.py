"""How deep a guest thread goes on its host stack, and what is said of it: python3 tests/stacks.py [--jobs N]

Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL). A cartridge calls itself twice as deep in each frame, with the
smallest frames there are (two registers pushed). What the runtime says it used grows by the same for each call, is the same
whatever the stack's size; past the half there is a line in the log, and past the end the run ends as STACK_OVERFLOW, the save
kept. The guest's own stack bounds it: the ARM9's fast memory holds 2048 such frames, and the smallest host stack (1 MiB,
where the console has little memory) has room for them twice over. And a scheduler that goes on for sixty thousand tasks and
their longjmps does not go deeper than it was after the first.

Not checked here: the console's own frames, which are of another size. The log's `stacks:` line is there for that."""
import argparse
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import gpu_loads                                        # noqa: E402
import roms_threads                                     # noqa: E402
import runenv                                           # noqa: E402
from romkit import BASE9, NE, Prog, call                # noqa: E402

FIRST = 32                                              # calls in the first frame; twice as many in each after


def deeper(until=1 << 15):
    a = Prog(BASE9)
    a.li(13, 0x02380000 - 0x100)                        # (a stack of the program's own in the main memory: 8 bytes a call)
    a.li(4, FIRST)
    a.li(6, until)
    a.label("frame")
    a.dp("mov", 0, 0, rm=4)
    call(a, "down")
    a.wait(0x04000004, 0x01FF0000, 191 << 16)
    a.wait(0x04000004, 0x01FF0000, 192 << 16)
    a.dp("cmp", 0, 4, rm=6)
    a.dp("add", 4, 4, rm=4, cond=NE)
    a.b("frame")
    a.label("down")
    a.push([4, 14])
    a.dp("sub", 0, 0, imm=1, s=True)
    a.b("down", cond=NE, link=True)
    a.pop([4, 15])
    a.pool()
    return a


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--rom", help="only write the cartridge that goes deeper")
    a = ap.parse_args()
    if a.rom:
        with open(a.rom, "wb") as f:
            f.write(gpu_loads.cartridge(None, 0, deeper()))
        return 0
    check = gpu_loads.Checks()
    with tempfile.TemporaryDirectory(prefix="nds-nx-stacks-") as out:
        def ran(game, frames, kb):
            p = subprocess.run([*game, str(frames)], capture_output=True, text=True, timeout=60, env=runenv.clean(NDS_OUT=out, NDS_REPORT=1, NDS_STACK_KB=kb))
            deep = re.findall(r"stacks: \d+ threads; the deepest was (\d+) KiB of (\d+)", p.stderr)
            return p.returncode, [tuple(map(int, d)) for d in deep], p.stderr.count("more than half of its stack"), re.findall(r"exit: (\w+)", p.stderr)

        game = gpu_loads.played(out, "deeper", a.jobs, 0, None, deeper())
        half_way = gpu_loads.played(out, "half-way", a.jobs, 0, None, deeper(FIRST << 7))      # (and there it stays)
        at = {k: ran(game, k, 16384) for k in (4, 7, 8)}
        check("it is said, once", [len(r[1]) for r in at.values()], [1, 1, 1])
        check("no word of a stack half full", [r[2:] for r in at.values()], [(0, ["NORMAL_EXIT"])] * 3)
        deep = {k: r[1][0][0] for k, r in at.items()}
        calls = {k: FIRST << k - 1 for k in at}         # (the last of those frames had so many)
        each = (deep[8] - deep[7]) * 1024 / (calls[8] - calls[7])
        check("so many bytes a call, the same all the way", 32 <= each <= 512 and abs((deep[7] - deep[4]) * 1024 / (calls[7] - calls[4]) - each) < 16, True)
        print("%d KiB after 4 frames, %d after 7, %d after 8: %d bytes a call" % (*deep.values(), each))
        check("the same in a small stack", ran(game, 7, 1024)[1], [(deep[7], 1024)])
        check("the DS's fast memory full of such calls: under half of 1 MiB", 2048 * each < 512 * 1024, True)
        code, _, half, end = ran(half_way, 200, deep[8] + 200)
        check("more than half: a line, once", (code, half, end), (0, 1, ["NORMAL_EXIT"]))
        code, told, half, end = ran(game, 30, 256)
        check("past the end", (code, half <= 1, end), (1, True, ["STACK_OVERFLOW"]))
        check("... and the report has it", len(told) == 1 and 190 <= told[0][0] < 256, True)
        check("past the end of 1 MiB, at once", ran(game, 30, 1024)[::3], (1, ["STACK_OVERFLOW"]))
        # a scheduler's tasks, each left by a longjmp, or by a change of stacks of its own
        for what, make in (("tasks", roms_threads.far_jump), ("changes", roms_threads.own_tasks), ("in a ring", roms_threads.own_ring)):
            game = gpu_loads.played(out, what, a.jobs, 0, None, make()[0])
            soon, late = ran(game, 2, 1024), ran(game, 200, 1024)
            check("sixty thousand %s: no deeper than after the first" % what, (soon[0], late[0], late[1], [k < 32 for k, _ in soon[1]]), (0, 0, soon[1], [True]))
            print("%s: %s KiB" % (what, soon[1]))
    print("cases: %d run, %d failed" % (check.run, check.failed))
    return check.failed != 0


if __name__ == "__main__":
    sys.exit(main())
