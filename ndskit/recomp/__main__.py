"""Recompile a DS cartridge's programs (or flat ARM images) to C++, one module per program.

    python -m ndskit.recomp GAME.nds --out build/recomp [--cpu 9,7] [--per-file 8000]
                            [--no-comments] [--optest] [--copy CPU:DEST=SRC:LEN ...]
    python -m ndskit.recomp --image NAME=FILE@BASE:CPU[+SEED,...] ... --out DIR

Each program is discovered (recomp/discover.py) where it runs, in segments
(the main block and each autoload at its destination), and emitted into its
own namespace, p_<name> (p_arm9, p_arm7). The runtime activates, for each
CPU, the module whose segments it finds in memory (arm_identify, by each
segment's crc32). --copy adds a block the program copies elsewhere at run
time and runs there (code moved to the ITCM for speed): the bytes at SRC,
LEN long, as a segment at DEST, discovered from DEST; the runtime names
such a block when it meets a call into one.

A program with overlays (unless --no-overlays) gets one more module per
overlay, p_<name>_ov<id>: each overlay is discovered with the program, loaded
at its address; the overlay's module holds its own functions and calls the
program's directly, and the program's module holds every function of its
own that some overlay's run found. Calls into an overlay's load area go
through the runtime, which looks them up among the overlays' modules: the
function whose bytes are in memory as built runs (the module lists each
function's extent, its code and literal pools, with its crc32); a function
the emitter cannot take (bytes that are no code as they lie: encrypted) and
code no module holds are left to the runtime's interpreter. Writes, into --out:

    p_<name>_funcs.h        prototypes and the module descriptor
    p_<name>_NNN.cpp        the functions, split by instruction count
    p_<name>_table.cpp      the module: segments with their crc32, entries,
                            the landings (returns to a context save's callers)
    modules.cpp             every module of the build (g_arm_modules)
    CMakeLists.txt          the library `recomp`, the runtime, the self-test,
                            ndsrun (the machine, headless)
    report.txt              per module: functions, the transfers through
                            registers by how they were resolved, targets
                            that are not entries

--optest adds ndskit's own instruction test (recomp/selftest.py): synthetic
programs with every instruction form, for each CPU, as modules OPTEST9 and
OPTEST7, and their vectors in --out/selftest/.
"""
import argparse
import concurrent.futures
import gc
import multiprocessing
import os
import pickle
import struct
import tempfile
import time
import zlib

from . import discover
from . import emit as E

RUNTIME = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "runtime"))


class Out:
    """A generated file, written only if its content changed: a rebuild after
    a small change recompiles only what it touched."""

    def __init__(self, path):
        self.path, self.parts = path, []

    def write(self, s):
        self.parts.append(s)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        text = "".join(self.parts)
        try:
            with open(self.path, encoding="utf-8", newline="") as f:
                if f.read() == text:
                    return
        except OSError:
            pass
        with open(self.path, "w", encoding="utf-8", newline="") as f:
            f.write(text)


def parse_image(spec):
    """NAME=FILE@BASE:CPU[+SEED,...] -> (name, path, base, cpu, seeds); odd seeds are Thumb."""
    name, _, rest = spec.partition("=")
    path, _, where = rest.rpartition("@")
    where, _, seeds = where.partition("+")
    base, _, cpu = where.partition(":")
    return name, path, int(base, 16), int(cpu or 9), [int(s, 16) for s in seeds.split(",") if s]


def parse_copy(spec):
    """CPU:DEST=SRC:LEN (hex) -> (cpu, dest, src, len)."""
    cpu, _, rest = spec.partition(":")
    dest, _, rest = rest.partition("=")
    src, _, n = rest.partition(":")
    return int(cpu), int(dest, 16), int(src, 16), int(n, 16)


