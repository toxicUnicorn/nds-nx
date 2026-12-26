"""Differential fuzzing of the CPUs: random programs, run three ways and compared.

    python tests/fuzz.py [--seeds 1-8] [--funcs 120] [--jobs N] [--out DIR] [--keep]

Needs g++ and core/bin/nds-core (Linux or WSL). For each seed and each CPU, a program of random functions
(10 to 500 instructions: arithmetic, flags, conditions, loads and stores of every width and alignment, blocks,
forward branches, loops, literal pools read at any offset, calls, ARM and Thumb) is run on random states by
ndskit's armemu (a model of its own, in Python), which records what each call leaves; the Rust core recompiles
the program, and the runtime runs the same calls recompiled and interpreted. Every register, the flags and the
memory must be armemu's. A seed is all it takes to make its program again: only failures are kept
(DIR/failures.txt), with the seed and the function.

    python tests/fuzz.py --minimise SEED:CPU:KEY [--funcs N]   the failing function made as small as it still fails,
                                                                kept in tests/regressions/ (its instructions)
    python tests/fuzz.py --regressions                          every case kept there, run again"""
import argparse
import json
import concurrent.futures
import os
import random
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import build                                            # noqa: E402
from ndskit import arm                                  # noqa: E402
from ndskit.recomp import selftest as st                # noqa: E402

BASE = 0x02000000
RT = os.path.join(ROOT, "ndskit", "runtime")
ARM_BASE, THUMB_BASE, COUNT = 11, 7, 12                 # registers the random code does not write
MOVING = 10                                             # a copy of ARM_BASE that loads and stores may move
THUMB_COUNT = 6


def writes(ins):
    """The registers an instruction writes."""
    out = set()
    for r in (ins.rd, ins.rd2):
        if r is not None and ins.op not in arm.COMPARES and ins.op not in arm.STORES and ins.op not in ("stm", "msr"):
            out.add(r)
    if ins.op in ("strd",):
        out.discard(ins.rd)
    if ins.writeback or (ins.op in arm.LOADS | arm.STORES and not ins.pre):
        out.add(ins.rn)
    if ins.op == "ldm":
        out |= {r for r in range(16) if ins.reglist >> r & 1}
    if ins.op == "ldrd" and ins.rd is not None:
        out |= {ins.rd, ins.rd + 1}
    if ins.op in ("swp", "swpb", "mrs", "clz", "mrc") and ins.rd is not None:
        out.add(ins.rd)
    return out


