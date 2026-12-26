"""Every form of every instruction, recompiled by the core and run: python tests/instructions.py [DIR]

Needs g++ and core/bin/nds-core (Linux or WSL). Two sets of programs, for each CPU:

    random    ndskit writes every form it can draw, and what each must leave (its own model of the CPUs says so)
    table     tests/instructions_table.py: the edge cases, with what the architecture says they leave, by hand.
              The model is held to the table first: where they differ, that is the failure

The core recompiles them; ndskit/runtime/selftest.cpp runs them, recompiled and interpreted, and compares registers,
flags and memory. A few cases are then expected wrong on purpose: each must fail, by its name and alone. The core's
decoder is compared with ndskit's (core/tests/compare.py), and DIR/forms.txt says of every instruction form whether
it ran in a call that was compared, is only in the generated code, or is in neither, and why. A form counts as run
only if its condition was met."""
import collections
import concurrent.futures
import copy
import glob
import os
import re
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
import build                                            # noqa: E402
import instructions_table as table                      # noqa: E402
from ndskit import arm, armemu                          # noqa: E402
from ndskit.recomp import selftest as st                # noqa: E402

CODE, DATA, SLOT = 0x02000000, 0x02200000, 128          # the table's program; its memory, SLOT bytes for each run
M32 = 0xFFFFFFFF
WAYS = (("recompiled", []), ("interpreted", ["--interp"]))
REGISTERS = ["r%d" % k for k in range(13)] + ["sp", "lr", "NZCVQ"]


# ---- the table made into programs and vectors -----------------------------------------------------------------------
def program(cases):
    """(the code, {case: (its key, its labels)}, the addresses to start converting from)."""
    code, where, entries = bytearray(), {}, []
    for c in cases:
        a = st.Asm(CODE + len(code))
        c.code(a)
        if c.thumb:                                     # (never reached where the program returns by itself)
            a.align(2)
            a.t_bx(14)
        else:
            a.align(4)
            a.bx(14)
        a.align(4, 0x46C0)
        code += a.assemble()
        where[c] = a.base | c.thumb, a.labels
        entries += [a.base | c.thumb] + [a.labels[name] | odd for name, odd in c.entries]
    return bytes(code), where, entries


def flags(text, was):
    """NZCVQ as a CPSR in system mode; `.` takes the flag from `was`."""
    return sum(int(w if t == "." else t) << 31 - k for k, (t, w) in enumerate(zip(text, was))) | 0x1F