def copy_segment(segs, dest, src, n):
    """A block of a program that it copies elsewhere at run time (code made
    to run from the ITCM, say), as a segment at its destination."""
    for s in segs:
        if s.base <= src and src + n <= s.end:
            return discover.Segment(dest, s.data[src - s.base:src - s.base + n], "copy")
    raise SystemExit("--copy: %08X-%08X is not inside one segment of the program" % (src, src + n))


def loaded_segment(rom, cpu):
    """A program stored compressed (it decompresses itself in its crt0), as the
    cartridge loads it: what memory holds at the boot, where the runtime looks
    for the program's module. None when the program is stored plain."""
    code = rom.arm9 if cpu == 9 else rom.arm7
    if code.data == code.plain:
        return None
    return discover.Segment(code.ram, code.data, "loaded")


def volatile_literals(prog):
    """Literal-pool slots that some literal points at: data the code may
    write, so their loads read memory instead of folding the constant."""
    pools, values = {}, set()
    mem = prog.mem
    for f in prog.funcs.values():
        for target, size, v in f.literals(mem):
            pools[target] = size
            if v is not None:
                values.add(v)
    out = set()
    for v in values:
        for t in (v, v & ~1, v & ~3):
            if t in pools and t <= v < t + pools[t]:
                out.add(t)
    return out


class Slim:
    """What a module is generated from: of an overlay's run (the whole program's
    functions with it), its own functions and the little they need of the rest."""

    def __init__(self, prog, lo, hi):
        self.funcs = {e: f for e, f in prog.funcs.items() if lo <= e < hi}
        code = {a for f in self.funcs.values() for a in f.code}
        self.switches = {a: t for a, t in prog.switches.items() if a in code}
        self.landings = {e: r for e, r in prog.landings.items() if e in self.funcs}
        self.returns_twice = prog.returns_twice
        self.volatile = volatile_literals(prog)
        self.mem = None                      # given back by who takes it: it is not sent


