"""A fault put on purpose into each of the program's other threads, and how the run ends: python3 tests/workers.py [--jobs N]

Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL). In a copy of the runtime: a line of the 2D, a piece of the
geometry's drawing half, a frame's picture (platform/switch/aside.h, as display_dk.cpp has it) go wrong on the thread that
does them, by nds_fatal, for want of memory, by an exception, by one that nobody can take, and as after the processor's own
exception, when the thread cannot go back; two threads at once; as the game's thread writes the save; as it ends the run for
a fault of the game's; and while it does not answer. Each time the run ends, by itself, once: one last line in the log and
one word to the player, with the right kind, and the save whole.

    python3 tests/workers.py --inject DIR     only puts the faults into the copy of the repository in DIR, for a build for the
                                              Switch: with -DNDS_FAULT='"2d fatal"' (a thread, a way) it breaks down there after 600
Not checked here: what the console makes of it. That is for the Switch."""
import argparse
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import endings                                          # noqa: E402
import gpu_loads                                        # noqa: E402
import runenv                                           # noqa: E402

FAULT = r"""
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <new>
#include <thread>
inline std::atomic<bool> g_test_ending, g_test_saving, g_test_away;
inline void test_unheard() noexcept { throw 1; }
// "THREAD WAY [N]": the Nth time that thread is at its work, on its own, it breaks down so
inline void test_fault(const char* at) {
#ifdef NDS_FAULT
    static const char* const what = NDS_FAULT;
    const long after = 600;
#else
    static const char* const what = std::getenv("NDS_FAULT");
    const long after = 40;
#endif
    if (!what || nds_at_home()) return;
    const size_t n = std::strlen(at);
    if (std::strncmp(what, at, n) || what[n] != ' ') return;
    const char* way = what + n + 1;
    auto is = [&](const char* w) { return !std::strcmp(way, w); };
    if (!std::strncmp(way, "ending", 6)) {          // (each time slow, and once the game's thread ends the run it breaks down)
        for (int ms = 0; !g_test_ending && ms < (n > 2 ? 10 : 1); ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!g_test_ending) return;
        if (is("ending-dead")) nds_worker_dead("HOST_EXCEPTION", "injected");
        nds_fatal("injected");
    }
    if (is("closing")) return;                      // (the game's thread, in the end itself)
    if (is("saving")) {                             // (... and once it writes the save)
        for (int ms = 0; !g_test_saving && ms < 10; ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!g_test_saving) return;
        nds_worker_dead("HOST_EXCEPTION", "injected");
    }
    if (!std::strncmp(way, "late", 4)) {            // (once the host gives its things back as the run ends by itself)
        for (int ms = 0; !g_test_ending && ms < 10; ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!g_test_ending) return;
        if (is("late-dead")) nds_worker_dead("HOST_EXCEPTION", "injected");
        if (is("late-slow")) { std::this_thread::sleep_for(std::chrono::seconds(8)); return; }
        nds_fatal("injected");
    }
    if (is("half-written")) return;                 // (the game's thread stands in a write to the save)
    if (is("alone")) {                              // (... and once the game's thread is away)
        for (int ms = 0; !g_test_away && ms < (n > 2 ? 10 : 1); ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!g_test_away) return;
        nds_worker_dead("HOST_EXCEPTION", "injected");
    }
    static std::atomic<long> times;
    const long k = ++times;
    if (k < after || (k > after && !is("both"))) return;
    if (is("both")) {                               // (each of the two that come)
        static std::atomic<int> here;
        ++here;
        for (int ms = 0; here < 2 && ms < 2000; ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (here == 2) std::fprintf(stderr, "two at once\n");
        nds_worker_dead("HOST_EXCEPTION", "injected");
    }
    if (is("memory")) throw std::bad_alloc();
    if (is("exception")) throw 1;
    if (is("unheard")) test_unheard();
    if (is("dead")) nds_worker_dead("HOST_EXCEPTION", "injected");
#ifdef __SWITCH__
    if (is("cpu")) *(volatile int*)8 = 1;
#endif
    nds_fatal("injected");
}
"""
# the game's thread, where it is made to be slow: it saves for so long, or does not answer
SLOW = """    if (const char* w = std::getenv("NDS_FAULT"); w && %s) { %s std::this_thread::sleep_for(std::chrono::seconds(%d)); }
"""
HOST = """#include "../switch/aside.h"
#include <sys/syscall.h>
#include <unistd.h>
static Aside& test_aside = *new Aside;
static void test_picture() {
    test_aside.wait(Aside::DONE);
    nds_worker_check();
    test_aside.give();
}
"""
PUT = {
    "ndskit/runtime/nds.h": [None],
    "ndskit/runtime/gpu2d.cpp": [("    draw_line(job.e, job);\n", "    test_fault(\"2d\");\n    draw_line(job.e, job);\n")],
    "ndskit/runtime/gx.cpp": [("    const uint32_t from = g_drawn.load(std::memory_order_relaxed), end = g_shown.load(std::memory_order_acquire);\n",
                               "    test_fault(\"geometry\");\n    const uint32_t from = g_drawn.load(std::memory_order_relaxed), end = g_shown.load(std::memory_order_acquire);\n")],
}
PC = {
    "ndskit/runtime/gpu2d.cpp": [("    const uint32_t head = g_head.load(std::memory_order_relaxed);\n    if (g_done", "    const uint32_t head = g_head.load(std::memory_order_relaxed);\n    if (nds_vblanks() == 20 && !g_test_away) {" + SLOW % ("std::strstr(w, \"2d alone\")", "g_test_away = true;", 8) + "    }\n    if (g_done")],
    "ndskit/runtime/cart.cpp": [("    std::string part = g_save_path + \".part\"", SLOW % ("std::strstr(w, \"saving\")", "g_test_saving = true;", 4) + "    std::string part = g_save_path + \".part\""),
                               ("    const Writing writing;\n", "    const Writing writing;\n" + SLOW % ("std::strstr(w, \"half-written\")", "std::thread([] { nds_worker_dead(\"HOST_EXCEPTION\", \"injected\"); }).detach();", 20))],
    "ndskit/runtime/machine.cpp": [("        case 0: nds_log_end(); break;\n", "        case 0: nds_log_end(); g_test_ending = true; std::this_thread::sleep_for(std::chrono::milliseconds(50)); break;\n")],
    "platform/headless/host.cpp": [
        ("int main(int argc, char** argv) {\n", HOST + "int main(int argc, char** argv) {\n    g_worker_gone = [] { test_aside.gone(); syscall(SYS_exit, 0); };\n"
         "    g_exit_hook = [] { static bool once; if (once) { std::fprintf(stderr, \"closed again\\n\"); return; } once = true; gpu2d_threads(0); const bool ended = test_aside.stop(5000); std::fprintf(stderr, \"closed: %s\\n\", ended ? \"all\" : \"the picture's left\"); if (const char* w = std::getenv(\"NDS_FAULT\"); w && std::strstr(w, \"closing\")) nds_fatal(\"injected as it closes\"); };\n"
         "    static std::string test_lines;\n    if (std::getenv(\"NDS_LONG_LINES\")) {\n        g_log_hook = [](const char* s, size_t n) { test_lines.append(s, n); return true; };\n        for (int n : {1, 900, 1000, 1005, 1006, 1007, 1008, 1009, 1010, 1023, 1024, 5000}) nds_note(\"%s.\", std::string((size_t)n, 'x').c_str());\n        g_log_hook = nullptr;\n        std::fprintf(stderr, \"lines:\");\n        for (size_t a = 0, b; (b = test_lines.find('\\n', a)) != std::string::npos; a = b + 1) std::fprintf(stderr, \" %d%c\", (int)(b - a), test_lines[b - 1]);\n        std::fprintf(stderr, \"\\n\");\n    }\n    test_aside.between = nds_worker_check;\n    test_aside.start([] { nds_guarded([] { test_fault(\"picture\"); }); }, nullptr);\n"),
        ("    if (on(\"NDS_REPORT\")) nds_finish();\n", "    if (on(\"NDS_REPORT\")) { test_picture(); g_test_ending = true; nds_closing(); g_exit_hook(); nds_finish(); }\n"),
        ("        if (!nds_run_frame()) break;\n", "        if (!nds_run_frame()) break;\n        test_picture();\n" + SLOW % ("n == 60 && std::strstr(w, \"picture alone\")", "g_test_away = true;", 8))],
}
SWITCH = {"platform/switch/display_dk.cpp": [("                else draw_frame(asked);\n", "                else { test_fault(\"picture\"); draw_frame(asked); }\n")]}


