"""Code and constants that change in memory: what a recompiled function does once they are not those it was built from.

    python tests/code_changes.py [DIR]          (needs g++ and core/bin/nds-core; Linux or WSL)

A cartridge is made of a small program (ARM and Thumb, an ITCM part, three overlays over one address, a program
of the ARM7) and recompiled as any game is. Then tests/code_changes.cpp writes over parts of it, by either CPU
and through the repetitions of main RAM, and calls it: the answers must be the ones of what lies in memory now,
recompiled, recompiled with every literal read as it runs, and with everything interpreted."""
import concurrent.futures
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402

BASE, ITCM, OV, BASE7 = 0x02000000, 0x01FF8000, 0x02010000, 0x03800000


def words(*w):
    return b"".join(struct.pack("<I", x) for x in w)


def bl(at, to, link=True):
    return (0xEB000000 if link else 0xEA000000) | ((to - at - 8) >> 2 & 0xFFFFFF)


def ret(n):                                             # mov r0, #n; bx lr
    return words(0xE3A00000 | n, 0xE12FFF1E)


def image(parts, size):
    b = bytearray(size)
    for at, data in parts.items():
        b[at:at + len(data)] = data
    return bytes(b)


PUSH, POP = 0xE52DE004, 0xE49DF004                      # push {lr}; pop {pc}
FUNCS = [0x100, 0x120, 0x140, 0x160, 0x180, 0x210, 0x240, 0x260, 0x280, 0x2C0, 0x2E0, 0x300, 0x320, 0x340, 0x380, 0x3A0,
         0x3C0, 0x3E0, 0x400]
WORD = 0x44332211
VRAM = 0x06800000
vram = ret(60) + b"\0" * 8
main = image({
    # the start, never run here: how the functions are found
    0x000: words(PUSH, *(bl(BASE + 4 + 4 * k, BASE + f) for k, f in enumerate(FUNCS)), POP),
    0x100: ret(1),                                      # A
    0x120: words(PUSH, bl(BASE + 0x124, BASE + 0x100), POP),            # calls A
    0x140: words(bl(BASE + 0x140, BASE + 0x100, False)),                # jumps to A
    0x160: words(PUSH, 0xE59F3004, 0xE12FFF33, POP, BASE + 0x100),      # ldr r3, =A; blx r3
    0x180: words(0xE59F0000, 0xE12FFF1E, 0x1234),       # ldr r0, =0x1234; bx lr
    0x200: struct.pack("<2H", 0x2005, 0x4770),          # Thumb: movs r0, #5; bx lr
    0x210: words(PUSH, 0xFA000000 | ((BASE + 0x200 - (BASE + 0x214) - 8) >> 2 & 0xFFFFFF), POP),    # blx the Thumb one
    # writes over the function it calls: str r1, [r2]; bl A2; pop {pc}
    0x240: words(PUSH, 0xE5821000, bl(BASE + 0x248, BASE + 0x260), POP),
    0x260: ret(6),
    # a loop that a store of its own changes: r0 = 0, then add r0, r0, #1 until r3 is 0 (str r1, [r2] in it)
    0x280: words(0xE3A00000, 0xE2800001, 0xE5821000, 0xE2533001, 0x1AFFFFFB, 0xE12FFF1E),
    # calls the writer at 0x2E0 (str r1, [r2]; bx lr), then goes on with what the writer changed below it
    0x2C0: words(PUSH, bl(BASE + 0x2C4, BASE + 0x2E0), 0xE3A00007, POP),
    0x2E0: words(0xE5821000, 0xE12FFF1E),
    0x300: words(PUSH, bl(BASE + 0x304, ITCM + 0x20), POP),             # calls the ITCM
    0x320: words(PUSH, 0xE59F3004, 0xE12FFF33, POP, OV + 0x40),         # calls the overlay's function through a pointer
    0x340: words(0xE3A00003, 0xE2800004, 0xE12FFF1E),   # mov r0, #3; add r0, r0, #4; bx lr
    # a literal written just before it is read: str r1, [r2]; ldr r0, =7; bx lr
    0x380: words(0xE5821000, 0xE59F0000, 0xE12FFF1E, 7),
    # literals read across their alignment: ldr r0, [pc, #1]; ldrh r0, [pc, #1]
    0x3A0: words(0xE59F0001, 0xE12FFF1E, WORD, 0x55),
    0x3C0: words(0xE1DF00B1, 0xE12FFF1E, WORD),
    # one written further on in the loop that reads it: ldr r0, =7; str r1, [r2]; subs r3, r3, #1; bne; bx lr
    0x3E0: words(0xE59F000C, 0xE5821000, 0xE2533001, 0x1AFFFFFB, 0xE12FFF1E, 7),
    # into VRAM: ldr r12, =VRAM; bx r12
    0x400: words(0xE59FC000, 0xE12FFF1C, VRAM),
    0xF00: words(BASE + 0x1110, BASE + 0x1128, BASE + 0x1000, 0, 0, 0, 0x04000000, 0, 0),    # the SDK's module parameters
}, 0x1000)
itcm = image({0x20: ret(30)}, 0x100)
main7 = image({
    0x00: ret(70), 0x20: words(PUSH, bl(BASE7 + 0x24, BASE7 + 0x00), POP),
    0x40: words(PUSH, bl(BASE7 + 0x44, BASE7 + 0x20), bl(BASE7 + 0x48, BASE7 + 0x60), bl(BASE7 + 0x4C, BASE7 + 0x80), POP),
    0x60: words(0xE1DF00B1, 0xE12FFF1E, WORD),          # ldrh r0, [pc, #1]: rotated on this CPU
    0x80: words(0xE1DF00F1, 0xE12FFF1E, 0x44338011),    # ldrsh r0, [pc, #1]: the byte
}, 0x100)


