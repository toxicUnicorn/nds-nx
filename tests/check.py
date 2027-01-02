"""Every check of the repository in one run, and whether all passed:

    python tests/check.py            the set for every change (about 4 minutes): ROM tests, every instruction,
                                     code changed in memory, the functions found, each optimisation on small
                                     programs, fuzzing with the fixed seeds 1-4 and the kept cases,
                                     the tools' own tests, the compatibility list, the Rust tests
    python tests/check.py --full     before a release: fuzzing with seeds 5-32 as well, and seeds 1-4 again with
                                     the core's optimisations off, each by itself and all
    python tests/check.py --nightly N          the full set, seeds 1-4 with every set of the core's optimisations
                                     off (16), and 32 seeds never tried before, the Nth such lot (GitHub's run
                                     number), for the fuzzing, the properties and the recompiling on several threads
    python tests/check.py --push     the short set: the Rust tests and every instruction
    python tests/check.py --only roms,fuzz     some of the checks, by their names (--list)

  --together N   N checks at once (1 otherwise); the results are the same, the times are not to be compared
  --limit S      a check that takes longer than S seconds is stopped, and fails (3600 otherwise)
  --out DIR      the ROM tests, the instructions and the fuzzing leave their files in DIR/<name>
  --json FILE    the results in a file: each check's state, its cases, its seconds and its command

Each check says how many cases it ran ("cases: 23 run, 0 failed"; cargo's own count for the Rust tests). A check
says it in one of these words, the first that holds:

  ERROR     it did not come to its end, or does not say what it ran: no compiler, a crash, out of time, no case
  FAIL      a case went wrong, or tests/known.json is no longer right (below)
  EMPTY     nothing to run, where nothing has to be there (the kept cases of the fuzzing)
  PARTIAL   all that was compared is right, and something could not be compared ("incomplete")
  KNOWN     all was compared; some cases are left out by name ("skipped"): differences known and not mended, and what
            the architecture leaves open
  PASS      everything, and nothing left out

How many may be incomplete or skipped is in tests/known.json, for each check, exactly: one more is a FAIL, and one
fewer too, until the file says so, or it could come back unseen. Where the seeds are new each time it is a limit.
Only ERROR and FAIL make the exit code 1.
Needs what the checks need (Linux or WSL: g++, CMake, Ninja, core/bin/nds-core, cargo for the Rust part; a check
whose tool is missing fails, it is not left out). Whole games are checked elsewhere (tools/validate.py, with the
cartridges, which are not in the repository), and the Windows installer on a machine to throw away
(tests/installer.py, in GitHub's release check). Each check's last lines are shown when it fails."""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import ci                                               # noqa: E402

PY = sys.executable
JOBS = str(max(1, (os.cpu_count() or 2) - 2))
PUSH = ("rust-core", "rust-build", "instructions")
MAY_BE_EMPTY = ("fuzz-kept",)                           # (there is a kept case only once a fault was found)


def new_seeds(n):
    """The nth lot of 32 seeds after those of every full run: the same n, the same seeds."""
    if n < 1:
        raise ValueError("the first lot is 1")
    return "%d-%d" % (1 + 32 * n, 32 + 32 * n)


