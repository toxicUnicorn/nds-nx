"""The same C++ from the same programs, whatever the number of threads: python tests/repeat.py [--seeds 1-4]

Needs core/bin/nds-core. Random programs of tests/fuzz.py, and a cartridge of our own whose overlays call each other,
are recompiled on 1, 2 and 8 threads (and 0, and 64) into empty folders: the same files, byte for byte. Again into the
same folder: nothing is written that did not change (its time stays). A smaller program after a larger one leaves none
of the larger one's files, and a file of the user's own stays. Whether the code is right is tests/fuzz.py's affair."""
import argparse
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools")]
import build                                            # noqa: E402
import fuzz                                             # noqa: E402

BAD, RAN = [], []
BX_LR, PUSH, POP = 0xE12FFF1E, 0xE92D4000, 0xE8BD8000   # bx lr; push {lr}; pop {pc}


def check(what, got, want):
    RAN.append(what)
    if got != want:
        BAD.append("%s: %.300r, not %.300r" % (what, got, want))


def words(*w):
    return struct.pack("<%dI" % len(w), *w)


def bl(at, to):
    return 0xEB000000 | (to - at - 8 >> 2) & 0xFFFFFF


def cartridge(n=8):
    """n overlays for the ARM9, two at each address. Each begins with a function its list of initialisers names, which
    calls the second function of the overlays at the next address; that one only they know of."""
    base = 0x02000000
    place = lambda k: 0x02100000 + (k // 2) * 0x10000   # noqa: E731
    files = []
    for k in range(n):
        at, to = place(k), place((k + 2) % n) + 16
        files.append(words(PUSH, bl(at + 4, to), 0xE3A00000 | k, POP,                   # push; bl; mov r0, #k; pop
                           PUSH, bl(at + 20, base + 8), 0xE2800000 | k, POP, at))       # push; bl; add r0, r0, #k; pop; the list
    arm9, arm7 = words(0xE3A00001, BX_LR, 0xE2800001, BX_LR), words(0xE3A00007, BX_LR)
    rom = bytearray(0x4000)
    rom[:4], rom[12:16] = b"SELF", b"ABCE"
    table = 0x4000 + 0x100
    fat = table + 32 * n
    data = fat + 8 * n
    rom[0x20:0x40] = words(0x4000, base, base, len(arm9), 0x4080, 0x03800000, 0x03800000, len(arm7))
    rom[0x48:0x58] = words(fat, 8 * n, table, 32 * n)
    rom += arm9.ljust(0x80, b"\0") + arm7.ljust(0x80, b"\0")
    for k, f in enumerate(files):
        rom += words(k, place(k), len(f), 0, place(k) + 32, place(k) + 36, k, 0)
    for k, f in enumerate(files):
        rom += words(data + k * len(f), data + (k + 1) * len(f))
    return bytes(rom) + b"".join(files)


def recompile(what, out, jobs, *more):
    r = subprocess.run([build.core(), "recompile", *what, "--out", out, "--jobs", str(jobs), *more], capture_output=True, text=True)
    if r.returncode:
        sys.exit("nds-core: " + r.stderr)
    return r.stdout


def files(d):
    """{name: bytes}; report.txt without how long it took, at the end of its first line."""
    out = {}
    for n in sorted(os.listdir(d)):
        with open(os.path.join(d, n), "rb") as f:
            out[n] = f.read()
    out["report.txt"], n = re.subn(rb"\A(.*), [\d.]+ s$", rb"\1", out["report.txt"], count=1, flags=re.M)
    if n != 1:
        sys.exit("report.txt does not say how long it took")
    return out


def differ(a, b):
    """The files that are not in both, byte for byte."""
    return sorted(n for n in a.keys() | b.keys() if a.get(n) != b.get(n))


def times(d):
    return {n: os.stat(os.path.join(d, n)).st_mtime_ns for n in sorted(os.listdir(d)) if n.endswith((".cpp", ".h"))}


def program(name, what, smaller, tmp):
    """All of it for one program; `smaller`: another one, written into its folder after it."""
    d = os.path.join(tmp, name)
    os.makedirs(d)
    at = lambda jobs: os.path.join(d, "jobs%s" % jobs)  # noqa: E731
    recompile(what, at(1), 1)
    one = files(at(1))
    check(name + ": there is something to compare", sum(n.startswith("p_") and n.endswith(".cpp") for n in one) > 2, True)
    for jobs in (2, 8, 0, 64):
        recompile(what, at(jobs), jobs)
        check("%s: --jobs %d as --jobs 1" % (name, jobs), differ(one, files(at(jobs))), [])
    # again, into the same folder
    for n in os.listdir(at(8)):
        os.utime(os.path.join(at(8), n), (1e9, 1e9))
    before = times(at(8))
    recompile(what, at(8), 8)
    check(name + ": again: no time but the report's changes", (times(at(8)), differ(one, files(at(8)))), (before, []))
    # the smaller one after it
    with open(os.path.join(at(8), "mine.cpp"), "w") as f:
        f.write("// mine\n")
    recompile(smaller, at(8), 8)
    recompile(smaller, os.path.join(d, "alone"), 1)
    alone, after = files(os.path.join(d, "alone")), files(at(8))
    check(name + ": the smaller one makes fewer files", len(alone) < len(one), True)
    check(name + ": the smaller one after it: its own files, and the user's", (differ(alone, after), after.get("mine.cpp")), (["mine.cpp"], b"// mine\n"))
    # that the comparison sees a byte, a file more and a file less
    spoilt = dict(one, extra=b"")
    first = next(n for n in one if n.startswith("p_"))
    spoilt[first] += b" "
    del spoilt["modules.cpp"]
    check(name + ": the comparison's own control", differ(one, spoilt), sorted([first, "extra", "modules.cpp"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default="1-4")
    a = ap.parse_args()
    if not build.core():
        sys.exit("the recompiler is not built: bash core/build.sh")
    with tempfile.TemporaryDirectory(prefix="nds-nx-repeat-") as tmp:
        for seed in fuzz.seeds(a.seeds):
            def made(n):
                out = ["--per-file", "300"]             # (many files: more for the threads to do at once)
                for cpu in (9, 7):
                    code, funcs = fuzz.Gen(seed, cpu).program(n)
                    path = os.path.join(tmp, "s%d-%d-%d.bin" % (seed, cpu, n))
                    with open(path, "wb") as f:
                        f.write(code)
                    out.append("ARM%d=%s@%X:%d+%s" % (cpu, path, fuzz.BASE, cpu, ",".join("%X" % f[0] for f in funcs)))
                return out
            program("seed %d" % seed, made(60), made(8), tmp)
        roms = []
        for n in (8, 2):
            roms.append([os.path.join(tmp, "overlays%d.nds" % n)])
            with open(roms[-1][0], "wb") as f:
                f.write(cartridge(n))
        said = recompile(roms[0], os.path.join(tmp, "said"), 4)
        check("overlays: each is looked at again for what the others call in it", len(re.findall(r"^overlay \d+: 2 functions discovered again", said, re.M)), 8)
        program("overlays", *roms, tmp)
    print("cases: %d run, %d failed" % (len(RAN), len(BAD)))
    print("\n".join(BAD) if BAD else "the same C++ on any number of threads")
    return int(bool(BAD))


if __name__ == "__main__":
    sys.exit(main())