class Module:
    """A program's (or one overlay's) functions to C++.

    `overlay`: (id, segment) when the module is one overlay of the program: its
    discovery runs over every segment with the overlay loaded, but only the
    functions inside the overlay's segment are emitted; `ext` (namespace, keys)
    names the program's module, whose entries it calls directly. `prog` may be
    given, already discovered (a Program or a Slim).

    The work is in three parts, so that generate() can spread it over the cores:
    plan (which functions go in which file), emit_file, finish (the header and the table)."""

    def __init__(self, name, segs, cpu, seeds, overlay=None, ext=None, prog=None, loaded=None):
        self.name, self.segs, self.cpu = name, segs, cpu
        self.loaded = loaded                 # the program as loaded, when it decompresses itself
        self.ns = "p_" + name.lower()
        self.overlay, self.ext = overlay, ext
        if prog is None:
            mem = discover.Memory(segs, arch=5 if cpu == 9 else 4)
            prog = discover.Program(mem, seeds).run()
        self.prog = prog
        own = prog.funcs
        if overlay is not None:
            seg = overlay[1]
            own = {e: f for e, f in prog.funcs.items() if seg.base <= e < seg.end}
        self.own = own
        self.entries = {e | int(f.thumb): f.thumb for e, f in own.items()}
        self.index = {k: i for i, k in enumerate(sorted(self.entries))}     # each function's place in the table
        self.names = {}
        if ext is not None:
            ens, keys = ext
            for k in keys:
                if k not in self.entries:
                    self.entries[k] = bool(k & 1)
                    self.names[k] = "%s::%s" % (ens, E.fname(k & ~1, k & 1))
        self.volatile_set = prog.volatile if isinstance(prog, Slim) else volatile_literals(prog)
        self.volatile = len(self.volatile_set)
        self.files, self.sites, self.unknown, self.interpreted = [], {}, [], []
        self.n_ins = 0

    def _not_code(self, f):
        """Whether what was taken for a function is something else as it lies in the cartridge
        (nds-nx patch): a game may decipher a function before it calls it (Spirit Tracks). ARM code
        that starts with a condition on flags nobody set, or holds instructions no compiler makes."""
        first = self.prog.mem.insn(f.entry, f.thumb)
        if f.thumb or first is None:
            return False
        odd = 0
        for a in f.code:
            i = self.prog.mem.insn(a, False)
            odd += i is None or i.op in ("undefined", "cdp", "cdp2", "ldc", "stc", "ldc2", "stc2", "mcrr", "mrrc")
        return odd > 0 and (first.cond != 14 or odd * 8 > len(f.code)) or first.cond != 14 and first.op in ("ldm", "stm", "ldr", "str", "ldrb", "strb")

    def ranges(self, f, volatile):
        """[(first, end)], in order: the bytes a function is built from, its instructions and the
        constants folded into them. The runtime runs it while they are what memory holds."""
        mem, size = self.prog.mem, 2 if f.thumb else 4
        parts = []
        for a in f.code:
            ins = mem.insn(a, f.thumb)
            parts.append((a, a + (ins.size if ins is not None else size)))
            n = ins.literal_size if ins is not None else 0
            if n and ins.target % n == 0 and ins.target not in volatile and ins.op != "ldrd":
                parts.append((ins.target, ins.target + n))
        out = []
        for lo, hi in sorted(parts):
            s = mem.seg(lo)
            if s is None:
                continue
            hi = min(hi, s.end)
            if out and lo <= out[-1][1]:
                out[-1][1] = max(out[-1][1], hi)
            else:
                out.append([lo, hi])
        return out

    def bytes_of(self, ranges):
        """What the cartridge has there (a range may run from one segment into the next)."""
        out = bytearray()
        for lo, hi in ranges:
            while lo < hi:
                s = self.prog.mem.seg(lo)
                n = min(hi, s.end)
                out += s.data[lo - s.base:n - s.base]
                lo = n
        return out

    def plan(self, per_file):
        """[(file name, entries)]: the functions by address, a file ended once it has
        per_file instructions."""
        plan, part, count = [], [], 0
        for e in sorted(self.own):
            part.append(e)
            count += len(self.own[e].code)
            if count >= per_file:
                plan.append(part)
                part, count = [], 0
        if part:
            plan.append(part)
        self.files = ["%s_%03d.cpp" % (self.ns, i) for i in range(len(plan))]
        return list(zip(self.files, plan))

    def emit_file(self, out, name, entries, comments):
        """One file; returns (sites, unknown targets, functions left to the interpreter, instructions)."""
        arch = 5 if self.cpu == 9 else 4
        buf, sites, unknown, interpreted, n_ins = [], {}, [], [], 0
        for e in entries:
            fn = self.own[e]
            if self._not_code(fn):
                interpreted.append((e, "not code as it lies"))
                buf.append("\n".join(E.interpreted(fn.entry, fn.thumb, "not code as it lies: deciphered at run time, it seems")))
                continue
            body = E.Body(self.prog, fn, self.entries, self.volatile_set, arch, comments, self.names,
                          self.index[e | int(fn.thumb)])
            try:
                lines = body.emit()
            except E.Unsupported as why:     # bytes that are not code as they lie (encrypted, data)
                interpreted.append((e, str(why)))
                buf.append("\n".join(E.interpreted(fn.entry, fn.thumb, str(why))))
                continue
            buf.append("\n".join(lines))
            for k, v in body.sites.items():
                sites[k] = sites.get(k, 0) + v
            unknown += [(t, e) for t in body.unknown]
            n_ins += len(fn.code)
        with Out(os.path.join(out, name)) as f:
            f.write('#include "%s_funcs.h"\n\nnamespace %s {\nusing namespace nds%d;\n\n'
                    % (self.ns, self.ns, self.cpu))
            f.write("\n\n".join(buf))
            f.write("\n\n}  // namespace %s\n" % self.ns)
        return sites, unknown, interpreted, n_ins

    def took(self, result):
        """A file's counts added to the module's (in the files' order)."""
        sites, unknown, interpreted, n_ins = result
        for k, v in sites.items():
            self.sites[k] = self.sites.get(k, 0) + v
        self.unknown += unknown
        self.interpreted += interpreted
        self.n_ins += n_ins

    def finish(self, out):
        """The module's header and table."""
        prog, volatile = self.prog, self.volatile_set
        keys = sorted(e | int(f.thumb) for e, f in self.own.items())
        with Out(os.path.join(out, self.ns + "_funcs.h")) as f:
            f.write('#pragma once\n#include "arm.h"\n')
            if self.ext is not None:
                f.write('#include "%s_funcs.h"\n' % self.ext[0])
            f.write('\nnamespace %s {\n' % self.ns)
            for k in keys:
                f.write("void %s(ArmContext& c);\n" % E.fname(k & ~1, k & 1))
            f.write("extern const ArmModule module;\nextern uint8_t valid[];\nenum : uint32_t { here = 0x%08Xu };\n}  // namespace %s\n" % ((self.overlay[0] + 1 if self.overlay is not None else 0) << 20, self.ns))
        segs = [self.overlay[1]] if self.overlay is not None else self.segs
        with Out(os.path.join(out, self.ns + "_table.cpp")) as f:
            f.write('#include "%s_funcs.h"\n\nnamespace %s {\n\n' % (self.ns, self.ns))
            f.write("static const ArmSegment segs[] = {\n")
            for s in segs:
                kind = 2 if self.overlay is not None else 1 if s.name == "copy" else 0
                f.write("    {0x%08Xu, 0x%Xu, 0x%08Xu, %d},  // %s\n" % (
                    s.base, len(s.data), zlib.crc32(s.data), kind, s.name))
            if self.loaded is not None:
                s = self.loaded
                f.write("    {0x%08Xu, 0x%Xu, 0x%08Xu, 3},  // as loaded, compressed\n" % (
                    s.base, len(s.data), zlib.crc32(s.data)))
            f.write("};\n\nstatic const ArmFuncEntry funcs[] = {\n")
            for k in keys:
                f.write("    {0x%08Xu, %s},\n" % (k, E.fname(k & ~1, k & 1)))
            f.write("};\n\n")
            land = sorted({r | int(prog.funcs[e].thumb) for e, rs in prog.landings.items() if e in self.own
                           for r in rs})
            if land:
                f.write("static const uint32_t landings[] = {%s};\n\n" % ", ".join("0x%08Xu" % t for t in land))
            built = [self.ranges(self.own[k & ~1], volatile) for k in keys]
            first = [0]
            for r in built:
                first.append(first[-1] + len(r))
            f.write("static const ArmRange ranges[] = {\n%s    {0, 0}};\n\n" % "".join(
                "    {0x%08Xu, 0x%Xu},\n" % (lo, hi - lo) for r in built for lo, hi in r))
            f.write("static const uint32_t first[] = {%s};\n\n" % ", ".join(map(str, first)))
            f.write("static const uint32_t crcs[] = {\n%s    0};\n\n" % "".join(
                "    0x%08Xu,\n" % zlib.crc32(self.bytes_of(r)) for r in built))
            f.write("uint8_t valid[%d];\n\n" % max(1, len(keys)))
            tail = "%d, ranges, first, crcs, valid, nullptr, %s, %d" % (self.overlay[0] if self.overlay is not None else -1,
                                                                          "landings" if land else "nullptr", len(land))
            f.write('extern const ArmModule module = {"%s", %d, segs, %d, funcs, %d, %s, %d, %s};\n'
                    % (self.name, self.cpu, len(segs) + (self.loaded is not None), len(keys), "landings" if land else "nullptr",
                       len(land), tail))
            f.write("\n}  // namespace %s\n" % self.ns)