def checks(full, out=None, seeds=None):
    """[(its short name, what it is, its command)]; seeds: the nightly set, with these new ones."""
    def to(name, *option):
        return [*option, os.path.join(out, name)] if out else []
    found = [
        ("roms", "ROM tests", [PY, "tests/roms.py", *to("roms", "--out")]),
        ("dma-count", "how many units a DMA copies", [PY, "tests/dma_count.py"]),
        ("instructions", "instructions", [PY, "tests/instructions.py", *to("instructions")]),
        ("arm-arm", "the instructions' table, against ARM's manual", [PY, "tests/arm_arm.py"]),
        ("code", "code changed in memory", [PY, "tests/code_changes.py"]),
        ("functions", "the functions found, against a known map", [PY, "tests/functions.py", *to("functions", "--out")]),
        ("decomp", "the comparison with a decompilation's lists, on made-up ones", [PY, "tests/decomp.py"]),
        ("optimisations", "each optimisation on small programs", [PY, "tests/optimisations.py", *to("optimisations", "--out")]),
        ("fuzz", "fuzzing, seeds 1-4", [PY, "tests/fuzz.py", "--seeds", "1-4", "--jobs", JOBS, *to("fuzz", "--out")]),
        ("fuzz-kept", "fuzzing, kept cases", [PY, "tests/fuzz.py", "--regressions"]),
        ("validate", "validate.py's verdicts", [PY, "tests/validate_status.py"]),
        ("logs", "switch_logs.py", [PY, "tests/switch_logs.py"]),
        ("sessions", "sessions and repro.py", [PY, "tests/sessions.py"]),
        ("replay", "a recorded run played again, and what it says", [PY, "tests/replay.py"]),
        ("display", "the Switch's renderer, without a GPU", [PY, "tests/display.py"]),
        ("endings", "a game's end by a fault, as the player is told", [PY, "tests/endings.py"]),
        ("workers", "a fault on each of the program's other threads, and how the run ends", [PY, "tests/workers.py"]),
        ("stacks", "how deep a thread goes on its host stack, and what is said of it", [PY, "tests/stacks.py"]),
        ("abi", "code recompiled for an older runtime does not pass for this one's", [PY, "tests/abi.py"]),
        ("tls", "no thread_local in the Switch's code", [PY, "tests/tls.py"]),
        ("scenes", "2D colours, 3D jobs and their pace", [PY, "tests/scenes.py", *to("scenes", "--out")]),
        ("captures", "display captures of the 3D, pixel by pixel", [PY, "tests/captures.py"]),
        ("render", "the Switch's renderer itself, OpenGL under it", [PY, "tests/render.py"]),
        ("keeps", "captured pictures shown at the host's own scale", [PY, "tests/keeps.py"]),
        ("gpu-loads", "the known loads for the Switch's renderer, counted", [PY, "tests/gpu_loads.py"]),
        ("gx-trace", "who gave the geometry engine its commands", [PY, "tests/gx_trace.py"]),
        ("geometry", "the geometry's drawing half on other threads, against all at once", [PY, "tests/geometry.py"]),
        ("aside", "a frame's picture made while the game goes on", [PY, "tests/aside.py"]),
        ("log", "the log's lines written by a thread of their own", [PY, "tests/log_writer.py"]),
        ("lines", "the 2D's lines on other threads as the game writes on, against each at once", [PY, "tests/lines.py"]),
        ("blocks", "the comparison block by block names the block of a fault", [PY, "tests/blocks.py"]),
        ("props", "properties, seed 1", [PY, "tests/props.py"]),
        ("repeat", "the same C++ on any number of threads", [PY, "tests/repeat.py"]),
        ("harness", "the checks themselves", [PY, "tests/harness.py"]),
        ("installer", "the package, and the installer's check itself", [PY, "tests/installer.py", "--self"]),
        ("player-build", "the reader of a built .nro", [PY, "tests/player_build.py", "--self"]),
        ("workloads", "the programs that measure speed", [PY, "tests/workloads.py"]),
        ("bench", "benchmark.py's rules, on made-up numbers", [PY, "tests/benchmark_rules.py"]),
        ("backup", "save chips", [PY, "tests/backup.py"]),
        ("compat", "compatibility list", [PY, "tools/compat.py", "--check"]),
    ]
    cargo = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    target = os.environ.get("CARGO_TARGET_DIR") or os.path.expanduser("~/.cache/nds-nx/ws-test")
    found += [("rust-core", "Rust: the core", [cargo, "test", "-p", "nds-core", "--target-dir", target]),
              ("rust-build", "Rust: nds-build", [cargo, "test", "-p", "nds-build", "--no-default-features", "--target-dir", target])]
    if full or seeds:
        found += [("fuzz-more", "fuzzing, seeds 5-32", [PY, "tests/fuzz.py", "--seeds", "5-32", "--jobs", JOBS, *to("fuzz-more", "--out")]),
                  ("fuzz-off", "fuzzing, optimisations off, each and all", [PY, "tests/fuzz.py", "--seeds", "1-4", "--matrix", "short", "--jobs", JOBS, *to("fuzz-off", "--out")])]
    if seeds:
        found += [("fuzz-matrix", "fuzzing, every set of optimisations off", [PY, "tests/fuzz.py", "--seeds", "1-4", "--matrix", "all", "--jobs", JOBS, *to("fuzz-matrix", "--out")])]
        found += [("fuzz-new", "fuzzing, new seeds " + seeds, [PY, "tests/fuzz.py", "--seeds", seeds, "--jobs", JOBS, *to("fuzz-new", "--out")]),
                  ("props-new", "properties, new seeds " + seeds, [PY, "tests/props.py", "--seeds", seeds]),
                  ("repeat-new", "the same C++, new seeds " + seeds, [PY, "tests/repeat.py", "--seeds", seeds])]
    return found


