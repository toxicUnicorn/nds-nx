"""The geometry engine with its drawing half left to other threads, against all of it done at once (KAN-495, KAN-496).

    python3 tests/geometry.py [--seeds 1-60] [--faults] [--gx FILE]        Needs g++ (Linux or WSL)

tests/geometry.cpp has ndskit's gx.cpp whole in it and gives it commands made up from a seed, by GXFIFO and by the ports,
several SWAP_BUFFERS in a row, resets and switches in the middle: scenes near what a game draws, any bits at all, and more
than the DS's lists hold. Everything a game can read (GXSTAT, RAM_COUNT, the tests' results, the matrices, DISP3DCNT), the
FIFO's interrupt and the list of every picture must be the same both ways, with 0, 1 and 2 other threads, late on purpose,
and with room for so little that the game's thread has to wait. Then the same under ThreadSanitizer, and under Address- and
UndefinedBehaviorSanitizer; one that this machine does not have is "incomplete".

The sums' checksum is the same whichever way they are done: on an ARM64 machine NEON is held to the plain C++ (-DGX_PORTABLE),
elsewhere where aarch64-linux-gnu-g++ and qemu-aarch64-static are there; else that is said, and only the plain C++ is tried.

Then faults put into a copy of gx.cpp, each of which must be seen: a wait left out, a command lost, the lists changing hands
too late, sums held back at a number's ends. No commercial game, and no time measured: that is for the console."""
import argparse
import concurrent.futures
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RT = os.path.join(ROOT, "ndskit", "runtime")
GX = os.path.join(RT, "gx.cpp")
FLAGS = ["-std=gnu++20", "-DNDS_NO_DEBUG", "-I" + RT]
LIMIT = 300
# what was seen with these seeds, whichever way (another number: the geometry itself, or the made-up game, is another)
SEEDS, SUM = "1-60", "8B4624B0"

# (what, its text in gx.cpp, what is put there, the run that must see it: "" plain, or a sanitizer)
FAULTS = [
    ("RAM_COUNT read without waiting", "{ gx_settle(); return (uint32_t)g_build.polys.size()", "{ return (uint32_t)g_build.polys.size()", ""),
    ("the picture taken without waiting", "    wait_until(g_swap_at);  ", "    ", ""),
    ("the overflow bit told without waiting", "g_since <= 6144 / 10) return;\n    gx_settle();\n", "g_since <= 6144 / 10) return;\n", ""),
    ("the overflow bit forgotten at a swap", "    g_may_be_full |= g_since > 6144 / 10;\n", "", ""),
    ("the matrices not taken over when it is switched on", "        if (!g_deferred) g_back = g_front;\n", "", ""),
    ("a command lost where there is no room", "    if (__builtin_expect(g_given + kLongest - g_seen > g_words, 0)) make_room();\n", "    if (g_given + kLongest - g_seen > g_words) { make_room(); if (cmd == 0x2A) return; }\n", ""),
    ("GXSTAT's acknowledge kept from the drawing half", "g_front.sp_tex = 0; journal(kAcknowledge, 0, kNone); }", "g_front.sp_tex = 0; }", None),
    ("the lists change hands after the commands behind the swap", "    journal(kSwap, 0, kNone);\n    g_swap_at = g_given;\n", "", "late"),
    ("POS_TEST's vertex kept from the drawing half", "    if (cmd == 0x71) journal(", "    if (cmd == 0x7F) journal(", ""),
    ("a stack error not told", "        if (g_deferred) matrix(g_front, cmd, p);\n", "        if (g_deferred && cmd != 0x12) matrix(g_front, cmd, p);\n", ""),
    ("bits that no picture is made of taken for a change", "(io_reg16(9, 0x04000060u) & 0x4FFF)", "io_reg16(9, 0x04000060u)", ""),
    ("the end of the work shown before it is done", "    g_drawn.store(at, std::memory_order_release);", "    g_drawn.store(at, std::memory_order_relaxed);", None),
    ("the last swap's place left 2^31 words behind", "    if ((int32_t)(g_seen - g_swap_at) > 0) g_swap_at = g_seen;\n", "", ""),
    ("two threads at the journal at once", "    if (g_taken.exchange(true, std::memory_order_acquire)) return false;\n", "", "thread"),
]


def build(cxx, src, exe, *more):
    r = subprocess.run([*cxx, *FLAGS, '-DGX_SOURCE="%s"' % src, *more, os.path.join(ROOT, "tests", "geometry.cpp"), "-o", exe, "-lpthread"],
                       capture_output=True, text=True)
    return "" if r.returncode == 0 else r.stderr[-1500:]


def play(cmd, *args):
    env = dict(os.environ, TSAN_OPTIONS="halt_on_error=1 exitcode=66", UBSAN_OPTIONS="halt_on_error=1", ASAN_OPTIONS="detect_leaks=0")
    try:
        r = subprocess.run([*cmd, *map(str, args)], capture_output=True, text=True, timeout=LIMIT, env=env)
    except subprocess.TimeoutExpired:
        return 124, "it did not come to its end in %d s" % LIMIT
    return r.returncode, (r.stdout + r.stderr).strip()


def total(text):
    m = re.search(r"^sum ([0-9A-F]{8})$", text, re.M)
    return m[1] if m else None