CMAKE = """cmake_minimum_required(VERSION 3.20)
project(ndskit_recomp CXX)
set(CMAKE_CXX_STANDARD 20)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
set(NDSKIT_RUNTIME "{rt}")
add_library(recomp STATIC
    {srcs})
target_include_directories(recomp PUBLIC ${{NDSKIT_RUNTIME}})
target_compile_options(recomp PRIVATE -Wno-unused-label -Wno-unused-variable -Wno-tautological-compare)
# the runtime: ndskit_core (memory, modes, dispatch over the modules) and
# ndskit_stub (no hardware: tests that only run the game's own code)
include(${{NDSKIT_RUNTIME}}/runtime.cmake)
add_executable(selftest ${{NDSKIT_RUNTIME}}/selftest.cpp)
target_link_libraries(selftest ndskit_core ndskit_stub recomp)
# the machine, headless: a cartridge's programs run (ndskit/runtime/main.cpp)
add_executable(ndsrun ${{NDSKIT_RUNTIME}}/main.cpp)
target_link_libraries(ndsrun ndskit_core ndskit_machine recomp)
# a project can add its own targets (the game) with -DNDSKIT_EXTRA=file.cmake
if(DEFINED NDSKIT_EXTRA)
  include(${{NDSKIT_EXTRA}})
endif()
"""


