"""Code recompiled for an older runtime does not pass for this one's: python3 tests/abi.py [--jobs N]

Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL). The number of the contract between the recompiled code and the
runtime (ndskit/runtime/arm.h) is the same in both recompilers and in the runtime; it was raised when what the code hands over
changed; and a game recompiled before, its sources or its objects kept, does not link, by the name of the symbol that is
not there, and is recompiled and built anew by the tools. And what the two builders tell the linker is the same."""
import argparse
import glob
import hashlib
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import buildid                                          # noqa: E402
import endings                                          # noqa: E402
import gpu_loads                                        # noqa: E402

# What the recompiled code hands over (arm.h's structures a table is made of, without comments and spaces), for each number.
# It fails here: raise the number in core/src/recompile.rs, ndskit/recomp/__main__.py and ndskit/runtime/core.cpp, then put the
# new sum here under it. (A field at the end with a value of its own is not enough: code made before compiles, and the runtime
# takes the value for what the code says. So it was with `saves`, contract 3.)
HANDED = {3: "93edb3df86e5e362"}
STRUCTS = ("ArmFuncEntry", "ArmSegment", "ArmRange", "ArmModule")


def text(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def handed(header):
    header = re.sub(r"//[^\n]*", "", header)
    found = [re.search(r"struct %s \{(.*?)\n?\};" % s, header, re.S).group(0) for s in STRUCTS]
    return hashlib.sha256("".join("".join(found).split()).encode()).hexdigest()[:16]


def put(path, t):
    with open(path, "w", encoding="utf-8") as f:
        f.write(t)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    a = ap.parse_args()
    check = gpu_loads.Checks()
    now = int(re.search(r"pub const ABI: u32 = (\d+);", text("core", "src", "recompile.rs")).group(1))
    check("the runtime's number", re.findall(r"nds_runtime_abi_(\d+) = (\d+);", text("ndskit", "runtime", "core.cpp")), [(str(now),) * 2])
    check("the Python recompiler's", set(re.findall(r"nds_runtime_abi_(\d+)", text("ndskit", "recomp", "__main__.py"))), {str(now)})
    header = text("ndskit", "runtime", "arm.h")
    check("what the code hands over, and the number raised with it", (now, handed(header)), (max(HANDED), HANDED[max(HANDED)]))
    check("... another field is seen", handed(header.replace("uint32_t nsaves = 0;", "uint32_t nsaves = 0; int more = 0;")) != handed(header), True)
    # (the calls the linker leads through the renderer: a builder without one of them links no game at all)
    wraps = sorted(re.findall(r"^\S.* __wrap_(\w+)\(", text("platform", "switch", "display_dk.cpp"), re.M))
    check("both builders lead the same calls through the renderer, all it has", (len(wraps) > 0, sorted(build.WRAPS),
          sorted(re.findall(r'"(\w+)"', re.search(r"const WRAPS.*?= \[(.*?)\];", text("crates", "nds-build", "src", "build.rs"), re.S).group(1)))), (True, wraps, wraps))
    with tempfile.TemporaryDirectory(prefix="nds-nx-abi-") as out:
        exe, rom = gpu_loads.played(out, "game", a.jobs, 0, None, endings.program(False))
        code, made = os.path.join(out, "game-code"), os.path.dirname(exe)
        modules = os.path.join(code, "modules.cpp")

        def again():
            p = subprocess.run(["ninja", "-C", made, "-k", "0", "-j", str(a.jobs)], capture_output=True, text=True)
            return p.returncode, p.stdout + p.stderr
        check("the code as it is made now", buildid.runtime_abi(code), now)
        check("... is this runtime's", buildid.contract(ROOT, code), None)
        kept = {f: open(f, encoding="utf-8").read() for f in glob.glob(os.path.join(code, "*.cpp"))}
        # as the recompiler of contract 2 left it: no `saves` in the tables, and its number
        tables = [f for f in kept if "extern const ArmModule module = {" in kept[f]]
        check("the tables there are", len(tables), 2)
        for f in tables:
            put(f, re.sub(r"(extern const ArmModule module = \{.*), (?:saves|nullptr), \d+\};", r"\1};", kept[f]))
            check("%s: made older" % os.path.basename(f), open(f, encoding="utf-8").read() != kept[f], True)
        put(modules, kept[modules].replace("nds_runtime_abi_%d" % now, "nds_runtime_abi_%d" % (now - 1)))
        before = os.path.getmtime(exe)
        status, said = again()
        check("older sources: they do not link", (status != 0, "nds_runtime_abi_%d" % (now - 1) in said), (True, True))
        check("... though each compiles: only the number tells", re.findall(r"error: .*", said.replace("error: ld returned", "")), [])
        check("... and no program is left that says it is one", not os.path.exists(exe) or os.path.getmtime(exe) == before, True)
        why = buildid.contract(ROOT, code) or ""
        check("... the builder says so first", ("contract %d," % (now - 1) in why, "has %d." % now in why), (True, True))
        # the objects of then, with the runtime of now: not one of them compiled again
        objects = [o for o in glob.glob(os.path.join(made, "**", "*.o"), recursive=True) if os.path.basename(o) == "modules.cpp.o"]
        check("the older objects are there", len(objects), 1)
        p = subprocess.run(["g++", *glob.glob(os.path.join(made, "**", "*.o"), recursive=True), "-lpthread", "-o", os.path.join(out, "old")], capture_output=True, text=True)
        check("older objects: they do not link", (p.returncode != 0, "nds_runtime_abi_%d" % (now - 1) in p.stderr), (True, True))
        put(modules, "extern const int none;\n")
        check("code with no number", "contract none" in (buildid.contract(ROOT, code) or ""), True)
        for f, t in kept.items():
            put(f, t)
        check("recompiled: it links again", again()[0], 0)
        # the recompiler in Python, which nothing is built with any more: what it makes is for this runtime too
        old = os.path.join(out, "python")
        p = subprocess.run([sys.executable, "-m", "ndskit.recomp", rom, "--out", old], cwd=ROOT, capture_output=True, text=True)
        check("the Python recompiler's code", (p.returncode, buildid.contract(ROOT, old)), (0, None))
    print("cases: %d run, %d failed" % (check.run, check.failed))
    return check.failed != 0


if __name__ == "__main__":
    sys.exit(main())
