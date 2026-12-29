"""The 2D engines' lines drawn on other threads while the game writes on, against each line drawn at once (KAN-498).

    python3 tests/lines.py [--seeds 1-60] [--faults] [--gpu2d FILE]        Needs g++ (Linux or WSL)

tests/lines.cpp has ndskit's gpu2d.cpp whole in it, and VRAM (video.cpp), and gives them frames made up from a seed: writes of
each size all through a frame, most of them to a few pages of 16 KB that are on the screen, some of what is there already;
registers, palettes, sprites and the banks' mapping changed between lines, two banks at one address, a bank shown as it is,
captured pictures that are kept (gpu2d_keep) and written over. A page written while lines wait to be drawn is read by those
lines as it was when each was handed over (gpu2d.cpp, Version), and the game does not wait: every pixel must be the same.

"held" is the way that finds a fault for certain: the threads draw nothing, so that a frame's lines are drawn at its end, or
where a write must wait for them. Then one and two threads as they come; then under ThreadSanitizer, and under Address- and
UndefinedBehaviorSanitizer; one that this machine does not have is "incomplete". Last, faults put into a copy of gpu2d.cpp,
each of which must be seen. The pixels of a capture, which are worked out four at a time, are held to gpu2d_compose's;
and the 3D's copy of its memory, of which only the pages written are looked at (vram_sync), to all of it. No commercial game, and no time measured: that is for the console."""
import argparse
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RT = os.path.join(ROOT, "ndskit", "runtime")
GPU2D = os.path.join(RT, "gpu2d.cpp")
FLAGS = ["-std=gnu++20", "-DNDS_NO_DEBUG", "-I" + RT]
LIMIT = 300
SEEDS = "1-60"

# (what, its text in gpu2d.cpp, what is put there)
FAULTS = [
    ("a page written since the last copy, and no new copy", "    if (h.now >= 0 && !h.written) return", "    if (h.now >= 0) return"),
    ("a copy that forgets what an older one lacks", "v.stale |= h.written;", "v.stale = h.written;"),
    ("a copy made over one that a line still reads", " || v.users.load(std::memory_order_acquire)) continue;", ") continue;"),
    ("the last copy of another page taken away", "if (!(last >> i & 1)) g_versions[i].of = 0;", "g_versions[i].of = 0;"),
    ("a write to a hot page not marked", "        h.written |= ~0ull << (in >> 8 & 63) & ~0ull >> (63 - ((in + n - 1) >> 8 & 63));\n", ""),
    ("a write marked in the wrong piece", "~0ull << (in >> 8 & 63) &", "~0ull << (in >> 7 & 63) &"),
    ("the first piece alone of many written at once", "(63 - ((in + n - 1) >> 8 & 63))", "(63 - (in >> 8 & 63))"),
    ("the first row alone of a kept picture written over", "            if (o == end) break;", "            break;"),
    ("two banks at one address taken for one", "P.p[k] == p && (P.n != 1 || ", "P.p[k] == p && ("),
    ("copies kept as the banks are mapped otherwise", "        for (Hot& h : of) if (h.page >= 0) cool(h);\n}", "        (void)of;\n}"),
    ("the sprites read the page itself", "    L.mobj = pages_of(job, L.aobj, obj);", "    L.mobj = g_vram_map[L.aobj];"),
    ("the backgrounds read the page itself", "    L.mbg = pages_of(job, L.abg, bg);", "    L.mbg = g_vram_map[L.abg];"),
    ("a kept picture written over before a line that shows it", "    const bool keep = keep_there(p);", "    const bool keep = false;"),
    ("a captured pixel blended a little otherwise", "(rb3 * a + rb * b) >> 5", "(rb3 * a + rb * b + 0x10010u) >> 5"),
    ("a captured colour past its most", "least(gs, 63)", "(gs & 63u)"),
    ("a capture that does not say where it wrote", "    for (int i = 0; i < 0x20000 >> 14; ++i) ++g_vram_writes[(bank >> 14) + i];\n", ""),
    ("a bank shown as it is written with no wait", "        if (e == 0 && (d >> 16 & 3) == 2) g_2d_lcdc = true; ", "        "),
    ("no wait at the first write to a page", "    gpu2d_sync();\n    if (!keep && g_nwork) heat(page, e);", "    if (!keep && g_nwork) heat(page, e);"),
]