def vectors(cpu, cases, code, where, ran=None):
    """(the lines selftest.cpp reads, what the model and the table disagree on). The lines have the table's
    answers. `ran` is filled with the instructions that ran."""
    slots = sum(len(c.starts) for c in cases)
    data = bytearray(b"\xEE" * (slots * SLOT))
    jobs, slot = [], 0
    for c in cases:
        key, labels = where[c]
        runs = []
        for start in c.starts:
            middle = slot * SLOT + SLOT // 2
            slot += 1

            def value(x):
                return (DATA + middle + x.off if isinstance(x, table.At) else labels[x.label] + x.plus if isinstance(x, table.Code) else x) & M32

            def put(to, what):
                for off, x in what.items():
                    b = x if isinstance(x, bytes) else struct.pack("<I", value(x))
                    assert -SLOT // 2 <= off and off + len(b) <= SLOT // 2
                    to[off + SLOT // 2:off + SLOT // 2 + len(b)] = b
            block = data[middle - SLOT // 2:middle + SLOT // 2]
            put(block, c.mem)
            data[middle - SLOT // 2:middle + SLOT // 2] = block
            put(block, c.mem_out)
            if cpu == 7:
                start = start[:4] + "0"
            before = [0xB0B0B0B0 + k * 0x01010101 & M32 for k in range(15)]
            before[14] = st.SENTINEL
            for r, x in c.regs.items():
                before[r] = value(x)
            after = list(before)
            for r, x in c.out.items():
                after[r] = value(x)
            runs.append((before + [flags(start, start)], after + [flags(c.flags, start)], middle - SLOT // 2, bytes(block)))
        jobs.append((c, key, runs))
    mem = st.new_memory(cpu, [(code, CODE), (bytes(data), DATA)])
    mem.code = [(CODE, CODE + len(code))]
    mem.ran = ran
    main_ram = mem.regions[0][2]
    at = DATA - 0x02000000
    wanted, wrong, lines = {}, [], []                   # wanted: the blocks the table has otherwise than the model
    for c, key, runs in jobs:
        lines.append("func %08X %s" % (key, c.name))
        for n, (before, after, block, there) in enumerate(runs):
            who = "ARM%d %s (%s), from flags %s: armemu" % (cpu, c.name, c.source, c.starts[n])
            mem.journal = []
            try:
                got = st.run(mem, cpu, key, before, {}, 1000)
            except (armemu.MemoryFault, armemu.Undefined, RuntimeError) as e:
                wrong.append((c.name, "%s: %s" % (who, e)))
                continue
            for k in range(16):
                if got[k] != after[k]:
                    show = (lambda v: format(v >> 27, "05b")) if k == 15 and not (got[k] ^ after[k]) & 0x07FFFFFF else "{:08X}".format
                    wrong.append((c.name, "%s leaves %s=%s, the table has %s" % (who, REGISTERS[k], show(got[k]), show(after[k]))))
            have = bytes(main_ram[at + block:at + block + SLOT])
            if have != there:
                off = next(k for k in range(SLOT) if have[k] != there[k])
                wrong.append((c.name, "%s leaves %02X at %+d in its memory, the table has %02X" % (who, have[off], off - SLOT // 2, there[off])))
                wanted[at + block] = there
            # a store anywhere else is no case's: the blocks are apart, and the stack is not used
            for buf, o, old in mem.journal:
                if buf is not main_ram or not at + block <= o < at + block + SLOT:
                    wrong.append((c.name, "%s writes outside its memory" % who))
            lines.append("v " + " ".join("%08X" % x for x in before + after))
        if c.mem or c.mem_out:
            sums = st.crcs(mem)
            if wanted:
                ram = bytearray(main_ram)
                for o, b in wanted.items():
                    ram[o:o + SLOT] = b
                sums[0] = zlib.crc32(ram)
            lines.append("mem " + " ".join("%08X" % x for x in sums))
    lines.append("func %08X the memory at the end" % jobs[-1][1])
    lines.append("mem " + " ".join("%08X" % x for x in (sums if wanted else st.crcs(mem))))
    return lines, wrong, bytes(data)


def write(out, name, cpu, lines, code_path, data):
    """The vectors file; the images it loads are beside it."""
    blob = os.path.join(out, name + "_data.bin")
    with open(blob, "wb") as f:
        f.write(data)
    path = os.path.join(out, name + ".txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(["cpu %d" % cpu, "image %08X %s" % (CODE, code_path), "image %08X %s" % (DATA, blob), "module TABLE%d" % cpu, *lines]) + "\n")
    return path


def make_table(out, cpu):
    """One CPU's table, in a process of its own: what it needs to be recompiled and run, and the wrong copies."""
    cases = [c for c in table.CASES if cpu in c.cpus]
    code, where, entries = program(cases)
    path = os.path.join(out, "table%d.bin" % cpu)
    with open(path, "wb") as f:
        f.write(code)
    ran = {}
    known = []                                          # apart, each by itself: one may stop the run
    for c in [c for c in cases if c.known]:
        lines, wrong, data = vectors(cpu, [c], code, where)
        known.append((c.name, c.known, wrong, write(out, "known%d-%s" % (cpu, c.name.replace("/", "-")), cpu, lines, path, data)))
    cases = [c for c in cases if not c.known]
    lines, wrong, data = vectors(cpu, cases, code, where, ran)
    wrong = [x for k in known for x in k[2]] + wrong
    txt = write(out, "table%d" % cpu, cpu, lines, path, data)
    owner, per_case = None, {}                          # which instructions of the ARMv5TE each case ran
    starts = sorted((where[c][0] & ~1, c) for c in cases if c.v5)
    for (pc, thumb), ins in sorted(ran.items()):
        owner = next((c for at, c in reversed(starts) if at <= pc), None)
        if owner and ins.op in V5_ONLY and pc - (where[owner][0] & ~1) < 64:
            per_case.setdefault(owner.name, []).append((pc, ins.raw, thumb))
    # wrong on purpose
    controls = []
    for name, cpus, spoil in CONTROLS:
        if cpu not in cpus:
            continue
        few = []
        for c in cases:                                 # (the cases of its kind are enough: they must stay right)
            if c.name.split("/")[0] == name.split("/")[0]:
                few.append(copy.copy(c))
                where[few[-1]] = where[c]
                if c.name == name:
                    spoil(few[-1])
        lines, bad, data = vectors(cpu, few, code, where)
        controls.append((name, write(out, "wrong%d-%s" % (cpu, name.replace("/", "-")), cpu, lines, path, data), sorted({n for n, _ in bad})))
    return {"txt": txt, "bin": path, "entries": entries, "wrong": wrong, "required": {c.name: len(c.starts) for c in cases},
            "v5": {c.name: per_case.get(c.name, []) for c in cases if c.v5}, "controls": controls, "known": known, "forms": {form(i) for i in ran.values()}}


def wrong_carry(c):
    c.flags = "010.."                                   # lsl by 32: C is bit 0 of the value, 1


def wrong_half(c):
    c.out = {0: 0x11000022}                             # what the ARM7 reads


def wrong_neighbour(c):
    c.mem_out = {0: b"\xD4\x00"}                        # the next byte must have stayed


CONTROLS = (("lsl-by-register/32", (9, 7), wrong_carry), ("ldrh/unaligned-1", (9,), wrong_half), ("strb/byte-0", (9, 7), wrong_neighbour))
V5_ONLY = {"pld", "qadd", "qsub", "qdadd", "qdsub", "clz", "blx", "ldrd", "strd"} | {
    op + x + y for op in ("smul", "smla", "smlal") for x in "bt" for y in "bt"} | {op + y for op in ("smulw", "smlaw") for y in "bt"}


def make_random(out, cpu):
    ran = {}
    st.write_optest(out, cpu, ran=ran)
    return {form(i) for i in ran.values()}


# ---- what ran ---------------------------------------------------------------------------------------------------------
def functions(lines):
    """[(name, how many vectors)] of a vectors file."""
    out = []
    for x in lines:
        if x.startswith("func "):
            out.append([x.split(None, 2)[2], 0])
        elif x.startswith("v "):
            out[-1][1] += 1
    return out


def missing(lines, required=None):
    """The functions with no vector; with `required` ({name: how many}), the cases that do not have theirs."""
    found = functions(lines)
    if required is None:
        return [name for name, n in found if not n]
    have = dict(found)
    return [name for name, n in required.items() if have.get(name, 0) != n]


def form(i):
    """An instruction's form: Insn::form of core/src/arm.rs, for ndskit's instructions."""
    data, load, store = i.op in arm.DATA_OPS, i.op in arm.LOADS, i.op in arm.STORES
    f = ["thumb" if i.thumb else "arm", i.op]
    f += ["cond"] * (i.cond != 14) + ["s"] * bool(i.s and i.op not in arm.COMPARES)
    if not load and not store:
        if i.imm is not None and data:
            f.append("imm-rot" if i.rot else "imm")
        elif i.rs is not None:
            f.append("by-reg")
        elif i.shift == "rrx":
            f.append("rrx")
        elif i.shift:
            f.append("shifted")
        elif i.rm is not None:
            f.append("reg")
    else:
        f.append("pc-rel" if i.rn == 15 else "reg-off" if i.rm is not None else "imm-off")
        f.append("post" if not i.pre else "pre-wb" if i.writeback else "pre")
        f += ["shifted"] * bool(i.shift) + ["down"] * (not i.add)
    if i.op in ("ldm", "stm"):
        f += [i.mode] + ["wb"] * bool(i.writeback) + ["user"] * bool(i.user) + ["base-in-list"] * (i.reglist >> i.rn & 1)
    f += ["to-pc"] * (i.writes_pc and not i.is_branch) + ["reads-pc"] * (15 in (i.rn, i.rm, i.rs) and not load)
    f += ["spsr"] * bool(i.spsr) + ["mask%d" % (i.mask or 0)] * (i.op == "msr") + ["reg"] * (i.is_branch and i.target is None)
    return " ".join(f)


def why_not(f):
    """Why no call that is compared has this form."""
    w = f.split()
    if w[1] in ("cdp", "ldc", "stc", "mcrr", "mrrc", "cdp2", "mcr2", "mrc2", "ldc2", "stc2"):
        return "a coprocessor instruction the DS has no use for (CP15 takes mcr and mrc)"
    if w[1] in ("swi", "bkpt"):
        return "an exception: the BIOS is tested by tests/roms.py"
    if "user" in w or "spsr" in w or w[1] == "msr" and "mask8" not in w:
        return "needs another mode than the tests' (the user bank, the SPSR, the CPSR's other fields)"
    if "to-pc" in w:
        return "writes pc: only the written control flow has such forms"
    if "reads-pc" in w or "pc-rel" in w:
        return "pc as an operand: never drawn where its value is implementation defined or the access leaves the test's memory"
    if w[1] in ("b", "bl", "blx", "bx", "bl_hi", "bl_lo", "blx_lo"):
        return "a branch: only the written control flow has such forms"
    if w[1] == "nop":
        return "msr that writes no field"
    return "not drawn, and no case of the table has it"


def report(out, every, compiled, ran):
    """DIR/forms.txt and its summary. The forms that ran and that the core did not compile: none, or `form` is wrong."""
    listed, every = set(every), sorted(set(every) | compiled)
    lines, why = [], collections.Counter()
    for f in every:
        state = "ran" if f in ran else "compiled, not run" if f in compiled else "neither"
        reason = "" if f in ran else why_not(f)
        why[reason] += f not in ran
        lines.append("%-18s %s%s" % (state, f, reason and ": " + reason))
    with open(os.path.join(out, "forms.txt"), "w", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print("forms: %d known (%d of them not listed by `nds-core forms`, which draws ARM words at random), %d in the generated code, "
          "%d ran in a call that was compared" % (len(every), len(set(every) - listed), len(compiled), len(ran & compiled)))
    for reason, n in why.most_common():
        if n:
            print("  %4d not run: %s" % (n, reason))
    return sorted(ran - compiled)


def undefined_on_arm7(core, v5):
    """The cases whose ARMv5TE instructions the core's decoder does not call undefined on the ARMv4T, or that ran none.
    Of a Thumb BLX, it is the second half that must be."""
    asked = [(name, "thumb 4 %X %X" % (pc + 2 * (raw > 0xFFFF), raw & 0xFFFF) if thumb else "arm 4 %X %X" % (pc, raw)) for name, xs in v5.items() for pc, raw, thumb in xs]
    said = subprocess.run([core, "decode"], input="".join(q + "\n" for _, q in asked), capture_output=True, text=True, check=True).stdout.splitlines()
    bad = ["%s: ran no instruction of the ARMv5TE alone" % name for name, xs in v5.items() if not xs]
    return bad + ["%s: `%s` is %s there" % (name, q, x.split()[0]) for (name, q), x in zip(asked, said, strict=True) if x.split()[0] != "undefined"]


def main():
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="nds-nx-instructions-")
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    made, code, objs = (os.path.join(out, x) for x in ("made", "core", "obj"))
    for d in (made, code, objs):
        os.makedirs(d, exist_ok=True)
    rt = os.path.join(ROOT, "ndskit", "runtime")
    n = dict.fromkeys(("run", "failed", "skipped", "incomplete"), 0)
    trouble = []

    def compiled(src):
        o = os.path.join(objs, os.path.basename(src)[:-4] + ".o")
        subprocess.run(["g++", "-std=c++20", "-O2" if src.startswith(rt) else "-O0", "-w", "-I" + rt, "-c", src, "-o", o], check=True)
        return o
    with concurrent.futures.ProcessPoolExecutor(4) as pool, concurrent.futures.ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as ex:
        # (the processes first: one started while threads run others would keep their pipes open)
        random, tables = ([pool.submit(f, made, cpu) for cpu in (9, 7)] for f in (make_random, make_table))
        decoders = ex.submit(subprocess.run, [sys.executable, os.path.join(ROOT, "core", "tests", "compare.py"), core], capture_output=True, text=True)
        ours = [ex.submit(compiled, os.path.join(rt, x + ".cpp")) for x in ("core", "interp", "selftest", "services_stub")]
        random, tables = ([f.result() for f in fs] for fs in (random, tables))
        what = []
        for cpu, t in zip("97", tables):
            path = os.path.join(made, "optest" + cpu)
            with open(path + ".txt") as f:
                keys = [x.split()[1] for x in f if x.startswith("func ")]
            what.append("OPTEST%s=%s.bin@%X:%s+%s" % (cpu, path, st.OPTEST_BASE, cpu, ",".join(keys)))
            what.append("TABLE%s=%s@%X:%s+%s" % (cpu, t["bin"], CODE, cpu, ",".join("%X" % e for e in t["entries"])))
        cover = os.path.join(code, "coverage.txt")
        subprocess.run([core, "recompile", *what, "--out", code, "--coverage", cover], check=True, stdout=subprocess.DEVNULL)
        with open(os.path.join(code, "report.txt")) as f:            # (it would be interpreted twice, and pass for recompiled)
            trouble += ["not recompiled: " + x for x in f.read().split("\n") if "left to the interpreter" in x]
        exe = os.path.join(out, "selftest")
        subprocess.run(["g++", *[f.result() for f in ours], *ex.map(compiled, glob.glob(os.path.join(code, "*.cpp"))), "-o", exe], check=True)

        def replay(path, way):
            return ex.submit(subprocess.run, [exe, *way, path], capture_output=True, text=True, errors="replace")
        runs, controls, known = [], [], []
        for cpu, t in zip("97", tables):
            for name, path, required in (("random", os.path.join(made, "optest%s.txt" % cpu), None), ("table", t["txt"], t["required"])):
                with open(path) as f:
                    lines = f.read().split("\n")
                empty = missing(lines, required)
                if required:
                    empty = [x for x in empty if x not in {w for w, _ in t["wrong"]}]        # (said already)
                else:                                   # rn - rn: always address 0, which is not memory on the ARM7
                    zero = [x for x in empty if re.search(r"\[(r\d+), -\1\]", x)]
                    empty = [x for x in empty if x not in zero]
                    n["skipped"] += len(zero)
                    trouble += [] if keys else ["ARM%s random: no function" % cpu]
                trouble += ["ARM%s %s: no vector for %s" % (cpu, name, x) for x in empty]
                expected = sum(k for _, k in functions(lines))
                runs += [("ARM%s %s, %s" % (cpu, name, way), expected, replay(path, option)) for way, option in WAYS]
            trouble += [x for _, x in t["wrong"]]
            known += [("ARM%s %s, %s" % (cpu, name, way), why.get(way), replay(path, option)) for name, why, _, path in t["known"] for way, option in WAYS]
            controls += [("ARM%s %s, %s" % (cpu, name, way), name, model, replay(path, option)) for name, path, model in t["controls"] for way, option in WAYS]
        for name, expected, r in runs:
            r = r.result()
            said = re.findall(r"(\d+) vectors, (\d+) failures", r.stdout)
            ran, failed = (int(said[0][0]), int(said[0][1])) if len(said) == 1 else (0, 0)
            n["run"] += ran
            n["failed"] += failed
            n["incomplete"] += expected - ran
            print("%s: %d of %d vectors, %d failed" % (name, ran, expected, failed))
            if not expected or ran != expected:         # (a part that ran nothing does not hide behind the others)
                trouble.append("%s: %d of %d vectors ran; %s" % (name, ran, expected, r.stderr.strip()[-300:] or "exit code %d" % r.returncode))
            trouble += ["%s: %s" % (name, x) for x in r.stdout.split("\n") if x.startswith("FAIL")][:20]
            if r.returncode and not failed:
                trouble.append("%s: exit code %d" % (name, r.returncode))
        for name, why, r in known:
            r = r.result()
            red = r.returncode != 0
            n["skipped" if why else "run"] += 1
            print("%s: %s" % (name, "a known difference: " + why if red and why else "failed" if red else "passes"))
            if red != bool(why):
                trouble.append("%s: %s" % (name, "it passes now: no longer a known difference" if why else (r.stdout + r.stderr)[-600:]))
            elif why and not (r.returncode == 1 and re.fullmatch(table.KNOWN_SAYS[why], (r.stdout + r.stderr).strip())):
                trouble.append("%s: wrong in another way than the known one: exit code %d, %s" % (name, r.returncode, (r.stdout + r.stderr)[-600:]))
        # wrong on purpose: that case fails, and no other
        for name, case, model, r in controls:
            n["run"] += 1
            red = sorted(set(re.findall(r"^FAIL \w+ (.*?)(?:, vector \d+:|: memory differs)", r.result().stdout, re.M)))
            print("wrong on purpose, %s: red in armemu's check: %s; in the run: %s" % (name, model, red))
            if red != [case] or model != [case]:
                trouble.append("%s, wrong on purpose: red are %s and %s" % (name, model, red))
    with open(tables[0]["txt"]) as f:
        lines = f.read().split("\n")
    k = lines.index(next(x for x in lines if x.endswith(" adds/carry-out")))
    gone = missing(lines[:k + 1] + lines[k + 2:], tables[0]["required"])
    n["run"] += 1
    print("a vector taken away: missing: %s" % gone)
    if gone != ["adds/carry-out"]:
        trouble.append("a vector of adds/carry-out taken away: the report says %s" % gone)
    v5 = undefined_on_arm7(core, tables[0]["v5"])
    n["run"] += len(tables[0]["v5"])
    print("the ARMv5TE's instructions on the ARM7: %d cases, %d not undefined" % (len(tables[0]["v5"]), len(v5)))
    trouble += ["on the ARM7, " + x for x in v5]
    r = decoders.result()
    print("the core's decoder and ndskit's: %s" % ((r.stdout + r.stderr).strip().split("\n")[-1]))
    n["run"] += 1
    if r.returncode or not re.search(r"^[1-9]\d* instructions, 0 differ$", r.stdout, re.M):
        trouble.append("core/tests/compare.py: " + (r.stdout + r.stderr)[-1500:])
    with open(cover) as f:
        there = {x.split(" ", 2)[2] for x in f.read().split("\n") if x.split(" ")[1:2] == ["form"]}
    every = [f for f in subprocess.run([core, "forms"], capture_output=True, text=True, check=True).stdout.split("\n") if f]
    strange = report(out, every, there, set().union(*random, *(t["forms"] for t in tables)))
    trouble += ["a form that ran, and is not in the generated code: %s" % f for f in strange]
    for name, cpus, why in table.SKIPPED:
        n["skipped"] += len(cpus)
        print("skipped, %s: %s: %s" % (" and ".join("ARM%d" % c for c in cpus), name, why))
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n["run"], max(n["failed"], len(trouble)), n["skipped"], n["incomplete"]))
    print("\n".join(trouble[:60]) if trouble else "table: %d cases on the ARM9, %d on the ARM7" % tuple(len(t["required"]) for t in tables))
    return bool(trouble)


if __name__ == "__main__":
    sys.exit(main())