def overlay(n):                                         # f: calls g beside it, adds the overlay's number
    return image({0x00: ret(n), 0x40: words(PUSH, bl(OV + 0x44, OV), 0xE2800000 | 100, POP),
                  0x80: words(OV, OV + 0x40)}, 0x100)      # (its static initialisers: how the two are found)


def cartridge():
    """The programs as a cartridge holds them: the ARM9's with its ITCM part behind it, to be copied by its start."""
    parts, at = {}, 0x4000

    def put(data):
        nonlocal at
        parts[at] = data
        at += len(data) + 0x3F & ~0x3F
        return at - (len(data) + 0x3F & ~0x3F)
    arm9 = main + itcm + vram + words(ITCM, len(itcm), 0, VRAM, len(vram), 0)
    o9 = put(arm9 + words(0xDEC00621, 0xF00, 0))
    o7 = put(main7)
    files = [put(overlay(n)) for n in (1, 2, 3)]
    table = put(b"".join(words(n, OV, 0x100, 0, OV + 0x80, OV + 0x88, n - 1, 0) for n in (1, 2, 3)))
    fat = put(b"".join(words(f, f + 0x100) for f in files))
    header = bytearray(0x200)
    header[:16] = b"CODECHANGES\0TEST"
    header[0x20:0x40] = words(o9, BASE, BASE, len(arm9), o7, BASE7 + 0x40, BASE7, len(main7))
    header[0x40:0x60] = words(0, 0, fat, 24, table, 96, 0, 0)
    parts[0] = bytes(header)
    return image(parts, at)


def main_():
    out = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="nds-nx-code-")
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    os.makedirs(out, exist_ok=True)
    for name, data in (("test.nds", cartridge()), ("main.bin", main), ("itcm.bin", itcm), ("main7.bin", main7),
                       *(("ov%d.bin" % n, overlay(n)) for n in (1, 2, 3))):
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
    rt = os.path.join(ROOT, "ndskit", "runtime")

    def one(name, *options):
        code, exe = os.path.join(out, name), os.path.join(out, name + ".test")
        subprocess.run([core, "recompile", os.path.join(out, "test.nds"), "--out", code, *options], check=True, stdout=subprocess.DEVNULL)
        srcs = [os.path.join(code, x) for x in sorted(os.listdir(code)) if x.endswith(".cpp")]
        subprocess.run(["g++", "-std=c++20", "-O1", "-w", "-DNDS_CHECKED", "-I" + rt, "-o", exe, os.path.join(ROOT, "tests", "code_changes.cpp"), *srcs]
                       + [os.path.join(rt, x + ".cpp") for x in ("core", "interp")], check=True)
        return exe
    with concurrent.futures.ThreadPoolExecutor() as ex:
        plain, reading = ex.submit(one, "recompiled"), ex.submit(one, "reading", "--read-literals")
        runs = [[plain.result(), out, "recompiled"], [reading.result(), out, "literals read"], [plain.result(), out, "interpreted"]]
    code = ran = bad = 0
    for r in runs:
        p = subprocess.run(r, capture_output=True, text=True)
        print((p.stdout + p.stderr).rstrip())
        n = re.search(r"^(\d+) bad of (\d+)$", p.stdout, re.M)
        code = code or p.returncode or (0 if n else 1)
        ran, bad = ran + int(n[2] if n else 0), bad + int(n[1] if n else 1)
    print("cases: %d run, %d failed (calls)" % (ran, bad))
    sys.exit(code != 0)


if __name__ == "__main__":
    main_()