def build(src, exe, *more):
    r = subprocess.run(["g++", *FLAGS, '-DGPU2D_SOURCE="%s"' % src, *more, os.path.join(ROOT, "tests", "lines.cpp"), os.path.join(RT, "video.cpp"),
                        "-o", exe, "-lpthread"], capture_output=True, text=True)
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default=SEEDS)
    ap.add_argument("--gpu2d", default=GPU2D, help="another gpu2d.cpp than the runtime's")
    ap.add_argument("--faults", action="store_true", help="the faults alone")
    a = ap.parse_args()
    if not shutil.which("g++"):
        sys.exit("g++ is not here")
    run, failed, incomplete = 0, 0, 0
    src = os.path.abspath(a.gpu2d)

    def told(name, ok, text=""):
        nonlocal run, failed
        run += 1
        failed += not ok
        print("%-6s %s%s" % ("ok" if ok else "FAILED", name, "" if ok else "\n" + text[-1500:]), flush=True)

    with tempfile.TemporaryDirectory(prefix="nds-nx-lines-") as tmp, concurrent.futures.ThreadPoolExecutor(min(8, os.cpu_count() or 2)) as ex:
        def exe(name):
            return os.path.join(tmp, name)
        if not a.faults:
            kinds = {"plain": ["-O2"], "thread": ["-O1", "-g", "-fsanitize=thread"], "memory": ["-O1", "-g", "-fsanitize=address,undefined"]}
            made = {k: ex.submit(build, src, exe(k), *f) for k, f in kinds.items()}
            made = {k: f.result() for k, f in made.items()}
            if made["plain"]:
                sys.exit("it does not build:\n" + made["plain"])
            runs = {k: ex.submit(play, [exe("plain")], a.seeds, k) for k in ("held", "one", "two")}
            sums = {}
            for k, f in runs.items():
                code, text = f.result()
                sums[k] = total(text)
                told({"held": "all lines at the frame's end", "one": "one thread", "two": "two threads"}[k], code == 0, text)
            told("the same sum each time", len(set(sums.values())) == 1 and None not in sums.values(), str(sums))
            first = int(a.seeds.split("-")[0])
            short = "%d-%d" % (first, min(first + 11, int(a.seeds.split("-")[-1])))
            still = ["setarch", "-R"] if shutil.which("setarch") else []        # (tests/geometry.py says why)
            runs = {k: ex.submit(play, [*(still if k == "thread" else []), exe(k)], short, "two") for k in ("thread", "memory") if not made[k]}
            for k, what in (("thread", "ThreadSanitizer"), ("memory", "AddressSanitizer and UndefinedBehaviorSanitizer")):
                if made[k]:
                    incomplete += 1
                    print("%s: not here" % what)
                else:
                    code, text = runs[k].result()
                    told(what, code == 0, text)

        with open(src, encoding="utf-8", newline="") as f:
            whole = f.read().replace("\r\n", "\n")

        def fault(k):
            what, old, new = FAULTS[k]
            if whole.count(old) != 1:
                return what, None, "its place is no longer in gpu2d.cpp"
            put, prog = os.path.join(tmp, "fault%d.cpp" % k), exe("fault%d" % k)
            with open(put, "w", encoding="utf-8", newline="\n") as f:
                f.write(whole.replace(old, new))
            bad = build(put, prog, "-O2")
            if bad:
                return what, None, bad
            code, text = play([prog], a.seeds, "held")
            return what, code == 1 and "differs" in text, text
        for what, seen, text in ex.map(fault, range(len(FAULTS))):
            told("a fault is seen: " + what, bool(seen), text)
    print("cases: %d run, %d failed, %d incomplete" % (run, failed, incomplete))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