def generate(modules_spec, out, per_file=8000, comments=True, optest=False, log=print):
    """modules_spec: [(name, segments, cpu, seeds[, Module's keyword arguments])]."""
    t0 = time.time()
    os.makedirs(out, exist_ok=True)
    specs = list(modules_spec)
    if optest:
        from . import selftest
        for cpu in (9, 7):
            name, segs, seeds = selftest.write_optest(os.path.join(out, "selftest"), cpu)
            specs.append((name, segs, cpu, seeds))
    modules = [Module(name, segs, cpu, seeds, **(more[0] if more else {}))
               for name, segs, cpu, seeds, *more in specs]
    # every file of every module, and every module's table, is a job of its own;
    # the longest first, so that no core is left with one at the end
    jobs = [(i, name, part) for i, m in enumerate(modules) for name, part in m.plan(per_file)]
    jobs.sort(key=lambda j: -sum(len(modules[j[0]].own[e].code) for e in j[2]))
    jobs += [(i, None, None) for i in range(len(modules))]
    log("generating %d files" % len(jobs))
    done = {j[:2]: res for j, res in zip(jobs, _parallel(_generate_job, jobs, (modules, out, comments)))}
    for i, m in enumerate(modules):
        for name in m.files:
            m.took(done[i, name])
        m.files.append(m.ns + "_table.cpp")
        log("%-9s %5d functions %8d instructions %3d files" % (m.name, len(m.own), m.n_ins, len(m.files)))
    with Out(os.path.join(out, "modules.cpp")) as f:
        for m in modules:
            f.write('#include "%s_funcs.h"\n' % m.ns)
        f.write("\nextern const ArmModule* const g_arm_modules[] = {\n")
        for m in modules:
            f.write("    &%s::module,\n" % m.ns)
        f.write("};\nextern const int g_arm_nmodules = %d;\n" % len(modules))
        # the runtime contract this code was made for (core/src/recompile.rs ABI; core.cpp nds_runtime_abi_N)
        f.write("extern const int nds_runtime_abi_3;\nextern const int* const g_arm_abi = &nds_runtime_abi_3;\n")
    srcs = [x for m in modules for x in m.files] + ["modules.cpp"]
    with Out(os.path.join(out, "CMakeLists.txt")) as f:
        f.write(CMAKE.format(rt=RUNTIME.replace("\\", "/"), srcs="\n    ".join(srcs)))
    hows = ["resolved", "unresolved", "switch", "tail", "unresolved jump"]
    rows = ["%-9s %6s %8s  %s  %8s  %s" % ("module", "funcs", "insns", " ".join("%10s" % h[:10] for h in hows),
                                          "volatile", "targets not entries")]
    for m in modules:
        rows.append("%-9s %6d %8d  %s  %8d  %d" % (
            m.name, len(m.own), m.n_ins, " ".join("%10d" % m.sites.get(h, 0) for h in hows), m.volatile,
            len({t for t, _ in m.unknown})))
    tot = ("total: %d modules, %d functions, %d instructions, %d files, %.1f s"
           % (len(modules), sum(len(m.own) for m in modules), sum(m.n_ins for m in modules),
              len(srcs), time.time() - t0))
    with open(os.path.join(out, "report.txt"), "w", encoding="utf-8") as f:
        f.write("transfers through registers: calls (resolved: compared with the target analysis\n"
                "expects; unresolved: arm_call), switches, jumps to a known target, jumps left to\n"
                "arm_jump at run time:\n")
        f.write("\n".join(rows) + "\n" + tot + "\n\n")
        for m in modules:
            for e, why in m.interpreted:
                f.write("%s: %08X left to the interpreter (%s)\n" % (m.name, e, why))
            seen = set()
            for t, e in sorted(m.unknown):
                if t not in seen:
                    seen.add(t)
                    f.write("%s: target %08X (from %08X) is not an entry of %s\n" % (m.name, t, e, m.name))
    log(tot)
    return modules