class Gen:
    def __init__(self, seed, cpu):
        self.rng = random.Random(seed * 1_000_003 + cpu)
        self.cpu, self.arch = cpu, 5 if cpu == 9 else 4
        self.a = st.Asm(BASE)
        self.funcs = []
        self.n = 0

    def lab(self, what):
        self.n += 1
        return "%s%d" % (what, self.n)

    # ---- ARM ------------------------------------------------------------------------------
    def arm_plain(self, keep):
        """A random instruction that touches no memory, nor the registers in keep."""
        classes = [0, 0, 0, 0, 3] + ([4] if self.arch >= 5 else []) + [5]
        while True:
            w = st._arm_word(self.rng, self.rng.choice(classes))
            ins = arm.decode_arm(w, self.a.pc, self.arch)
            if not st._safe_arm(ins, self.arch) or st._bases(ins) or ins.op in ("mcr", "mrc"):
                continue
            if writes(ins) & keep:
                continue
            return w

    def arm_memory(self, keep, base):
        """A load or store through `base`, which points into the blob: any width and offset. Half of them go through
        a copy of it (r10, set just before) with any indexing and writeback."""
        rng = self.rng
        moving = rng.random() < 0.5 and MOVING not in keep
        if moving:
            keep = keep | {MOVING}
        while True:
            k = rng.choice([1, 1, 3, 2])
            w = st._arm_word(rng, k)
            if moving:
                w = w & ~(0xF << 16) | MOVING << 16
            else:
                w = w & ~(0xF << 16) | base << 16
                w |= 1 << 24                              # pre-indexed
                w &= ~(1 << 21)                           # no writeback
            if w & 0x0E000010 == 0x06000000:              # a register offset: shifted by 4 at most
                w = w & ~(0x1F << 7) | rng.randrange(5) << 7
            ins = arm.decode_arm(w, self.a.pc, self.arch)
            if ins.op not in arm.LOADS | arm.STORES | {"ldm", "stm", "swp", "swpb"}:
                continue
            if ins.op in ("ldrt", "ldrbt", "strt", "strbt") or not st._safe_arm(ins, self.arch):
                continue
            rn = MOVING if moving else base
            if ins.rn != rn or (writes(ins) - ({rn} if moving else set())) & keep:
                continue
            if ins.rm is not None and ins.rm in (13, 15, base, MOVING):
                continue
            if ins.op in ("ldm", "stm") and (ins.user or ins.reglist >> 15 & 1):
                continue
            if ins.op in ("swp", "swpb") and ins.rm in keep | {base}:
                continue
            out = [0xE1A00000 | MOVING << 12 | base] if moving else []     # mov r10, r11
            if ins.rm is not None and ins.op not in ("swp", "swpb"):     # an index register: kept small
                out.append(0xE20000FF | ins.rm << 16 | ins.rm << 12)       # and rm, rm, #0xFF
            return out + [w]

    def arm_body(self, length, keep, loops=True):
        a, rng = self.a, self.rng
        end = self.lab("E")
        pending = []
        left = length
        while left > 0:
            r = rng.random()
            if r < 0.45:
                a.word(self.arm_plain(keep))
                left -= 1
            elif r < 0.7:
                for w in self.arm_memory(keep, ARM_BASE):
                    a.word(w)
                left -= 1
            elif r < 0.78:                                # a forward branch, maybe conditional
                to = self.lab("F")
                pending.append((to, rng.randint(1, 6)))
                a.b(to, cond=rng.randrange(15))
                left -= 1
            elif r < 0.86 and loops and COUNT not in keep:   # a loop of 1 to 5 turns
                top = self.lab("L")
                a.dp("mov", COUNT, 0, imm=rng.randint(1, 5))
                a.label(top)
                n = rng.randint(2, 8)
                for name, k in pending:                    # (no branch from outside into it)
                    a.label(name)
                pending = []
                self.arm_body(n, keep | {COUNT}, loops=False)
                a.dp("sub", COUNT, COUNT, imm=1, s=True)
                a.b(top, cond=1)
                left -= n + 3
            elif r < 0.93:                                 # a literal pool, read at any offset and width
                pool, over = self.lab("P"), self.lab("O")
                rd = rng.choice([x for x in range(11) if x not in keep])
                kind = rng.random()
                if kind < 0.5:
                    a.ldr_lit(rd, pool)
                else:
                    off = rng.randrange(0, 6)
                    op = rng.choice([(0, 0x00400000, 1), (0, 0, 4)] + ([(1, 0xB0, 2), (1, 0xD0, 1), (1, 0xF0, 2)]))
                    if op[0] == 0:                         # ldr / ldrb rd, [pc, #k]
                        a.word(lambda L, pc, rd=rd, off=off, b=op[1], pool=pool: 0xE59F0000 | b | rd << 12 | (L[pool] + off - pc - 8))
                    else:                                  # ldrh / ldrsb / ldrsh rd, [pc, #k]
                        def enc(L, pc, rd=rd, off=off, sh=op[1], pool=pool):
                            k = L[pool] + off - pc - 8
                            return 0xE1DF0000 | sh | rd << 12 | (k >> 4) << 8 | k & 15
                        a.word(enc)
                a.b(over)
                a.label(pool)
                for _ in range(3):
                    a.word(rng.getrandbits(32))
                a.label(over)
                left -= 2
            else:                                          # a call
                if self.arch >= 5 and rng.random() < 0.4:
                    a.blx_imm("THUMB_HELPER")
                else:
                    a.b("ARM_HELPER", link=True)
                left -= 1
            pending = [(name, k - 1) for name, k in pending]
            for name, k in [p for p in pending if p[1] <= 0]:
                a.label(name)
            pending = [p for p in pending if p[1] > 0]
        for name, _ in pending:
            a.label(name)
        a.label(end)

    def arm_func(self, length):
        a = self.a
        a.align(4)
        self.funcs.append((a.pc, "arm %d" % length, [ARM_BASE, 13], []))
        a.push([14])
        self.arm_body(length, {ARM_BASE, 13, 14, 15})
        a.pop([14])
        a.bx(14)

    # ---- Thumb ----------------------------------------------------------------------------
    def thumb_plain(self, keep):
        while True:
            h = self.rng.getrandbits(16)
            ins = arm.decode_thumb(h, 0, None, self.arch)
            if st._plain_thumb(ins) and not writes(ins) & keep:
                return h

    def thumb_memory(self, keep):
        while True:
            h = self.rng.getrandbits(16)
            top = h >> 11
            if top in (0x0C, 0x0D, 0x0E, 0x0F, 0x10, 0x11):     # ldr/str (b/h) rd, [rn, #imm]: rn is the base
                h = h & ~(7 << 3) | THUMB_BASE << 3
            elif top in (0x12, 0x13):                            # ldr/str rd, [sp, #imm]
                pass
            else:
                continue
            ins = arm.decode_thumb(h, 0, None, self.arch)
            if st._safe_thumb(ins) and not writes(ins) & keep:
                return h

    def thumb_body(self, length, keep, loops=True):
        a, rng = self.a, self.rng
        pending = []
        left = length
        while left > 0:
            r = rng.random()
            if r < 0.5:
                a.half(self.thumb_plain(keep))
                left -= 1
            elif r < 0.72:
                a.half(self.thumb_memory(keep))
                left -= 1
            elif r < 0.8:
                to = self.lab("F")
                pending.append((to, rng.randint(1, 6)))
                a.t_b(to, cond=rng.randrange(14) if rng.random() < 0.8 else None)
                left -= 1
            elif r < 0.87 and loops:
                top = self.lab("L")
                a.t_movi(THUMB_COUNT, rng.randint(1, 5))
                a.label(top)
                for name, _ in pending:
                    a.label(name)
                pending = []
                n = rng.randint(2, 8)
                self.thumb_body(n, keep | {THUMB_COUNT}, loops=False)
                a.t_subi(THUMB_COUNT, 1)
                a.t_b(top, cond=1)
                left -= n + 3
            elif r < 0.94:                                 # ldr rd, [pc, #k]: a pool after a branch
                pool, over = self.lab("P"), self.lab("O")
                rd = rng.choice([x for x in range(6) if x not in keep])
                a.t_ldr_lit(rd, pool)
                a.t_b(over)
                a.align(4, 0x46C0)
                a.label(pool)
                for _ in range(2):
                    a.word(rng.getrandbits(32))
                a.label(over)
                left -= 2
            else:
                a.t_bl("THUMB_HELPER") if self.arch < 5 or rng.random() < 0.6 else a.t_bl("ARM_HELPER", exchange=True)
                left -= 1
            pending = [(name, k - 1) for name, k in pending]
            for name, k in [p for p in pending if p[1] <= 0]:
                a.label(name)
            pending = [p for p in pending if p[1] > 0]
        for name, _ in pending:
            a.label(name)

    def thumb_func(self, length):
        a = self.a
        a.align(4)
        self.funcs.append((a.pc | 1, "thumb %d" % length, [THUMB_BASE, 13], []))
        a.t_push([], lr=True)
        self.thumb_body(length, {THUMB_BASE, 13, 14, 15})
        a.t_pop([3])
        a.t_mov_hi(14, 3)
        a.t_bx(14)

    def helpers(self):
        a = self.a
        a.align(4)
        a.label("ARM_HELPER")                              # r0 += r1; r1 ^= r0 ror 3; flags from it
        a.dp("add", 0, 0, rm=1)
        a.dp("eor", 1, 1, rm=0, shift="ror", amount=3, s=True)
        a.bx(14)
        a.label("THUMB_HELPER")
        a.half(0x1840)                                     # adds r0, r0, r1
        a.half(0x4048)                                     # eors r0, r1
        a.t_bx(14)

    def program(self, n):
        rng = self.rng
        self.helpers()
        for k in range(n):
            length = int(10 * (50 ** rng.random()))        # 10 to 500, short ones most often
            (self.thumb_func if rng.random() < 0.4 else self.arm_func)(length)
        return self.a.assemble(), self.funcs