def inject(root, more):
    for path, pairs in [*PUT.items(), *more.items()]:
        p = os.path.join(root, path)
        with open(p, encoding="utf-8", newline="") as f:
            t = f.read().replace("\r\n", "\n")
        for pair in pairs:
            if pair is None:                            # (at the end: it uses what the header has)
                t += FAULT
                continue
            if t.count(pair[0]) != 1:
                sys.exit("%s: its text is another here: %s" % (path, pair[0].strip()[:80]))
            t = t.replace(*pair)
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(t)


def program(ends):
    """As endings.py's, and the geometry engine has something to do in each frame."""
    def draws(a):
        a.li(5, 2000)
        a.li(6, 0x04000454)                             # MTX_IDENTITY
        a.label("give")
        a.str_(5, 6)
        a.dp("sub", 5, 5, imm=1, s=True)
        a.b("give", cond=endings.NE)
    return endings.program(ends, 40 if ends else 240, draws)


# (the thread, the way, the kind told, how long it may take, whether the display could be closed whole)
CASES = [(t, w, k, 6, w != "dead" and w != "unheard" or t != "picture") for t in ("2d", "geometry", "picture")
         for w, k in (("fatal", "HOST_EXCEPTION"), ("memory", "OUT_OF_MEMORY"), ("exception", "HOST_EXCEPTION"), ("unheard", "HOST_EXCEPTION"), ("dead", "HOST_EXCEPTION"))]