JOBS = os.cpu_count() or 1
_SHARED = None       # what the jobs of a _parallel share: set before its workers start


def _workers(n):
    """How many processes for n jobs: a core each, while the memory holds them
    (a worker comes to about half of what this process holds)."""
    n = min(JOBS, n)
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        with open("/proc/self/statm") as f:
            mine = int(f.read().split()[1]) * page
        with open("/proc/meminfo") as f:
            free = next(int(x.split()[1]) * 1024 for x in f if x.startswith("MemAvailable"))
        n = min(n, max(1, free // max(mine // 2, 150 << 20)))
    except (OSError, ValueError, AttributeError, StopIteration):
        pass                             # not Linux: a core each
    return n


def _free_memory():
    """Windows's free memory, or None."""
    try:
        import ctypes
        b = (ctypes.c_ulonglong * 8)(64)      # MEMORYSTATUSEX: the length in the first half of its first eight bytes
        return b[2] if ctypes.windll.kernel32.GlobalMemoryStatusEx(b) else None
    except (AttributeError, OSError):
        return None


def _spawned(path):
    """A worker started without fork: what the jobs share, from the file."""
    global _SHARED
    gc.disable()
    with open(path, "rb") as f:
        _SHARED = pickle.load(f)


def _parallel(fn, jobs, shared):
    """[fn(job)], in the jobs' order, by worker processes. Where there is fork they
    start with this process's memory, `shared` (as _SHARED) and all it holds
    included, so nothing is sent to them but the jobs; elsewhere (Windows) each
    reads `shared` from a file."""
    global _SHARED
    _SHARED = shared
    n = _workers(len(jobs))
    try:
        if n <= 1:
            return [fn(j) for j in jobs]
        if "fork" not in multiprocessing.get_all_start_methods():
            with tempfile.TemporaryDirectory(prefix="nds-nx-") as d:
                path = os.path.join(d, "shared")
                with open(path, "wb") as f:
                    pickle.dump(shared, f, pickle.HIGHEST_PROTOCOL)
                free = _free_memory()    # a worker comes to some ten times the file
                if free:
                    n = min(n, max(1, free * 3 // 4 // (10 * os.path.getsize(path) + (60 << 20))))
                n = min(n, 61)           # what Windows can wait for at once
                ctx = multiprocessing.get_context("spawn")
                with concurrent.futures.ProcessPoolExecutor(n, ctx, _spawned, (path,)) as ex:
                    return list(ex.map(fn, jobs))
        gc.collect()
        gc.freeze()                      # the workers' collector leaves the shared pages alone
        ctx = multiprocessing.get_context("fork")
        with concurrent.futures.ProcessPoolExecutor(max_workers=n, mp_context=ctx) as ex:
            return list(ex.map(fn, jobs))
    finally:
        _SHARED = None


def _generate_job(job):
    modules, out, comments = _SHARED
    i, name, part = job
    if name is None:
        return modules[i].finish(out)
    return modules[i].emit_file(out, name, part, comments)


def _discover_job(job):
    """One overlay discovered with the program. Of the run (the whole program's
    functions with it) only the overlay's part comes back."""
    o, extra = job
    rom, cpu, segs, seeds, base, segments = _SHARED
    t = time.time()
    oseg = segments[o.id]
    if any(oseg.base < s.end and s.base < oseg.end for s in segs):
        base = None                      # it hides some of the program: nothing of the program's run holds
    mem = discover.Memory(segs + [oseg], arch=5 if cpu == 9 else 4, base=base and base.mem)
    prog = discover.Program(mem, seeds + discover.overlay_seeds(rom, cpu, o.id, mem), base=base)
    prog.foreign |= set(extra)           # taken where they walk clean and start as a function would
    prog.areas = discover.overlay_areas(rom, cpu, o.id)
    prog.run()
    outside = []                         # (target, thumb) this run calls or points at outside its memory
    for e, f in prog.funcs.items():
        if not oseg.base <= e < oseg.end:
            continue
        for c, ct in f.calls | f.tails:
            if not prog.mem.inside(c):
                outside.append((c, ct))
    # pointers in the overlay's data and literal pools (a vtable of a class whose
    # methods another overlay holds, a callback): code addresses there too
    for a in range(oseg.base, oseg.end - 3, 4):
        if a in prog.code:
            continue
        v = prog.mem.u32(a)
        if v and (v & 1 or not v & 3) and not prog.mem.inside(v & ~1):
            outside.append((v & ~1, bool(v & 1)))
    program = {e | int(f.thumb) for e, f in prog.funcs.items() if not oseg.base <= e < oseg.end}
    return o.id, (Slim(prog, oseg.base, oseg.end), outside, program), time.time() - t


def _deciphers_itself(code):
    """Whether a function hands its own next instructions to a routine that
    deciphers them (mov r0, #6; add r0, pc, r0, lsl #1; bl X; pop {r0-r9}; b on:
    Bowser's Inside Story's checks of the card)."""
    w = struct.unpack_from("<%dI" % (len(code) // 4), code)
    return any(a == 0xE08F0080 and b >> 24 == 0xEB and d >> 16 == 0xE8BD and e >> 24 == 0xEA
               for a, b, d, e in zip(w, w[1:], w[2:], w[3:]))


def program_specs(rom, cpu, segs, seeds, overlays, log=print):
    """A program's module and one module per overlay. Each overlay is
    discovered with the program, loaded at its address; the program's module
    takes every function of its own that some run found (those only its
    overlays call included), and each overlay's module calls them directly."""
    name = "ARM%d" % cpu
    if not overlays:
        return [(name, segs, cpu, seeds)]
    arch = 5 if cpu == 9 else 4

    segments = {o.id: discover.Segment(o.ram, discover.overlay_data(rom, o), "ov%d" % o.id, o.id)
                for o in overlays}
    # nds-nx patch: code that deciphers itself as it runs cannot be known beforehand: the
    # runtime interprets it (small, and called a few times)
    for o in list(overlays):
        if _deciphers_itself(segments[o.id].data):
            log("overlay %d: deciphers its own code, left to the interpreter" % o.id)
            overlays = [x for x in overlays if x.id != o.id]
    # nds-nx patch: the program alone first, once; each overlay's run
    # takes over its descents, and the runs go on side by side, one per core (--jobs)
    t = time.time()
    base = discover.Program(discover.Memory(segs, arch=arch), seeds).run()
    volatile_literals(base)              # (each function keeps its literals: the workers find them made)
    for s in segs:
        s.words(), s.pushes()
    log("%s: %d functions discovered without overlays  %.1f s" % (name, len(base.funcs), time.time() - t))
    shared = (rom, cpu, segs, seeds, base, segments)
    progs = {}
    for oid, res, secs in _parallel(_discover_job, [(o, ()) for o in overlays], shared):
        progs[oid] = res
        log("overlay %d: %d functions discovered with the program  %.1f s" % (oid, len(res[0].funcs), secs))
    # an overlay calling into another slot's overlay (a battle's calling the
    # field's): the targets, outside that run's memory, seed the overlays of
    # that area again, each taking those that walk clean in it
    extra = {}

    def foreign(o, c, ct):
        for p in overlays:
            s = segments[p.id]
            if p.id != o.id and s.base <= c < s.end:
                extra.setdefault(p.id, set()).add((c, ct))

    for o in overlays:
        for c, ct in progs[o.id][1]:
            foreign(o, c, ct)
    again = [(next(x for x in overlays if x.id == pid), tuple(sorted(targets)))
             for pid, targets in sorted(extra.items())]
    for pid, res, secs in _parallel(_discover_job, again, shared):
        progs[pid] = res
        log("overlay %d: discovered again with %d targets other overlays call  %.1f s"
            % (pid, len(extra[pid]), secs))
    program = set().union(*(progs[o.id][2] for o in overlays))
    allseeds = sorted(set(seeds) | program)
    whole = discover.Program(discover.Memory(segs, arch=arch, base=base.mem), allseeds, base=base).run()
    whole.start = base.start
    out = [(name, segs, cpu, allseeds, dict(prog=whole))]
    ns = "p_" + name.lower()
    for o in overlays:
        slim = progs[o.id][0]
        if slim.funcs:
            slim.mem = discover.Memory(segs + [segments[o.id]], arch=arch, base=base.mem)
            out.append(("%s_OV%d" % (name, o.id), segs + [segments[o.id]], cpu, [],
                        dict(overlay=(o.id, segments[o.id]), ext=(ns, program), prog=slim)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("rom", nargs="?", help="a cartridge (.nds)")
    ap.add_argument("--cpu", default="9,7", help="which programs of the cartridge (9, 7 or 9,7)")
    ap.add_argument("--image", action="append", default=[], help="NAME=FILE@BASE:CPU[+SEED,...]")
    ap.add_argument("--copy", action="append", default=[],
                    help="CPU:DEST=SRC:LEN (hex): code the program copies at run time, recompiled where it runs")
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-file", type=int, default=8000)
    ap.add_argument("--no-comments", action="store_true")
    ap.add_argument("--optest", action="store_true", help="add ndskit's instruction test modules")
    ap.add_argument("--no-overlays", action="store_true", help="the programs alone, without their overlays")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                    help="overlays discovered at once (processes; default: one per core)")
    a = ap.parse_args(argv)
    gc.disable()                         # nearly all it makes stays: collecting only costs time
    global JOBS
    JOBS = max(1, a.jobs)
    specs = []
    if a.rom:
        from ..rom import Rom
        with open(a.rom, "rb") as fh:
            rom = Rom(fh.read())
        for cpu in (int(x) for x in a.cpu.split(",") if x):
            segs, entry = discover.segments_from_rom(rom, cpu)
            seeds = [entry]
            for c, dest, src, n in (parse_copy(x) for x in a.copy):
                if c == cpu:
                    segs.append(copy_segment(segs, dest, src, n))
                    seeds.append(dest)
            overlays = [] if a.no_overlays else (rom.overlays9 if cpu == 9 else rom.overlays7)
            ps = program_specs(rom, cpu, segs, seeds, overlays)
            ps[0] = ps[0][:4] + (dict(*ps[0][4:], loaded=loaded_segment(rom, cpu)),)
            specs += ps
    for spec in a.image:
        name, path, base, cpu, seeds = parse_image(spec)
        with open(path, "rb") as fh:
            data = fh.read()
        specs.append((name, [discover.Segment(base, data, "main")], cpu, [base] + seeds))
    generate(specs, a.out, a.per_file, not a.no_comments, a.optest)


if __name__ == "__main__":
    # by its own name: a worker that is not forked finds what it is sent there
    from ndskit.recomp import __main__ as named
    named.main()