def write(cpu, code, funcs, seed, out, tag):
    """The program, its blob and armemu's vectors for the functions (key, label, bases, small): (module, bin, keys,
    vectors, words, functions none of whose calls armemu could finish: nothing of them is compared)."""
    blob = st.optest_blob(seed)
    name = "FUZZ%d" % cpu
    path = os.path.join(out, "fuzz%s_%d.bin" % (tag, cpu))
    bpath = os.path.join(out, "blob%d.bin" % seed)
    for p, d in ((path, code), (bpath, blob)):
        with open(p, "wb") as f:
            f.write(d)
    rng = random.Random(seed)
    mem = st.new_memory(cpu, [(code, BASE), (blob, st.BLOB)])
    mem.code = [(BASE, BASE + len(code))]
    lines = ["# fuzz %s, ARM%d" % (tag, cpu), "cpu %d" % cpu, "image %08X %s" % (BASE, path),
             "image %08X %s" % (st.BLOB, bpath), "module %s" % name]
    vectors = silent = 0
    for key, label, bases, small in funcs:
        states = [st.rand_state(rng, bases, small, (st.BLOB, st.BLOB_SIZE)) for _ in range(6)]
        ls, k = st.record(mem, cpu, key, "%s (seed %d)" % (label, seed), states, {}, max_steps=60_000)
        lines += ls
        vectors += k
        silent += not k
    with open(os.path.join(out, "fuzz%s_%d.txt" % (tag, cpu)), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    return name, path, [k for k, _, _, _ in funcs], vectors, len(code) // 4, silent


def make(seed, cpu, n, out):
    """The random program of one seed and CPU, written (see write)."""
    code, funcs = Gen(seed, cpu).program(n)
    return write(cpu, code, funcs, seed, out, str(seed))


class Runner:
    """Builds the runtime once; then a program's module, recompiled and run both ways: the failures it shows."""

    def __init__(self, out, off=""):
        self.out, self.off = out, off
        os.makedirs(os.path.join(out, "obj"), exist_ok=True)
        self.core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
        with concurrent.futures.ThreadPoolExecutor(4) as ex:
            self.runtime = list(ex.map(lambda s: self.obj(os.path.join(RT, s + ".cpp"), "-O2"),
                                       ("core", "interp", "selftest", "services_stub")))

    def obj(self, src, opt, folder=None):
        o = os.path.join(folder or os.path.join(self.out, "obj"), os.path.basename(src)[:-4] + ".o")
        if not os.path.exists(o) or os.path.getmtime(o) < os.path.getmtime(src):
            subprocess.run(["g++", "-std=c++20", opt, "-w", "-I" + RT, "-c", src, "-o", o], check=True)
        return o

    def run(self, d, made):
        """made: [(cpu, write's answer)] -> (the failures, the calls compared: a number for each program and way)."""
        code = os.path.join(d, "code")
        subprocess.run([self.core, "recompile", *("%s=%s@%X:%d+%s" % (m[0], m[1], BASE, cpu, ",".join("%X" % k for k in m[2]))
                                                  for cpu, m in made), "--out", code, "--jobs", "2",
                        "--coverage", os.path.join(d, "coverage.txt"), *(["--off", self.off] if self.off else [])],
                       check=True, stdout=subprocess.DEVNULL)
        objs = [self.obj(os.path.join(code, f), "-O1", d) for f in sorted(os.listdir(code)) if f.endswith(".cpp")]
        exe = os.path.join(d, "selftest")
        subprocess.run(["g++", *objs, *self.runtime, "-o", exe], check=True)
        txts = [m[1][:-4] + ".txt" for _, m in made]
        fails, ran = [], []
        for way in ([], ["--interp"]):
            r = subprocess.run([exe, *way, *txts], capture_output=True, text=True)
            n = [int(n) for n in re.findall(r"^(?!total).* functions, (\d+) vectors", r.stdout, re.M)]
            ran += n + [0] * (len(txts) - len(n))
            before = len(fails)
            fails += ["%s %s" % ("interpreted" if way else "recompiled", x) for x in (r.stdout + r.stderr).splitlines()
                      if x.startswith(("FAIL", "ndskit:", "cannot", "no module", "the memory"))]
            if r.returncode not in (0, 1) or r.returncode and len(fails) == before:
                fails.append("%s: exit code %d" % ("interpreted" if way else "recompiled", r.returncode))
        return fails, ran


def seeds(text):
    out = []
    for part in text.split(","):
        lo, _, hi = part.partition("-")
        out += range(int(lo), int(hi or lo) + 1)
    return out


REGRESSIONS = os.path.join(ROOT, "tests", "regressions")
NOP = {False: (4, 0xE1A00000), True: (2, 0x46C0)}      # mov r0, r0; mov r8, r8


def removable(code, at, thumb, arch):
    """Whether the instruction at `at` (an offset) may be made a nop: not control flow, nor the stack's frame."""
    if thumb:
        ins = arm.decode_thumb(struct.unpack_from("<H", code, at)[0], BASE + at, None, arch)
    else:
        ins = arm.decode_arm(struct.unpack_from("<I", code, at)[0], BASE + at, arch)
    if ins.writes_pc or ins.is_call or ins.op in ("b", "bl_hi", "bl_lo", "blx_lo", "bx", "blx"):
        return False
    regs = {r for r in (ins.rd, ins.rn) if r is not None} | ({r for r in range(16) if ins.reglist >> r & 1} if ins.reglist else set())
    return not regs & {13, 14}


def minimise(spec, n, out):
    """The function SEED:CPU:KEY of a program, with as many of its instructions made nops as it still fails with."""
    seed, cpu, key = spec.split(":")
    seed, cpu, key = int(seed), int(cpu), int(key, 16)
    code, funcs = Gen(seed, cpu).program(n)
    code = bytearray(code)
    entries = sorted(f[0] & ~1 for f in funcs)
    func = next(f for f in funcs if f[0] == key)
    lo = (key & ~1) - BASE
    hi = next((e - BASE for e in entries if e > key & ~1), len(code))
    thumb, arch = bool(key & 1), 5 if cpu == 9 else 4
    step, nop = NOP[thumb]
    runner = Runner(out)
    tries = 0

    def fails(c):
        nonlocal tries
        tries += 1
        d = os.path.join(out, "try%d" % tries)
        os.makedirs(d, exist_ok=True)
        return runner.run(d, [(cpu, write(cpu, bytes(c), [func], seed, d, "m"))])[0]
    if not fails(code):
        sys.exit("%s: does not fail" % spec)
    left = [a for a in range(lo, hi, step) if removable(code, a, thumb, arch)]
    chunk = max(1, len(left) // 2)
    while chunk >= 1 and left:                          # (delta debugging: halves, quarters, ... one by one)
        k = 0
        while k < len(left):
            part = left[k:k + chunk]
            trial = bytearray(code)
            for a in part:
                trial[a:a + step] = nop.to_bytes(step, "little")
            if fails(trial):
                code, left = trial, left[:k] + left[k + chunk:]
            else:
                k += chunk
        if chunk == 1:
            break
        chunk //= 2
    kept = [a for a in range(lo, hi, step) if code[a:a + step] != nop.to_bytes(step, "little")]
    os.makedirs(REGRESSIONS, exist_ok=True)
    path = os.path.join(REGRESSIONS, "fuzz-%d-%d-%08X.json" % (seed, cpu, key))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"seed": seed, "cpu": cpu, "key": "%08X" % key, "label": func[1], "bases": func[2], "small": func[3],
                   "code": bytes(code[:hi]).hex(), "why": fails(code)[:3]}, f, indent=1)
    print("%s: %d instructions left of %d, %d tries -> %s" % (spec, len(kept), (hi - lo) // step, tries, path))


def regressions(out):
    """Every case in tests/regressions run again: each must pass now."""
    runner = Runner(out)
    bad = ran = 0
    for p in sorted(os.listdir(REGRESSIONS)) if os.path.isdir(REGRESSIONS) else []:
        if not p.startswith("fuzz-"):
            continue
        with open(os.path.join(REGRESSIONS, p), encoding="utf-8") as f:
            c = json.load(f)
        d = os.path.join(out, p[:-5])
        os.makedirs(d, exist_ok=True)
        func = (int(c["key"], 16), c["label"], c["bases"], c["small"])
        ran += 1
        fails, compared = runner.run(d, [(c["cpu"], write(c["cpu"], bytes.fromhex(c["code"]), [func], c["seed"], d, "r"))])
        fails = fails or ([] if all(compared) else ["no call of it could be compared"])
        bad += bool(fails)
        print("%-36s %s" % (p, "fails: " + fails[0] if fails else "passes"))
    print("cases: %d run, %d failed (kept cases)" % (ran, bad))
    print("%d kept cases in tests/regressions" % ran)
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default="1-4")
    ap.add_argument("--funcs", type=int, default=120, help="functions a program, for each CPU")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--minimise", metavar="SEED:CPU:KEY")
    ap.add_argument("--regressions", action="store_true")
    ap.add_argument("--off", default="", help="the core's optimisations off: fold,flags,calls,blocks or all")
    ap.add_argument("--out")
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-fuzz-"))
    if a.minimise:
        return minimise(a.minimise, a.funcs, out)
    if a.regressions:
        sys.exit(regressions(out) != 0)
    runner = Runner(out, a.off)

    def one(seed):
        d = os.path.join(out, "seed%d" % seed)
        os.makedirs(d, exist_ok=True)
        made = list(gen.map(make, (seed, seed), (9, 7), (a.funcs, a.funcs), (d, d)))   # (armemu: in processes of their own)
        return seed, sum(m[3] for m in made), sum(m[4] for m in made), *runner.run(d, list(zip((9, 7), made))), sum(m[5] for m in made)

    bad = ran = silent = 0
    gen = concurrent.futures.ProcessPoolExecutor(a.jobs)
    with gen, concurrent.futures.ThreadPoolExecutor(a.jobs) as ex, open(os.path.join(out, "failures.txt"), "a") as log:
        for done in concurrent.futures.as_completed([ex.submit(one, x) for x in seeds(a.seeds)]):
            seed, vectors, words, fails, compared, none = done.result()
            ran += sum(compared)
            if not all(compared):
                fails = fails + ["seed %d: a program, one way of running it: no call was compared (%s)" % (seed, compared)]
            silent += none
            print("seed %d: %d instructions, %d vectors, %d failures" % (seed, words, vectors, len(fails)), flush=True)
            for x in fails:
                print("  " + x)
                key = re.search(r"FAIL ([0-9A-F]{8}) .* \(seed \d+\)", x)
                cpu = 9 if "fuzz%d_9" % seed in x or "ARM9" in x else None
                log.write("seed %d: %s\n" % (seed, x))
                if key:
                    log.write("  to make it small: python tests/fuzz.py --minimise %d:%s:%s --funcs %d\n"
                              % (seed, cpu or "9|7", key[1], a.funcs))
            bad += len(fails)
    print("cases: %d run, %d failed, %d incomplete (calls, recompiled and interpreted; functions with no call to compare)" % (ran, bad, silent))
    print("%d failures (%s)" % (bad, out))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