def cases(text, cargo=False):
    """What a check's output says it ran: {run, failed, skipped, incomplete}, or None where it does not say."""
    said = [] if cargo else re.findall(r"^cases: (.*)$", text, re.M)
    if said:
        n = dict.fromkeys(("run", "failed", "skipped", "incomplete"), 0)
        n.update((k, int(v)) for v, k in re.findall(r"(\d+) (run|failed|skipped|incomplete)", said[-1]))
        return n
    rust = cargo and re.findall(r"^test result: .*? (\d+) passed; (\d+) failed; (\d+) ignored", text, re.M)
    if rust:
        ok, bad, ignored = (sum(int(r[k]) for r in rust) for k in range(3))
        return {"run": ok + bad, "failed": bad, "skipped": ignored, "incomplete": 0}
    return None


def run(cmd, limit):
    """(exit code, output); a command past its limit is stopped with all it started."""
    try:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                             start_new_session=os.name != "nt")
    except OSError as e:
        return 127, str(e)
    try:
        text = p.communicate(timeout=limit)[0]
        return p.returncode, text
    except subprocess.TimeoutExpired:
        if os.name == "nt":                             # (with what it started: they hold its output open)
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL)
        text = p.communicate()[0]
        return 124, "%s\nstopped: it took longer than %d s" % (text, limit)


STATES = ("ERROR", "FAIL", "EMPTY", "PARTIAL", "KNOWN", "PASS")
BAD = ("ERROR", "FAIL")


def expected():
    with open(os.path.join(ROOT, "tests", "known.json"), encoding="utf-8") as f:
        return json.load(f)


def unlike(name, n, seeds, known):
    """What is not as tests/known.json has it for this check, or None."""
    got = {k: n[k] for k in ("incomplete", "skipped")}
    if seeds:                                           # (33, 33-64, 33,40-41: tried for the first time)
        parts = [list(map(int, p.split("-"))) for p in seeds.split(",")]
        count = sum(p[-1] - p[0] + 1 for p in parts)
        most = {k: known.get(name, {}).get(k + ", at most a seed on average", 0) * count for k in got}
        return None if all(got[k] <= most[k] for k in got) else "%s, and at most %s for these seeds" % (got, most)
    may = known.get(name, [{"incomplete": 0, "skipped": 0}])
    return None if any(all(got[k] == m[k] for k in got) for m in may) else "%s, and tests/known.json has %s" % (got, " or ".join(map(str, [{k: m[k] for k in got} for m in may])))


def judge(name, code, n, seeds=None, known=None):
    """(the state, why)."""
    if code in (124, 127) or code < 0:
        return "ERROR", "it did not come to its end: exit code %d" % code
    if n is None:
        return "ERROR", "it does not say how many cases it ran"
    if n["failed"]:
        return "FAIL", "" if code else "it counts failures, and its exit code is 0"
    if code:
        return "ERROR", "exit code %d, and no case that failed" % code
    if not n["run"]:
        return ("EMPTY", "") if name in MAY_BE_EMPTY else ("ERROR", "it ran no case")
    why = unlike(name, n, seeds, expected() if known is None else known)
    if why:
        return "FAIL", "not compared or left out: " + why
    return "PARTIAL" if n["incomplete"] else "KNOWN" if n["skipped"] else "PASS", ""


