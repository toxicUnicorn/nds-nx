"""The Rust core held to ndskit: python core/tests/compare.py NDS_CORE [--code] [GAME.nds ...]

Every segment of every cartridge must be the same bytes at the same address, and every instruction
the same field by field: all 65536 Thumb halfwords, ARM words at random, and some of the cartridges'.
With no cartridge, the instructions alone (tests/instructions.py runs it so).
With --code, the C++ of each cartridge must be the same instead, or without one that of ndskit's
instruction test (every form of every instruction), when the core looks no further than ndskit does (--rounds 1)."""
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from ndskit import arm                              # noqa: E402
from ndskit.recomp import discover                  # noqa: E402
from ndskit.rom import Rom                          # noqa: E402


def fields(i):
    def o(v):
        return "-" if v is None else str(v & 0xFFFFFFFF)
    return " ".join([
        i.op, str(i.size), str(i.cond), str(int(i.s)), o(i.rd), o(i.rd2), o(i.rn), o(i.rm), o(i.rs), o(i.imm), str(i.rot),
        i.shift or "-", str(i.shift_imm), "".join(str(int(bool(x))) for x in (i.pre, i.add, i.writeback, i.user)),
        str(i.reglist or 0), i.mode or "-", str(int(bool(i.spsr))), str(i.mask or 0), o(i.cp), o(i.op1), o(i.op2), o(i.crd),
        o(i.crn), o(i.crm), str(int(bool(i.long))), o(i.target), i.exchange or "-", str(int(i.writes_pc)), str(int(i.is_call)),
        o(i.literal_size)])


def segments(rom):
    out = []
    for cpu in (9, 7):
        segs = [(None, s.base, s.data) for s in discover.segments_from_rom(rom, cpu)[0]]
        segs += [(o.id, o.ram, discover.overlay_data(rom, o)) for o in (rom.overlays9 if cpu == 9 else rom.overlays7)]
        out += [(cpu, i, b, bytes(d)) for i, b, d in segs]
    return out


def lines(path):
    """A generated file without what makes no difference: comments, and the braces ndskit doubles around a return."""
    with open(path, encoding="utf-8") as f:
        out = [re.sub(r"[ \t]*//.*", "", x) for x in f.read().split("\n")]
    return [re.sub(r"[{} ]", "", x) if "c.pc = x; return;" in x else x for x in out]


STILL = re.compile(r"\s*ARM_STILL\(c, \d+, 0x[0-9A-F]+u\);")


def without_own(core, other):
    """The core's lines but for the ARM_STILL that ndskit has not: where a folded literal may have been written over."""
    out, k = [], 0
    for x in core:
        if STILL.fullmatch(x) and (k >= len(other) or other[k] != x):
            continue
        out.append(x)
        k += 1
    return out


def code(core, what, ndskit_args):
    """How many of the files ndskit and the core write for `what` differ."""
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "ndskit"), os.path.join(d, "core")
        subprocess.run([sys.executable, "-m", "ndskit.recomp", *ndskit_args, "--no-comments", "--out", a],
                       cwd=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."), check=True, stdout=subprocess.DEVNULL)
        if what is None:                            # the instruction test: ndskit has just written its programs
            what = []
            for cpu in ("9", "7"):
                t = os.path.join(a, "selftest", "optest%s" % cpu)
                with open(t + ".txt") as f:
                    keys = [x.split()[1] for x in f if x.startswith("func ")]
                what.append("OPTEST%s=%s.bin@2000000:%s+%s" % (cpu, t, cpu, ",".join(keys)))
        subprocess.run([core, "recompile", *what, "--rounds", "1", "--out", b], check=True, stdout=subprocess.DEVNULL)
        names = [{f for f in os.listdir(x) if f.endswith((".cpp", ".h"))} for x in (a, b)]
        wrong = sorted(names[0] ^ names[1])
        for f in sorted(names[0] & names[1]):
            x = lines(os.path.join(a, f))
            y = without_own(lines(os.path.join(b, f)), x)
            if x != y:
                wrong.append(f)
                k = next((i for i, p in enumerate(zip(x, y)) if p[0] != p[1]), min(len(x), len(y)) - 1)
                print("  %s:%d\n    ndskit %s\n    core   %s" % (f, k + 1, x[k][:200], y[k][:200]))
        return len(wrong), len(names[0])


def main():
    if sys.argv[2:3] == ["--code"]:
        bad = 0
        for path in sys.argv[3:] or [None]:
            n, of = code(sys.argv[1], path and [path], [path] if path else ["--optest"])
            print("%s: %d files, %d differ" % (os.path.basename(path) if path else "every instruction", of, n), flush=True)
            bad += n
        sys.exit(bool(bad))
    core, bad, asked = sys.argv[1], 0, set()
    rng = random.Random(1)
    for path in sys.argv[2:]:
        with open(path, "rb") as f:
            segs = segments(Rom(f.read()))
        want = ["%d %s %08X %X %08X" % (c, "-" if i is None else i, b, len(d), zlib.crc32(d)) for c, i, b, d in segs]
        got = subprocess.run([core, "segments", path], capture_output=True, text=True).stdout.splitlines()
        if want != got:
            bad += 1
            print("segments differ: %s: %s" % (path, [x for x in zip(want, got) if x[0] != x[1]][:2] or (len(want), len(got))))
        for c, _, b, d in segs:
            for _ in range(min(3000, len(d) // 8)):
                o = rng.randrange(0, len(d) - 4) & ~3
                asked.add(("arm", 5 if c == 9 else 4, b + o, struct.unpack_from("<I", d, o)[0], None))
    print("%d cartridges: segments %s" % (len(sys.argv) - 2, "differ" if bad else "the same"), flush=True)
    for arch in (4, 5):
        for h in range(65536):
            for nxt in (None, 0xF800 | rng.getrandbits(11), 0xE800 | rng.getrandbits(11)) if h >> 11 == 30 else (rng.getrandbits(16),):
                asked.add(("thumb", arch, 0x02000000 + 2 * rng.getrandbits(20), h, nxt))
        for _ in range(400000):
            w = rng.getrandbits(32)
            if rng.random() < 0.3:                  # the crowded corner: bits 27-25 clear
                w = w & 0xF1FFFFFF | rng.choice((0, 0x90, 0x000FFF00, 0xF000))
            asked.add(("arm", arch, 4 * rng.getrandbits(30), w, None))
    asked = sorted(asked, key=lambda q: (q[0], q[1], q[2], q[3], q[4] or 0))
    text = "".join("%s %d %X %X%s\n" % (*q[:4], "" if q[4] is None else " %X" % q[4]) for q in asked)
    got = subprocess.run([core, "decode"], input=text, capture_output=True, text=True).stdout.splitlines()
    wrong = 0
    for q, g in zip(asked, got):
        i = arm.decode_arm(q[3], q[2], q[1]) if q[0] == "arm" else arm.decode_thumb(q[3], q[2], q[4], q[1])
        w = fields(i)
        if w != g:
            wrong += 1
            if wrong <= 8:
                print("%s\n  ndskit %s\n  core   %s" % (q, w, g))
    if len(got) != len(asked):
        wrong += 1
        print("%d answers for %d questions" % (len(got), len(asked)))
    print("%d instructions, %d differ" % (len(asked), wrong))
    sys.exit(bool(bad or wrong))


if __name__ == "__main__":
    main()