def arm64():
    """(the compiler, what runs its programs) for ARM64 code, or None."""
    if platform.machine() in ("aarch64", "arm64"):
        return ["g++"], []
    cxx, q = os.environ.get("AARCH64_CXX") or shutil.which("aarch64-linux-gnu-g++"), os.environ.get("AARCH64_RUN") or shutil.which("qemu-aarch64-static")
    return ([cxx, "-static"], [q]) if cxx and q else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default=SEEDS)
    ap.add_argument("--gx", default=GX, help="another gx.cpp than the runtime's")
    ap.add_argument("--faults", action="store_true", help="the faults alone")
    a = ap.parse_args()
    if not shutil.which("g++"):
        sys.exit("g++ is not here")
    run, failed, incomplete = 0, 0, 0
    gx = os.path.abspath(a.gx)

    def told(name, ok, text=""):
        nonlocal run, failed
        run += 1
        failed += not ok
        print("%-6s %s%s" % ("ok" if ok else "FAILED", name, "" if ok else "\n" + text[-1500:]), flush=True)

    with tempfile.TemporaryDirectory(prefix="nds-nx-geometry-") as tmp, concurrent.futures.ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as ex:
        def exe(name):
            return os.path.join(tmp, name)
        kinds = {"plain": ["-O2"], "thread": ["-O1", "-g", "-fsanitize=thread"], "memory": ["-O1", "-g", "-fsanitize=address,undefined"]}
        made = {k: ex.submit(build, ["g++"], gx, exe(k), *f) for k, f in kinds.items()}
        arm = arm64()
        if arm:
            made.update({k: ex.submit(build, arm[0], gx, exe(k), "-O2", "-march=armv8-a+crc", *f) for k, f in (("neon", []), ("portable", ["-DGX_PORTABLE"]))})
        made = {k: f.result() for k, f in made.items()}
        if made["plain"]:
            sys.exit("it does not build:\n" + made["plain"])

        if not a.faults:
            todo = {"no other thread": (0, 1 << 15, 0), "no other thread, room for 64 words": (0, 64, 0), "one thread": (1, 1 << 15, 0),
                    "two threads": (2, 1 << 15, 0), "two threads, late": (2, 4096, 200), "two threads, late, room for 64 words": (2, 64, 60)}
            runs = {k: ex.submit(play, [exe("plain")], a.seeds, *v) for k, v in todo.items()}
            sums = {}
            for k, f in runs.items():
                code, text = f.result()
                sums[k] = total(text)
                told(k, code == 0, text)
            told("the sum of these seeds as it was", a.seeds != SEEDS or sums["no other thread"] == SUM, str(sums))
            told("the same sum each time", len(set(sums.values())) == 1 and None not in sums.values(), str(sums))
            short = "%d-%d" % (int(a.seeds.split("-")[0]), min(int(a.seeds.split("-")[0]) + 11, int(a.seeds.split("-")[-1])))
            # (an address space laid out at random is more than some versions of ThreadSanitizer can take)
            still = ["setarch", "-R"] if shutil.which("setarch") else []
            runs = {k: ex.submit(play, [*(still if k == "thread" else []), exe(k)], short, 2, n, 50) for k, n in (("thread", 2048), ("memory", 256)) if not made[k]}
            for k, what in (("thread", "ThreadSanitizer"), ("memory", "AddressSanitizer and UndefinedBehaviorSanitizer")):
                if made[k]:
                    incomplete += 1
                    print("%s: not here" % what)
                else:
                    code, text = runs[k].result()
                    told(what, code == 0, text)
            if arm:
                got = {}
                for k in ("neon", "portable"):
                    code, text = (1, made[k]) if made[k] else play([*arm[1], exe(k)], a.seeds, 1, 4096, 0)
                    got[k] = total(text)
                    told("ARM64, " + k, code == 0, text)
                told("ARM64: the sums of NEON and of plain C++ are this machine's", set(got.values()) == {sums["no other thread"]}, str((got, sums)))
            else:
                print("NEON: not tried here (aarch64-linux-gnu-g++ and qemu-aarch64-static, or an ARM64 machine)")

        # the faults
        with open(gx, encoding="utf-8", newline="") as f:
            whole = f.read().replace("\r\n", "\n")

        def fault(k):
            what, old, new, how = FAULTS[k]
            if whole.count(old) != 1:
                return what, None, "its place is no longer in gx.cpp"
            text = whole.replace(old, new)
            if how == "late":                           # (the swap's mark goes behind the commands that waited for it)
                last = "    if (g_deferred) show();\n    // (one that waited "
                if text.count(last) != 1:
                    return what, None, "its place is no longer in gx.cpp"
                text = text.replace(last, "    journal(kSwap, 0, kNone);\n    g_swap_at = g_given;\n" + last)
            src, prog = os.path.join(tmp, "fault%d.cpp" % k), exe("fault%d" % k)
            with open(src, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            if how == "thread" and made["thread"]:
                return what, None, "ThreadSanitizer is not here"
            bad = build(["g++"], src, prog, *kinds["thread" if how == "thread" else "plain"])
            if bad:
                return what, None, bad
            code, text = play([*(["setarch", "-R"] if how == "thread" and shutil.which("setarch") else []), prog], a.seeds, *((2, 2048, 50) if how == "thread" else (0, 256, 0)))
            # (ThreadSanitizer that could not begin has seen nothing)
            return what, "WARNING: ThreadSanitizer" in text if how == "thread" else code != 0 or (a.seeds == SEEDS and total(text) != SUM), text
        for what, seen, text in ex.map(fault, [k for k, f in enumerate(FAULTS) if f[3] is not None]):
            told("a fault is seen: " + what, bool(seen), text)
    print("cases: %d run, %d failed, %d incomplete" % (run, failed, incomplete))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
