"""The comparison block by block (nds-core --blocks, arm_block in the runtime) names the basic block a fault is in.

    python tests/blocks.py [--each 6] [--out DIR]

Random programs (tests/fuzz.py's) are converted with --blocks. As they are, nothing may be said. Then one statement of the
generated C++ is spoilt at a time, of four kinds: a flag, a register, the address of a store, a branch's condition; what is
said first must name the block that statement is in. A fault that changes nothing (the value is not used, or the calls do
not come there) is not counted; of each kind and CPU there must be some that are.
Then a synthetic cartridge, spoilt the same way: the call kept as it differed is run again alone and says the same.
Needs g++ and core/bin/nds-core (Linux or WSL)."""
import argparse
import concurrent.futures
import glob
import os
import random
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
import fuzz                                             # noqa: E402
import roms                                             # noqa: E402
import runenv                                           # noqa: E402

START = re.compile(r"arm_block\(b_, here \| \(\d+\), 0x([0-9A-F]{8})u")
# (what is spoilt, and how: the ARM9's registers are variables of the function's own, the ARM7's are in ArmContext)
KINDS = {"flag": (r"\b(c\.|f)z = r == 0;", lambda m: m[0].replace("==", "!=")),
         "register": (r"^(    (?:r\d+|c\.r\[\d+\]) = )([^;{}]+);$", lambda m: "%s(%s) ^ 1u;" % (m[1], m[2])),
         "address": (r"\b(st32|st16|st8)\(((?:[^(),]|\([^()]*\))+), ", lambda m: "%s((%s) ^ 4u, " % (m[1], m[2])),
         "branch": (r"^(    if \()(.*)(\) \{ goto L_[0-9A-F]{8}; \})$", lambda m: "%s!(%s)%s" % (m[1], m[2], m[3]))}


def places(path):
    """{kind: [(line, its block)]} of a file of generated code."""
    out, block = {k: [] for k in KINDS}, None
    with open(path, encoding="utf-8") as f:
        for n, ln in enumerate(f.read().split("\n")):
            m = START.search(ln)
            if m:
                block = m[1]
            elif ln.startswith("void "):
                block = None
            elif block:
                for kind, (rx, _) in KINDS.items():
                    if re.search(rx, ln):
                        out[kind].append((n, block))
    return out


