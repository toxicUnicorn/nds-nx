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
that ran none is EMPTY: not a failure where nothing has to be there (the kept cases of the fuzzing), and not a pass.
Needs what the checks need (Linux or WSL: g++, CMake, Ninja, core/bin/nds-core, cargo for the Rust part; a check
whose tool is missing fails, it is not left out). Whole games are checked elsewhere (tools/validate.py, with the
cartridges, which are not in the repository), and the Windows installer on a machine to throw away
(tests/installer.py, in GitHub's release check). Each check's last lines are shown when it fails; exit 1 if any did."""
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
        ("code", "code changed in memory", [PY, "tests/code_changes.py"]),
        ("functions", "the functions found, against a known map", [PY, "tests/functions.py", *to("functions", "--out")]),
        ("optimisations", "each optimisation on small programs", [PY, "tests/optimisations.py", *to("optimisations", "--out")]),
        ("fuzz", "fuzzing, seeds 1-4", [PY, "tests/fuzz.py", "--seeds", "1-4", "--jobs", JOBS, *to("fuzz", "--out")]),
        ("fuzz-kept", "fuzzing, kept cases", [PY, "tests/fuzz.py", "--regressions"]),
        ("validate", "validate.py's verdicts", [PY, "tests/validate_status.py"]),
        ("logs", "switch_logs.py", [PY, "tests/switch_logs.py"]),
        ("sessions", "sessions and repro.py", [PY, "tests/sessions.py"]),
        ("display", "the Switch's renderer, without a GPU", [PY, "tests/display.py"]),
        ("scenes", "2D colours, 3D jobs and their pace", [PY, "tests/scenes.py", *to("scenes", "--out")]),
        ("props", "properties, seed 1", [PY, "tests/props.py"]),
        ("repeat", "the same C++ on any number of threads", [PY, "tests/repeat.py"]),
        ("harness", "the checks themselves", [PY, "tests/harness.py"]),
        ("installer", "the package, and the installer's check itself", [PY, "tests/installer.py", "--self"]),
        ("workloads", "the programs that measure speed", [PY, "tests/workloads.py"]),
        ("bench", "benchmark.py's rules, on made-up numbers", [PY, "tests/benchmark_rules.py"]),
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


def one(check, limit):
    name, what, cmd = check
    t = time.monotonic()
    code, text = run(cmd, limit)
    text, n = text.strip(), cases(text, cargo=name.startswith("rust-"))
    state = "PASS" if code == 0 and not (n and n["failed"]) else "FAIL"
    if code == 0 and state == "FAIL":
        text += "\nit counts failures, and its exit code is 0"
    if state == "PASS" and (n is None or not n["run"]):
        state = "EMPTY" if n and name in MAY_BE_EMPTY else "FAIL"
        text += "\nit does not say how many cases it ran" if n is None else "" if state == "EMPTY" else "\nit ran no case"
    return {"name": name, "what": what, "seeds": cmd[cmd.index("--seeds") + 1] if name.endswith("-new") else None, "state": state, "code": code, "cases": n,
            "built": not re.search(r":\d+: (fatal )?error: |ld returned", text),     # (a compiler's error: what it ran did not come to be)
            "seconds": round(time.monotonic() - t, 1),
            "command": " ".join(["python" if x == PY else os.path.basename(x) if k == 0 else x for k, x in enumerate(cmd)]), "text": text}


def show(r):
    n = r["cases"]
    count = "cases not known" if n is None else ", ".join(
        ["%d run" % n["run"]] + ["%d %s" % (n[k], k) for k in ("failed", "skipped", "incomplete") if n[k]])
    last = [x for x in r["text"].splitlines() if not x.startswith("cases: ")][-1:] or [""]
    print("== %s\n   %s  %.0f s  %s  %s" % (r["what"], r["state"], r["seconds"], count, last[0][:150]), flush=True)
    if r["state"] == "FAIL":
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
    bad, empty = ([r["what"] for r in results if r["state"] == s] for s in ("FAIL", "EMPTY"))
    print("\n%d of %d checks pass%s%s" % (len(results) - len(bad) - len(empty), len(results),
                                          "; nothing to run: " + ", ".join(empty) if empty else "",
                                          "; failed: " + ", ".join(bad) if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
