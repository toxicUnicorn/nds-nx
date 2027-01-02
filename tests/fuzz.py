"""Differential fuzzing of the CPUs: random programs, run three ways and compared.

    python tests/fuzz.py [--seeds 1-8] [--funcs 120] [--jobs N] [--out DIR] [--keep]

Needs g++ and core/bin/nds-core (Linux or WSL). For each seed and each CPU, a program of random functions
(10 to 500 instructions: arithmetic, flags, conditions, loads and stores of every width and alignment, blocks,
forward branches, loops, literal pools read at any offset, calls, ARM and Thumb) is run on random states by
ndskit's armemu (a model of its own, in Python), which records what each call leaves; the Rust core recompiles
the program, and the runtime runs the same calls recompiled and interpreted. Every register, the flags and the
memory must be armemu's. A seed is all it takes to make its program again: only failures are kept
(DIR/failures.txt), with the seed and the function.

    python tests/fuzz.py --off flags                            the core's optimisations off: fold, flags, calls, blocks, regs
    python tests/fuzz.py --blocks [--off X]                     each call block by block against the runtime's interpreter: a
                                                                fault is told with the first basic block that leaves another state
    python tests/fuzz.py --matrix short|all                     the same programs with none off, all, each by itself (7
                                                                ways), or every set of them (32): each way against armemu
    python tests/fuzz.py --minimise SEED:CPU:KEY [--funcs N] [--off X]
                                                                the failing function made as small as it still fails,
                                                                kept in tests/regressions/ (its instructions, and X)
    python tests/fuzz.py --minimise CASE.json                   the same of a case written as those kept are
    python tests/fuzz.py --regressions                          every case kept there, run again as it was kept"""
import argparse
import json
import concurrent.futures
import hashlib
import itertools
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
OFF = ("fold", "flags", "calls", "blocks", "regs")      # the core's optimisations (ir.rs, Opts)
WAYS = [",".join(x) for n in range(len(OFF) + 1) for x in itertools.combinations(OFF, n)]      # every set of them off
SHORT = [w for w in WAYS if w.count(",") in (0, len(OFF) - 1)]     # none, each by itself, all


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
                if w >> 5 & 3 == 3:                       # (ror and rrx would take the index out of all memory)
                    w &= ~(3 << 5)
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
                for name, k in pending:                    # (no branch from outside into it, nor past its count)
                    a.label(name)
                pending = []
                a.dp("mov", COUNT, 0, imm=rng.randint(1, 5))
                a.label(top)
                n = rng.randint(2, 8)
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
                for name, _ in pending:                    # (as in arm_body: the count is set whichever way it comes)
                    a.label(name)
                pending = []
                a.t_movi(THUMB_COUNT, rng.randint(1, 5))
                a.label(top)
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


def put(mem, at, data):
    """Memory written over from outside the program, through the repetitions of main RAM too."""
    for i, b in enumerate(data):
        mem.write(at + i, 1, b)
    mem.journal = []


def script(mem, cpu, key, label, calls, out, tag):
    """The vector lines of calls written down: {"r": "r0 ... r14 CPSR"} calls the function, {"at", "bytes"} writes over
    memory before the next. (the lines, what armemu leaves after each call: None where it could not finish)"""
    lines, left = [], []
    for k, c in enumerate(calls):
        if "at" in c:
            path = os.path.join(out, "%s_%d.bin" % (tag, k))
            with open(path, "wb") as f:
                f.write(bytes.fromhex(c["bytes"]))
            put(mem, int(c["at"], 16), bytes.fromhex(c["bytes"]))
            lines.append("image %s %s" % (c["at"], path))
        else:
            ls, n = st.record(mem, cpu, key, label, [[int(x, 16) for x in c["r"].split()]], {}, max_steps=60_000)
            lines += ls
            left.append([int(x, 16) for x in ls[1].split()[17:]] if n else None)
    return lines, left