def one(check, limit):
    name, what, cmd = check
    t = time.monotonic()
    code, text = run(cmd, limit)
    text, n = text.strip(), cases(text, cargo=name.startswith("rust-"))
    seeds = cmd[cmd.index("--seeds") + 1] if name.endswith("-new") else None
    state, why = judge(name, code, n, seeds)
    text += "\n" + why if why else ""
    return {"name": name, "what": what, "seeds": seeds, "state": state, "why": why, "code": code, "cases": n,
            "built": not re.search(r":\d+: (fatal )?error: |ld returned", text),     # (a compiler's error: what it ran did not come to be)
            "seconds": round(time.monotonic() - t, 1),
            "command": " ".join(["python" if x == PY else os.path.basename(x) if k == 0 else x for k, x in enumerate(cmd)]), "text": text}


def show(r):
    n = r["cases"]
    count = "cases not known" if n is None else ", ".join(
        ["%d run" % n["run"]] + ["%d %s" % (n[k], k) for k in ("failed", "skipped", "incomplete") if n[k]])
    last = [x for x in r["text"].splitlines() if not x.startswith("cases: ")][-1:] or [""]
    print("== %s\n   %s  %.0f s  %s  %s" % (r["what"], r["state"], r["seconds"], count, last[0][:150]), flush=True)
    if r["state"] in BAD:
        print("\n".join("   | " + ln for ln in r["text"].splitlines()[-40:]))
        print("   again: python tests/check.py --only %s%s" % (r["name"], " --seeds " + r["seeds"] if r["seeds"] else ""), flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--nightly", type=int, metavar="N")
    ap.add_argument("--seeds", help="those of fuzz-new, props-new and repeat-new, with --only")
    ap.add_argument("--only", default="")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--together", type=int, default=1)
    ap.add_argument("--limit", type=float, default=3600)
    ap.add_argument("--out")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")      # (a console that cannot show some check's letters)
    out = os.path.abspath(a.out) if a.out else None
    if a.nightly is not None and a.nightly < 1:
        ap.error("--nightly: the first lot is 1")
    seeds = a.seeds or (new_seeds(a.nightly) if a.nightly else None)
    every = checks(True, out, seeds or new_seeds(1))
    if a.list:
        print("\n".join("%-14s %s" % c[:2] for c in every))
        return 0
    only = [x for x in a.only.split(",") if x] or (list(PUSH) if a.push else [])
    unknown = [x for x in only if x not in [c[0] for c in every]]
    if unknown:
        ap.error("no such check: %s (--list)" % ", ".join(unknown))
    todo = [c for c in every if c[0] in only] if only else checks(a.full, out, seeds)
    if not os.environ.get("NDS_CORE_DIR") and os.path.exists(os.path.join(ROOT, "core", "bin", "nds-core")):
        old = ci.old_core()                             # (it would be green or red for what is not there any more)
        if old:
            print(old)
            return 1
    if seeds:
        print("new seeds: %s" % seeds, flush=True)
    results = []
    with concurrent.futures.ThreadPoolExecutor(max(1, a.together)) as ex:
        for f in concurrent.futures.as_completed([ex.submit(one, c, a.limit) for c in todo]):
            results.append(f.result())
            show(results[-1])
    results.sort(key=lambda r: [c[0] for c in todo].index(r["name"]))
    if a.json:
        with open(a.json, "w", encoding="utf-8", newline="\n") as f:
            json.dump([{k: v for k, v in r.items() if k != "text"} for r in results], f, indent=1)
    by = {s: [r["what"] for r in results if r["state"] == s] for s in STATES}
    bad = [w for s in BAD for w in by[s]]
    print("\n%d checks, %d of them without a failure: %s" % (len(results), len(results) - len(bad), ", ".join("%d %s" % (len(by[s]), s) for s in reversed(STATES) if by[s])))
    for s in STATES[:-1]:
        if by[s]:
            print("  %-8s %s" % (s, ", ".join(by[s])))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