def spoilt(path, n, kind, to):
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    rx, how = KINDS[kind]
    lines[n] = re.sub(rx, how, lines[n], count=1)
    os.makedirs(os.path.dirname(to), exist_ok=True)
    with open(to, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return lines[n].strip()


def named(said):
    """The block the first line of a comparison names, or None."""
    for x in said.splitlines():
        m = re.search(r"^\[blocks\].*?: block ([0-9A-F]{8}) |^\[check\].* after block ([0-9A-F]{8})$", x)
        if m:
            return m[1] or m[2]
        if x.startswith("[check]"):
            return "none"
    return None


def programs(out, each, pool):
    runner = fuzz.Runner(out, blocks=True)
    d = os.path.join(out, "right")
    os.makedirs(d, exist_ok=True)
    made = [(cpu, fuzz.make(5, cpu, 30, d)) for cpu in (9, 7)]
    fails, _ = runner.run(d, made, interpreted=False)
    bad = ["as they are: " + x for x in fails]
    print("as they are: %d blocks compared, %d differ" % (runner.compared, len(fails)))
    if not runner.compared:
        bad.append("no block was compared")
    code = os.path.join(d, "code")
    objs = {f: os.path.join(d, f[:-4] + ".o") for f in os.listdir(code) if f.endswith(".cpp")}
    todo = []
    for f in sorted(objs):
        cpu = next((c for c, m in made if f.startswith("p_%s_" % m[0].lower()) and "table" not in f), None)
        if cpu:
            for kind, at in places(os.path.join(code, f)).items():
                todo += [(cpu, kind, f, n, block) for n, block in random.Random(1).sample(at, min(len(at), 3 * each))]

    def one(job):
        cpu, kind, f, n, block = job
        here = os.path.join(out, "%s-%s-%d" % (f[:-4], kind, n))
        text = spoilt(os.path.join(code, f), n, kind, os.path.join(here, f))
        subprocess.run(["g++", "-std=c++20", "-O0", "-w", "-DNDS_CHECKED", "-I" + fuzz.RT, "-I" + code, "-c", os.path.join(here, f), "-o", os.path.join(here, "x.o")], check=True)
        exe = os.path.join(here, "selftest")
        subprocess.run(["g++", *(o for g, o in objs.items() if g != f), os.path.join(here, "x.o"), *runner.runtime, "-o", exe], check=True)
        txt = next(m[1][:-4] + ".txt" for c, m in made if c == cpu)
        r = subprocess.run([exe, "--checked", txt], capture_output=True, text=True, timeout=120)
        got = named(r.stderr)
        if got is None and r.returncode:                # (a crash, or a wrong result that no comparison told)
            got = "nothing (exit code %d)" % r.returncode
        return cpu, kind, block, got, text, r.stderr.splitlines()[:1]
    seen = {(cpu, k): [0, 0] for cpu in (9, 7) for k in KINDS}
    for cpu, kind, block, got, text, said in pool.map(one, todo):
        seen[cpu, kind][got is not None] += 1
        if got not in (None, block):
            bad.append("ARM%d, %s: in block %s, and %s is named: %s %s" % (cpu, kind, block, got, text, said))
    for (cpu, kind), (none, n) in seen.items():
        print("ARM%d, %-8s: %d faults seen, each in its block; %d change nothing" % (cpu, kind, n, none))
        if n < min(each, 3):
            bad.append("ARM%d, %s: only %d faults seen" % (cpu, kind, n))
    return sum(sum(v) for v in seen.values()), bad


def again(out, pool):
    """A cartridge played with a fault in it: the call kept says the same when it is run alone."""
    d, name = os.path.join(out, "cartridge"), "long_branch"
    os.makedirs(d, exist_ok=True)
    rom, code = os.path.join(d, name + ".nds"), os.path.join(d, "code")
    with open(rom, "wb") as f:
        f.write(roms.cartridge(name, *roms.TESTS[name]()[:2]))
    subprocess.run([roms.build.core(), "recompile", rom, "--out", code, "--blocks"], check=True, stdout=subprocess.DEVNULL)
    flags = ["-std=c++20", "-w", "-DNDS_CHECKED", "-DNDS_NO_DEBUG", "-I" + roms.RT, "-I" + code]
    srcs = [os.path.join(roms.RT, s + ".cpp") for s in roms.RUNTIME] + [os.path.join(roms.HOST, x) for x in ("host.cpp", "coro_x64.cpp")]

    def obj(src):
        o = os.path.join(d, os.path.basename(src)[:-4] + ".o")
        subprocess.run(["g++", "-O1", *flags, "-c", src, "-o", o], check=True)
        return o
    runtime = list(pool.map(obj, srcs))
    mine = {p: obj(p) for p in sorted(glob.glob(os.path.join(code, "*.cpp")))}
    for path in mine:
        if "arm9" not in path or "table" in path:
            continue
        for n, block in places(path)["register"]:
            other = os.path.join(d, "spoilt", "x%d.cpp" % n)
            spoilt(path, n, "register", other)
            exe = os.path.join(d, "headless%d" % n)
            subprocess.run(["g++", *runtime, *(o for p, o in mine.items() if p != path), obj(other), "-lpthread", "-o", exe], check=True)
            run = os.path.join(d, "run%d" % n)
            os.makedirs(run)
            try:
                r = subprocess.run([exe, rom, "20"], capture_output=True, text=True, timeout=60, env=runenv.clean(NDS_OUT=run, NDS_CHECK="1"))
            except subprocess.TimeoutExpired:
                continue
            kept = sorted(glob.glob(os.path.join(run, "case-*.bin")))
            lines = [x for x in r.stderr.splitlines() if x.startswith(("[blocks]", "[check] ARM"))]
            if not kept or not lines:
                continue                                # (one that changes nothing)
            p = subprocess.run([exe, rom, "0"], capture_output=True, text=True, timeout=60, env=runenv.clean(NDS_OUT=run, NDS_REPLAY=kept[0]))
            same = [x for x in p.stderr.splitlines() if x.startswith(("[blocks]", "[check] ARM"))]
            tail = [re.sub(r", call \d+", "", x) for x in lines], [re.sub(r", call \d+", "", x) for x in same]
            ok = named(r.stderr) == named(p.stderr) == block and p.returncode == 3 and tail[1][:1] and tail[1][0] in tail[0]
            print("a call kept, run alone: %s" % (same[:1] or "nothing said"))
            return [] if ok else ["a call kept: in block %s; played %s, alone %s (exit code %d)" % (block, lines[:2], same[:2], p.returncode)]
    return ["a cartridge: no fault in it was seen"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--each", type=int, default=4)
    ap.add_argument("--out")
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-blocks-"))
    with concurrent.futures.ThreadPoolExecutor(max(2, (os.cpu_count() or 4) // 2)) as pool:
        ran, bad = programs(out, a.each, pool)
        bad += again(out, pool)
    for x in bad:
        print("FAILED: " + x[:600])
    print("cases: %d run, %d failed" % (ran + 2, len(bad)))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