CASES += [("2d", "both", "HOST_EXCEPTION", 6, True), ("2d", "alone", "HOST_EXCEPTION", 14, True),
          ("picture", "alone", "HOST_EXCEPTION", 14, False), ("picture", "saving", "HOST_EXCEPTION", 12, False)]
LATE = [("picture", "late", "HOST_EXCEPTION", 20, True), ("picture", "late-dead", "HOST_EXCEPTION", 20, False), ("picture", "late-slow", "NORMAL_EXIT", 20, False)]
AT_THE_END = [(t, w, "GUEST_FATAL", 20, t != "picture" or w == "ending") for t in ("2d", "picture") for w in ("ending", "ending-dead")]
AT_THE_END += [("2d", "closing", "GUEST_FATAL", 20, True)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--inject", metavar="DIR")
    a = ap.parse_args()
    if a.inject:
        inject(a.inject, SWITCH)
        return 0
    check = gpu_loads.Checks()
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    with tempfile.TemporaryDirectory(prefix="nds-nx-workers-") as out:
        copy = os.path.join(out, "copy")
        for d in ("ndskit/runtime", "platform/headless", "platform/switch"):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(copy, d))
        inject(copy, PC)
        exes = {}
        for ends in (False, True):
            name = "ends" if ends else "goes-on"
            rom, code, made = (os.path.join(out, name + x) for x in (".nds", "-code", "-build"))
            with open(rom, "wb") as f:
                f.write(gpu_loads.cartridge(None, 0, program(ends)))
            subprocess.run([core, "recompile", rom, "--out", code, "--jobs", "1"], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(copy, "platform", "headless"), "-B", made, "-DRECOMP_DIR=" + code, "-DCMAKE_BUILD_TYPE=None"], check=True, stdout=subprocess.DEVNULL)
            r = subprocess.run(["ninja", "-C", made, "-j", str(a.jobs)], capture_output=True, text=True)
            if r.returncode:
                sys.exit("\n".join(l for l in r.stdout.splitlines() if "error" in l)[-3000:] or r.stdout[-3000:])
            exes[ends] = (os.path.join(made, "headless"), rom)

        def run(ends, fault, limit):
            exe, rom = exes[ends]
            d = tempfile.mkdtemp(dir=out)
            t = time.monotonic()
            late = {"NDS_REPORT": 1} if fault and " late" in fault else {}
            env = runenv.clean(NDS_OUT=d, **late, NDS_2D_THREADS=2, NDS_GX_DEFERRED=1024, **({"NDS_FAULT": fault} if fault else {"NDS_LONG_LINES": 1}))
            try:
                p = subprocess.run([exe, rom, "400"], capture_output=True, text=True, timeout=limit, env=env)
                code, said = p.returncode, p.stderr
            except subprocess.TimeoutExpired as e:
                code, said = "it does not end in %d s" % limit, (e.stderr or b"").decode(errors="replace")
            save = os.path.join(d, os.path.basename(rom)[:-4] + ".sav")
            got = b""
            if os.path.isfile(save):
                with open(save, "rb") as f:
                    got = f.read()
            # (the ten bytes, and all the rest of the chip untouched: whole)
            got = got[:10] if len(got) >= 512 and not len(got) & len(got) - 1 and set(got[10:]) == {0xFF} else b"not whole: %d bytes" % len(got)
            return code, said, got, time.monotonic() - t
        code, said, got, _ = run(False, None, 60)
        check("no fault: it plays on", (code, "exit:" in said, "on another thread" in said, got), (0, False, False, bytes(range(1, 11))))
        # (a line longer than most, and one of each length about where a buffer ends: whole, in the order given)
        check("the notes' lines, for a host that writes them itself", re.findall(r"^lines:(.*)$", said, re.M),
              ["".join(" %d." % (n + 15) for n in (1, 900, 1000, 1005, 1006, 1007, 1008, 1009, 1010, 1023, 1024, 5000))])
        # (four at once: most of their time they wait)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            ran = [(ends, c, pool.submit(run, ends, c[0] + " " + c[1], c[3])) for cases, ends in ((CASES, False), (AT_THE_END, True)) for c in cases]
            for ends, (thread, way, kind, limit, whole), r in ran:
                name = "%s, %s" % (thread, way)
                code, said, got, took = r.result()
                bad = check.failed
                check(name + ": the exit code", code, 1)
                check(name + ": the log's last line, once", re.findall(r"exit: (\w+)", said), [kind])
                check(name + ": the player is told, once", re.findall(r"^told: (.*)$", said, re.M), [kind + ", saved"])
                check(name + ": the save", got, bytes(range(1, 11)))
                check(name + ": the threads are let go", re.findall(r"^closed: (.*)$", said, re.M), ["all" if whole else "the picture's left"])
                check(name + ": ... and looked at once more, for a fault as they were", said.count("closed again"), 1)
                check(name + ": the log says it was another thread", said.count("on another thread"), int(not ends))
                if way == "both":
                    check(name + ": both came to it", "two at once" in said, True)
                check(name + ": who ended it", "does not answer" in said, way == "alone")
                if check.failed != bad:
                    print("  after %.1f s:\n%s" % (took, said[-800:]))
            # as the run ends by itself
            for (thread, way, kind, limit, whole), r in [(c, pool.submit(run, False, c[0] + " " + c[1], c[3])) for c in LATE]:
                name, bad, (code, said, got, took) = "%s, %s" % (thread, way), check.failed, r.result()
                fine = kind == "NORMAL_EXIT"
                check(name + ": the exit code", code, int(not fine))
                check(name + ": the log's last line, once", re.findall(r"exit: (\w+)", said), [kind])
                check(name + ": the player is told, once", re.findall(r"^told: (.*)$", said, re.M), [] if fine else [kind + ", saved"])
                check(name + ": the save", got, bytes(range(1, 11)))
                check(name + ": the display is closed once", re.findall(r"^closed: (.*)$", said, re.M), ["all" if whole else "the picture's left"])
                if check.failed != bad:
                    print("  after %.1f s:\n%s" % (took, said[-800:]))
            code, said, got, took = pool.submit(run, False, "2d half-written", 20).result()
            check("a write to the save never done", (code, re.findall(r"exit: (\w+)", said), re.findall(r"^told: (.*)$", said, re.M), got),
                  (1, ["HOST_EXCEPTION"], ["HOST_EXCEPTION, not saved"], b"not whole: 0 bytes"))
    print("cases: %d run, %d failed" % (check.run, check.failed))
    return check.failed != 0


if __name__ == "__main__":
    sys.exit(main())