def write_calls(cpu, code, func, calls, seed, out, tag):
    """As write, of one function and the calls written down for it. It may write over its own code."""
    blob, name = st.optest_blob(seed), "FUZZ%d" % cpu
    path, bpath = os.path.join(out, "fuzz%s_%d.bin" % (tag, cpu)), os.path.join(out, "blob%d.bin" % seed)
    for p, d in ((path, code), (bpath, blob)):
        with open(p, "wb") as f:
            f.write(d)
    lines, left = script(st.new_memory(cpu, [(code, BASE), (blob, st.BLOB)]), cpu, func[0], func[1], calls, out, "fuzz%s_%d" % (tag, cpu))
    with open(path[:-4] + ".txt", "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(["cpu %d" % cpu, "image %08X %s" % (BASE, path), "image %08X %s" % (st.BLOB, bpath), "module " + name, *lines]) + "\n")
    n = sum(x is not None for x in left)
    return name, path, [func[0]], n, len(code) // 4, int(not n)


def make(seed, cpu, n, out):
    """The random program of one seed and CPU, written (see write)."""
    code, funcs = Gen(seed, cpu).program(n)
    return write(cpu, code, funcs, seed, out, str(seed))


class Runner:
    """Builds the runtime once; then a program's module, recompiled and run both ways: the failures it shows."""

    def __init__(self, out, off="", blocks=False):
        self.out, self.off, self.blocks = out, off, blocks
        os.makedirs(os.path.join(out, "obj"), exist_ok=True)
        self.core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
        srcs = [os.path.join(RT, s + ".cpp") for s in ("core", "interp", "selftest", "services_stub")] + [os.path.join(ROOT, "tests", "services_changed.cpp")]
        with concurrent.futures.ThreadPoolExecutor(5) as ex:
            *self.runtime, stub, changed = ex.map(lambda s: self.obj(s, "-O2"), srcs)
        self.compared = 0                               # (blocks, with --blocks)
        self.changing = [*self.runtime, changed]        # (for code written over)
        self.runtime.append(stub)

    def obj(self, src, opt, folder=None):
        o = os.path.join(folder or os.path.join(self.out, "obj"), os.path.basename(src)[:-4] + ".o")
        if not os.path.exists(o) or os.path.getmtime(o) < os.path.getmtime(src):
            subprocess.run(["g++", "-std=c++20", opt, "-w", *["-DNDS_CHECKED"] * self.blocks, "-I" + RT, "-c", src, "-o", o], check=True)
        return o

    def recompile(self, code, made, off, plain=()):
        """The modules of `made` into the folder `code`; plain: functions (keys) built with no optimisation."""
        more = (["--off", off] if off else []) + ["--blocks"] * self.blocks
        if plain:
            more += ["--plain", code + "-plain.txt"]
            with open(code + "-plain.txt", "w") as f:
                f.write("\n".join("%X" % k for k in plain))
        subprocess.run([self.core, "recompile", *("%s=%s@%X:%d+%s" % (m[0], m[1], BASE, cpu, ",".join("%X" % k for k in m[2]))
                                                  for cpu, m in made), "--out", code, "--jobs", "2",
                        "--coverage", os.path.join(os.path.dirname(code), "coverage.txt"), *more],
                       check=True, stdout=subprocess.DEVNULL)

    def run(self, d, made, off=None, plain=(), interpreted=True, changing=False):
        """made: [(cpu, write's answer)] -> (the failures, the calls compared: a number for each program and way).
        off: the optimisations off (the runner's own if None); changing: the program's code is written over."""
        code = os.path.join(d, "code")
        self.recompile(code, made, self.off if off is None else off, plain)
        objs = [self.obj(os.path.join(code, f), "-O1", d) for f in sorted(os.listdir(code)) if f.endswith(".cpp")]
        exe = os.path.join(d, "selftest")
        subprocess.run(["g++", *objs, *(self.changing if changing else self.runtime), "-o", exe], check=True)
        txts = [m[1][:-4] + ".txt" for _, m in made]
        fails, ran = [], []
        native = ["--checked"] if self.blocks else []
        for way in (native, ["--interp"]) if interpreted else (native,):
            r = subprocess.run([exe, *way, *txts], capture_output=True, text=True)
            n = [int(n) for n in re.findall(r"^(?!total).* functions, (\d+) vectors", r.stdout, re.M)]
            ran += n + [0] * (len(txts) - len(n))
            before = len(fails)
            fails += ["%s %s" % ("interpreted" if "--interp" in way else "recompiled", x) for x in (r.stdout + r.stderr).splitlines()
                      if x.startswith(("FAIL", "[blocks]", "[check]", "ndskit:", "cannot", "no module", "the memory"))]
            if r.returncode not in (0, 1) or r.returncode and len(fails) == before:
                fails.append("%s: exit code %d" % ("interpreted" if "--interp" in way else "recompiled", r.returncode))
            self.compared += sum(int(n) for n in re.findall(r"^blocks: (\d+) compared", r.stdout, re.M))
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


def kind(fail):
    """What a failure is of, without the numbers: a smaller program must fail in the same way."""
    if "memory differs" in fail:
        return fail.split()[0] + " memory"
    if " FAIL " in fail:
        return fail.split()[0] + (" return" if "returned to" in fail else " registers")
    return re.sub(r"\b[0-9A-F]{6,8}\b|-?\d+", "#", fail)


def known_off(off):
    """The names given to --off, or an error: another word would be the core's typical run under a wrong name."""
    names = off.split(",") if off else []
    if [n for n in names if n not in (*OFF, "all")]:
        raise ValueError("off: %r is not among %s, all" % (off, ", ".join(OFF)))
    return off


VERSION = 2                                             # 1: no "version", no "off" (nothing was off), no "calls"


def case(path):
    """A kept case. What is not as it should be is an error, never a run of something else."""
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    if c.get("version", 1) not in (1, VERSION):
        raise ValueError("version %r: not one this program knows" % c["version"])
    if c.get("version", 1) == VERSION and "off" not in c:
        raise ValueError("it does not say what was off")
    if c["cpu"] not in (7, 9):
        raise ValueError("cpu %r" % c["cpu"])
    known_off(c.get("off", ""))
    c["bytes"] = bytes.fromhex(c["code"])
    c["func"] = (int(c["key"], 16), c["label"], c["bases"], c["small"])
    return c


def rerun(runner, c, d, off, code=None, plain=()):
    """A case (with other code: a smaller one tried) run with these optimisations off."""
    os.makedirs(d, exist_ok=True)
    code, calls = c["bytes"] if code is None else code, c.get("calls")
    made = write_calls(c["cpu"], code, c["func"], calls, c["seed"], d, "r") if calls else write(c["cpu"], code, [c["func"]], c["seed"], d, "r")
    return runner.run(d, [(c["cpu"], made)], off, plain, changing=bool(calls))


def minimise(spec, n, out, off=""):
    """The function SEED:CPU:KEY of a program (or a case's), with as many of its instructions made nops as it still
    fails with, in the same way."""
    if spec.endswith(".json"):
        c = case(spec)
        off = c.get("off", "")
        name = os.path.basename(spec)[:-5]
    else:
        seed, cpu, key = spec.split(":")
        seed, cpu, key = int(seed), int(cpu), int(key, 16)
        code, funcs = Gen(seed, cpu).program(n)
        func = next(f for f in funcs if f[0] == key)
        c = {"seed": seed, "cpu": cpu, "key": "%08X" % key, "label": func[1], "bases": func[2], "small": func[3], "bytes": code, "func": func,
             "end": next((e - BASE for e in sorted(f[0] & ~1 for f in funcs) if e > key & ~1), len(code))}
        name = "fuzz-%d-%d-%08X%s" % (seed, cpu, key, "-" + off.replace(",", "-") if off else "")
    code, cpu, key = bytearray(c["bytes"]), c["cpu"], c["func"][0]
    lo, hi = (key & ~1) - BASE, c.get("end", len(code))
    thumb, arch = bool(key & 1), 5 if cpu == 9 else 4
    step, nop = NOP[thumb]
    nop = nop.to_bytes(step, "little")
    runner = Runner(out)
    tries = 0

    def fails(code, off=off, plain=()):
        nonlocal tries
        tries += 1
        try:
            return rerun(runner, c, os.path.join(out, "try%d" % tries), off, bytes(code), plain)[0]
        except subprocess.CalledProcessError as e:      # (it does not build: that is another fault)
            return ["not built: %s" % os.path.basename(e.cmd[0])]
    first = fails(code)
    if not first:
        sys.exit("%s: does not fail%s" % (spec, " with --off " + off if off else ""))
    if first[0].startswith("not built"):
        sys.exit("%s: %s" % (spec, first[0]))
    why = kind(first[0])
    # (the pool's words are left alone: a literal made a nop would be another program)
    pools = {x for a in range(lo, hi, step) for x in literal(code, a, thumb, arch)}
    left = [a for a in range(lo, hi, step) if a not in pools and removable(code, a, thumb, arch) and code[a:a + step] != nop]
    before = len(left)
    chunk = max(1, len(left) // 2)
    while chunk >= 1 and left:                          # (delta debugging: halves, quarters, ... one by one)
        k = 0
        while k < len(left):
            part = left[k:k + chunk]
            trial = bytearray(code)
            for a in part:
                trial[a:a + step] = nop
            if why in [kind(x) for x in fails(trial)]:
                code, left = trial, left[:k] + left[k + chunk:]
            else:
                k += chunk
        if chunk == 1:
            break
        chunk //= 2
    ways = {w: bool(fails(code, w)) for w in WAYS}
    bad = [w or "nothing" for w in WAYS if ways[w]]
    plain = bool(fails(code, off, [key]))
    os.makedirs(REGRESSIONS, exist_ok=True)
    path = os.path.join(REGRESSIONS, name + ".json")
    kept = {"version": VERSION, **{k: c[k] for k in ("seed", "cpu", "key", "label", "bases", "small")}, "off": off,
            **({"about": c["about"]} if "about" in c else {}), **({"calls": c["calls"]} if "calls" in c else {}),
            "code": bytes(code[:hi]).hex(), "why": fails(code)[:3], "fails with off": bad, "fails alone built plain": plain}
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(kept, f, indent=1)
        f.write("\n")
    print("%s: %d of its %d instructions that could go are left, %d tries -> %s" % (spec, len(left), before, tries, path))
    print("fails (%s) with these off: %s" % (why, "; ".join(bad)))
    print("passes with these off: %s" % ("; ".join(w or "nothing" for w in WAYS if not ways[w]) or "none"))
    print("this function alone built with none (--plain): %s" % ("it still fails" if plain else "it passes"))
    print("again: python tests/fuzz.py --regressions")


def literal(code, at, thumb, arch):
    """The offsets of the words an instruction loads from its pool."""
    if thumb:
        ins = arm.decode_thumb(struct.unpack_from("<H", code, at)[0], BASE + at, None, arch)
    else:
        ins = arm.decode_arm(struct.unpack_from("<I", code, at)[0], BASE + at, arch)
    if ins.op in arm.LOADS and ins.rn == 15 and ins.target is not None:
        first = (ins.target & ~3) - BASE
        return range(first, first + 8, 2)
    return ()


def regressions(out):
    """Every case in tests/regressions run again, with what was off when it failed and with nothing off: each must pass
    now. One that cannot be read, or says something unknown, fails."""
    runner = Runner(out)
    bad = ran = 0
    for p in kept_cases():
        ran += 1
        fails = []
        try:
            c = case(os.path.join(REGRESSIONS, p))
            for off in sorted({c.get("off", ""), ""}, reverse=True):        # (its own first)
                found, compared = rerun(runner, c, os.path.join(out, p[:-5], off or "nothing"), off)
                found = found or ([] if all(compared) else ["no call of it could be compared"])
                fails += ["with %s off: %s" % (off or "nothing", x) for x in found]
        except (ValueError, KeyError, TypeError, AttributeError) as e:      # (json's own error is a ValueError)
            fails = ["not a case: %s %s" % (type(e).__name__, e)]
        except subprocess.CalledProcessError as e:
            fails = ["not built: %s" % os.path.basename(e.cmd[0])]
        bad += bool(fails)
        print("%-36s %s" % (p, "fails: " + fails[0] if fails else "passes"))
    print("cases: %d run, %d failed (kept cases)" % (ran, bad))
    print("%d kept cases in tests/regressions" % ran)
    return bad


def kept_cases():
    return [p for p in sorted(os.listdir(REGRESSIONS)) if p.startswith("fuzz-")] if os.path.isdir(REGRESSIONS) else []


# ---- the matrix: the same programs, each set of optimisations off ------------------------------------------
def sha(*paths):
    """SHA-256 of files, whatever folder they are in (a vectors file names its images by their paths)."""
    h = hashlib.sha256()
    for p in paths:
        with open(p, "rb") as f:
            h.update(f.read().replace(os.path.dirname(p).encode(), b"") if p.endswith(".txt") else f.read())
    return h.hexdigest()


def matrix_faults(rows, wanted, ways):
    """What makes a matrix no proof, whatever its runs said. rows: {(seed, cpu, way): {"input", "code": SHA-256, "vectors",
    "want": calls}}; wanted: its (seed, cpu)."""
    out = [] if wanted and len(ways) > 1 else ["nothing to compare"]
    for seed, cpu in wanted:
        have = {w: rows.get((seed, cpu, w)) for w in ways}
        me = "seed %d, ARM%d" % (seed, cpu)
        out += ["%s: %s off was not run" % (me, w or "nothing") for w in ways if not have[w]]
        out += ["%s: %d calls of %d with %s off" % (me, r["vectors"], r["want"], w or "nothing") for w, r in have.items()
                if r and (not r["vectors"] or r["vectors"] != r["want"])]
        rows_ = [(w, r) for w, r in have.items() if r]
        if len({r["input"] for _, r in rows_}) > 1:
            out.append(me + ": not every way had the same program and vectors")
        same = {}
        for w, r in rows_:
            # (then one of them was not off, or acts nowhere here; "regs" is the ARM9's alone: cpp.rs, Opts)
            first = same.setdefault(r["code"], w)
            if first != w and not (cpu == 7 and set(first.split(",")) ^ set(w.split(",")) <= {"regs", ""}):
                out.append("%s: the same code with %s off as with %s" % (me, w or "nothing", same[r["code"]] or "nothing"))
    return out


def matrix(which, text, funcs, jobs, out):
    ways, wanted = SHORT if which == "short" else WAYS, [(s, cpu) for s in seeds(text) for cpu in (9, 7)]
    runner, rows, bad = Runner(out), {}, 0
    with concurrent.futures.ProcessPoolExecutor(jobs) as gen:
        folders = {s: os.path.join(out, "seed%d" % s) for s in seeds(text)}
        for d in folders.values():
            os.makedirs(d, exist_ok=True)
        made = dict(zip(wanted, gen.map(make, *zip(*((s, cpu, funcs, folders[s]) for s, cpu in wanted)))))

    def one(job):
        (seed, cpu), way = job
        m = made[seed, cpu]
        d = os.path.join(folders[seed], "arm%d-%s" % (cpu, way or "nothing"))
        os.makedirs(d, exist_ok=True)
        given = sha(m[1], m[1][:-4] + ".txt")
        fails, ran = runner.run(d, [(cpu, m)], way, interpreted=not way)
        code = os.path.join(d, "code")
        text = sha(*(os.path.join(code, f) for f in sorted(os.listdir(code)) if re.fullmatch(r"p_fuzz\d_\d+\.cpp", f)))
        return seed, cpu, way, fails, {"input": given, "code": text, "vectors": ran[0], "want": m[3], "all": sum(ran)}
    print("%-5s %-5s %-24s %9s %8s %8s  %s" % ("seed", "CPU", "off", "functions", "vectors", "failures", "SHA-256 of the program and vectors, of its C++"))
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex, open(os.path.join(out, "failures.txt"), "a") as log:
        for seed, cpu, way, fails, row in ex.map(one, itertools.product(wanted, ways)):
            rows[seed, cpu, way] = row
            print("%-5d ARM%-2d %-24s %9d %8d %8d  %s %s" % (seed, cpu, way or "nothing", funcs, row["vectors"], len(fails), row["input"][:16], row["code"][:16]), flush=True)
            bad += len(fails)
            for x in fails:
                again = "python tests/fuzz.py --seeds %d --funcs %d%s" % (seed, funcs, " --off " + way if way else "")
                print("  %s\n    again: %s" % (x, again))
                log.write("seed %d, %s off: %s\n  again: %s\n" % (seed, way or "nothing", x, again))
                log.write(to_minimise(x, seed, cpu, funcs, way))
    wrong = matrix_faults(rows, wanted, ways)
    for x in wrong:
        print("  " + x)
    print("cases: %d run, %d failed, %d incomplete (calls; functions with no call to compare)"
          % (sum(r["all"] for r in rows.values()), bad + len(wrong), sum(m[5] for m in made.values())))
    print("%d programs, %d ways each: %d failures (%s)" % (len(wanted), len(ways), bad + len(wrong), out))
    return bad + len(wrong)


def to_minimise(fail, seed, cpu, funcs, off):
    key = re.search(r"FAIL ([0-9A-F]{8}) .* \(seed \d+\)", fail)
    return key and "  to make it small: python tests/fuzz.py --minimise %d:%s:%s --funcs %d%s\n" % (seed, cpu, key[1], funcs, " --off " + off if off else "") or ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default="1-4")
    ap.add_argument("--funcs", type=int, default=120, help="functions a program, for each CPU")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--minimise", metavar="SEED:CPU:KEY")
    ap.add_argument("--regressions", action="store_true")
    ap.add_argument("--off", default="", help="the core's optimisations off: fold,flags,calls,blocks,regs or all")
    ap.add_argument("--blocks", action="store_true", help="every call also compared with the interpreter, basic block by basic block")
    ap.add_argument("--matrix", choices=("short", "all"))
    ap.add_argument("--out")
    a = ap.parse_args()
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-fuzz-"))
    try:
        known_off(a.off)
    except ValueError as e:
        ap.error(str(e))
    if a.minimise:
        return minimise(a.minimise, a.funcs, out, a.off)
    if a.regressions:
        bad = regressions(out)
        sys.exit("no case is kept: there were some" if not kept_cases() else bad != 0)
    if a.matrix:
        sys.exit(matrix(a.matrix, a.seeds, a.funcs, a.jobs, out) != 0)
    runner = Runner(out, a.off, a.blocks)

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
                cpu = 9 if "fuzz%d_9" % seed in x or "ARM9" in x else None
                log.write("seed %d: %s\n" % (seed, x))
                log.write(to_minimise(x, seed, cpu or "9|7", a.funcs, a.off))
            bad += len(fails)
    print("cases: %d run, %d failed, %d incomplete (calls, recompiled and interpreted; functions with no call to compare)" % (ran, bad, silent))
    if a.blocks:
        print("%d basic blocks compared with the interpreter" % runner.compared)
        bad += not runner.compared
    print("%d failures (%s)" % (bad, out))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
