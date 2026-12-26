"""Which lines and branches of this repository the checks run: Rust, C++ and Python, one report.

    python3 tests/cover.py [--full] [--out DIR]       measured: tests/check.py run with everything instrumented
    python3 tests/cover.py --report DIR               the report again, from the data a run left in DIR
    python3 tests/cover.py --compare A.json B.json    what one report covers and another does not

Linux or WSL, with what tests/check.py needs, and gcov (GCC's own), Python's venv and rustup (llvm-tools). The
checks and their seeds are tests/check.py's; nothing in them knows that it is measured. DIR (~/.cache/nds-nx/cover)
gets report.json, report.md and the data; the instrumented programs are built apart from the ordinary ones.

  Rust     rustc's own instrumentation: lines, functions and branches (a condition's two ways; the option for them is not
           yet stable: RUSTC_BOOTSTRAP, for the programs measured here alone). Unit tests' own code is left out: what
           follows #[cfg(test)] in a file, and the files that only a test build has (prop.rs, testing.rs ...).
  C++      gcov: lines and branches (not those of exceptions) of ndskit/runtime, platform and tests, as built into the
           checks' programs. The code made from cartridges is built the same way, but is not in the report; the
           runtime's inline functions that it calls are.
  Python   coverage.py: lines and branches, the processes the checks start included.

A line that ran is not a line whose result was checked: this says what no check can have looked at, not what is
right. Code nothing here can build (deko3d, SDL, the window) is "not measured", neither 0% nor 100%. The report
says INCOMPLETE when a check failed (a program that crashed leaves no data) or when a file of data is missing.
tests/cover/two.* are measured every time: one of their two ways runs, and the report must say so, or there is
no report. There is no threshold: the exit code is 1 only for a run or data that cannot be trusted."""
import argparse
import collections
import concurrent.futures
import glob
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "tests", "cover")
CACHE = os.path.expanduser("~/.cache/nds-nx")
COVERAGE = "7.18.0"                                     # coverage.py's version
MARK = ".nds-nx-cover"                                  # in a folder of this tool's own: it may be emptied
SEEDS = {False: "1-4", True: "1-4, 5-32, 1-4 with --off all"}
FIXTURE = {"tests/cover/two.py": (6, 7), "tests/cover/two.cpp": (4, 5), "tests/cover/two.rs": (4, 6)}   # (ran, did not)
EXTENSIONS = {"rust": (".rs",), "c++": (".cpp", ".h", ".c"), "python": (".py",)}


def sh(*cmd, **more):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **more).stdout


def cargo_env(d):
    e = dict(os.environ, RUSTFLAGS="-Cinstrument-coverage -Zcoverage-options=branch", RUSTC_BOOTSTRAP="1", CARGO_TARGET_DIR=os.path.join(CACHE, "cover-target"),
             LLVM_PROFILE_FILE=os.path.join(d, "rust", "%m-%p.profraw"))
    e["PATH"] = os.path.expanduser("~/.cargo/bin") + os.pathsep + e["PATH"]
    return e


def llvm(name):
    p = os.path.join(sh("rustc", "--print", "sysroot", env=cargo_env("")).strip(), "lib", "rustlib", "x86_64-unknown-linux-gnu", "bin", name)
    return p if os.path.exists(p) else sys.exit("%s is not there: rustup component add llvm-tools" % name)


def python():
    """A Python of our own with coverage.py in it, at the version above."""
    d = os.path.join(CACHE, "cover-venv-" + COVERAGE)
    exe = os.path.join(d, "bin", "python")
    if not os.path.exists(os.path.join(d, "ready")):
        shutil.rmtree(d, ignore_errors=True)
        sh(sys.executable, "-m", "venv", d)
        sh(exe, "-m", "pip", "install", "-q", "coverage==" + COVERAGE)
        open(os.path.join(d, "ready"), "w").close()
    return exe


def versions():
    return {"rustc": sh("rustc", "--version", env=cargo_env("")).split()[1], "gcc": sh("g++", "-dumpfullversion").strip(),
            "python": sys.version.split()[0], "coverage.py": COVERAGE}


def ours():
    """The repository's own files, by language: tracked, or new and not ignored."""
    names = sorted(set(sh("git", "ls-files", "-co", "--exclude-standard", cwd=ROOT).split("\n")))
    names = [n for n in names if n and os.path.exists(os.path.join(ROOT, n)) and not n.startswith(("legacy/", "baseline/"))]
    return {lang: [n for n in names if n.endswith(ext)] for lang, ext in EXTENSIONS.items()}


def measure(d, full, together):
    """The checks run, instrumented; what they leave is in d."""
    if os.path.isdir(d) and os.listdir(d) and not os.path.exists(os.path.join(d, MARK)):
        sys.exit("%s is not empty, and is not a folder of this tool's: another --out" % d)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    open(os.path.join(d, MARK), "w").close()
    for x in ("rust", "c++", "python", "work"):
        os.makedirs(os.path.join(d, x))
    py, env = python(), cargo_env(d)
    gxx = shutil.which("g++") or sys.exit("no g++")
    print("instrumented programs ...", flush=True)
    quiet = dict(env, LLVM_PROFILE_FILE=os.path.join(d, "work", "build-%p.profraw"))        # (build scripts' own)

    def programs():
        """Every program with our Rust in it: what llvm-cov reads the code's map from."""
        subprocess.run(["cargo", "build", "-q", "--release", "-p", "nds-core", "-p", "nds-nx", "--no-default-features"], cwd=ROOT, env=quiet, check=True)
        found = [os.path.join(env["CARGO_TARGET_DIR"], "release", x) for x in ("nds-core", "nds-nx")]
        for p in ("nds-core", "nds-build"):
            said = sh("cargo", "test", "-q", "-p", p, *(["--no-default-features"] if p != "nds-core" else []), "--no-run", "--message-format=json", cwd=ROOT, env=quiet)
            found += [m["executable"] for m in map(json.loads, filter(None, said.split("\n"))) if m.get("executable") and m.get("profile", {}).get("test")]
        two = os.path.join(d, "work", "two-rs")
        subprocess.run(["rustc", "-Cinstrument-coverage", "-Zcoverage-options=branch", os.path.join(HERE, "two.rs"), "-o", two], env=quiet, check=True)
        return sorted(set(found)) + [two]
    rust = programs()
    core = os.path.join(d, "work", "bin")
    os.makedirs(core)
    shutil.copy(rust[[os.path.basename(x) for x in rust].index("nds-core")], core)
    done = os.path.join(d, "work", "exit.o")
    subprocess.run(["gcc", "-c", os.path.join(HERE, "exit.c"), "-o", done], check=True)
    shim = os.path.join(d, "work", "shim")
    os.makedirs(shim)
    with open(os.path.join(HERE, "g++")) as f, open(os.path.join(shim, "g++"), "w", newline="\n") as g:
        g.write(f.read().replace("\r", ""))
    os.chmod(os.path.join(shim, "g++"), 0o755)
    rc = os.path.join(d, "work", "coveragerc")
    with open(rc, "w") as f:
        f.write("[run]\nbranch = True\nparallel = True\ndata_file = %s\nsource = %s\npatch = subprocess, _exit\n"
                "concurrency = multiprocessing, thread\n[report]\ninclude_namespace_packages = True\n"
                % (os.path.join(d, "python", "data"), "".join("\n    " + os.path.join(ROOT, x) for x in ("ndskit", "tools", "tests"))))
    env.update(NDS_CORE_DIR=core, NDS_COVER_GXX=gxx, NDS_COVER_DIR=os.path.join(d, "c++"), NDS_COVER_EXIT=done,
               GCOV_PREFIX=os.path.join(d, "c++"), PATH=shim + os.pathsep + env["PATH"])
    cover = [py, "-m", "coverage", "run", "--rcfile", rc]
    subprocess.run([rust[-1]], env=env, check=True)
    subprocess.run([*cover, os.path.join(HERE, "two.py")], env=env, cwd=ROOT, check=True)
    two = os.path.join(d, "work", "two")
    subprocess.run(["g++", "-O0", os.path.join(HERE, "two.cpp"), "-o", two], env=env, check=True)
    subprocess.run([two], env=env, check=True)
    results = os.path.join(d, "checks.json")
    code = subprocess.run([*cover, "tests/check.py", "--together", str(together), "--out", os.path.join(d, "work", "checks"), "--json", results,
                           *(["--full"] if full else [])], env=env, cwd=ROOT).returncode
    data = sorted(os.path.relpath(os.path.join(b, n), d) for x in ("rust", "c++", "python") for b, _, ns in os.walk(os.path.join(d, x)) for n in ns)
    with open(os.path.join(d, "run.json"), "w") as f:
        json.dump({"commit": sh("git", "rev-parse", "HEAD", cwd=ROOT).strip(), "changed": bool(sh("git", "status", "--porcelain", cwd=ROOT).strip()),
                   "command": "python3 tests/cover.py" + (" --full" if full else ""), "seeds": SEEDS[full], "versions": versions(),
                   "rust": rust, "exit": code, "data": data}, f, indent=1)


def rust_lines(d, info):
    raw = sorted(glob.glob(os.path.join(d, "rust", "*.profraw")))
    listed, merged = os.path.join(d, "work", "profraw.txt"), os.path.join(d, "work", "rust.profdata")
    with open(listed, "w") as f:
        f.write("\n".join(raw))
    sh(llvm("llvm-profdata"), "merge", "-sparse", "-f", listed, "-o", merged)
    first, *rest = info["rust"]
    text = sh(llvm("llvm-cov"), "export", "-format=lcov", "-instr-profile", merged, first, *(x for r in rest for x in ("-object", r)))
    files, name = {}, None
    ways, functions, at = collections.defaultdict(dict), collections.defaultdict(dict), {}
    for line in text.split("\n"):
        if line.startswith("SF:"):
            name, at = os.path.relpath(os.path.join(ROOT, line[3:]), ROOT), {}
            files.setdefault(name, {})
        elif line.startswith("FN:"):                    # (a function for several types is several: its line is what they share)
            n, f = line[3:].split(",", 1)
            at[f] = int(n)
            functions[name].setdefault(int(n), False)
        elif line.startswith("FNDA:"):
            c, f = line[5:].split(",", 1)
            functions[name][at[f]] |= int(c) > 0
        elif line.startswith("BRDA:"):
            n, block, k, c = line[5:].split(",")
            ways[name][int(n), int(block), int(k)] = ways[name].get((int(n), int(block), int(k)), False) or c not in ("-", "0")
        elif line.startswith("DA:"):
            n, c = line[3:].split(",")[:2]
            files[name][int(n)] = files[name].get(int(n), 0) + int(c)
    out = {}
    for name, lines in files.items():
        if name.startswith(("..", "/")) or name in tests_alone():
            continue
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            tests = next((k for k, x in enumerate(f, 1) if x.strip() == "#[cfg(test)]"), 1 << 30)
        by = collections.defaultdict(list)
        for (n, _, _), taken in sorted(ways[name].items()):
            if n < tests:
                by[n].append(taken)
        out[name] = ({n: c > 0 for n, c in lines.items() if n < tests}, dict(by))
        FUNCTIONS[name] = [ran for n, ran in functions[name].items() if n < tests]
    return out


FUNCTIONS = {}                                          # {file: [whether each of its functions ran]}


def tests_alone():
    """The Rust files that only a build of the tests has: `#[cfg(test)] mod x;`."""
    out = set()
    for name in ours()["rust"]:
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            text = f.read()
        for path, mod in re.findall(r'#\[cfg\((?:all\()?test\b[^\n]*\]\s*(?:#\[path = "([^"]+)"\]\s*)?(?:pub(?:\([^)]*\))? )?mod (\w+);', text):
            out.add(os.path.normpath(os.path.join(os.path.dirname(name), path or mod + ".rs")).replace(os.sep, "/"))
    return out


def gcov(job):
    """gcov's account of some files of data: {file: {line: {how many branches: [taken]}}} and of what it could not read."""
    folder, names = job
    p = subprocess.run(["gcov", "--json-format", "--stdout", "-b", *names], cwd=folder, capture_output=True, text=True)
    out, fns, bad = {}, {}, [x for x in p.stderr.split("\n") if x.strip()]
    if p.returncode:
        bad.append("exit code %d for %s" % (p.returncode, ", ".join(names)))
    for text in p.stdout.split("\n"):
        if not text.startswith("{"):
            continue
        unit = json.loads(text)
        for f in unit["files"]:
            name = os.path.relpath(os.path.join(unit["current_working_directory"], f["file"]), ROOT)
            if name.startswith(".."):
                continue
            lines = out.setdefault(name, {})
            for g in f["functions"]:
                key = name, g["start_line"]
                fns[key] = fns.get(key, False) or g["execution_count"] > 0
            for ln in f["lines"]:
                ways = [b["count"] > 0 for b in ln["branches"] if not b["throw"]]
                ran, by = lines.setdefault(ln["line_number"], [False, {}])
                lines[ln["line_number"]][0] = ran or ln["count"] > 0
                old = by.get(len(ways), [False] * len(ways))
                by[len(ways)] = [x or y for x, y in zip(old, ways)]
    return out, fns, bad


def cpp_lines(d):
    base = os.path.join(d, "c++")
    folders, bad, noted = collections.defaultdict(list), [], set()
    for b, _, names in os.walk(base):
        noted |= {os.path.join(b, n[:-5]) for n in names if n.endswith(".gcno")}
        for n in sorted(names):
            if n.endswith(".gcda"):
                folders[b].append(n)
    jobs = [(b, ns[k:k + 20]) for b, ns in sorted(folders.items()) for k in range(0, len(ns), 20)]
    total, functions = {}, {}
    with concurrent.futures.ProcessPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as ex:
        for out, fns, said in ex.map(gcov, jobs):
            bad += said
            for key, ran in fns.items():
                functions[key] = functions.get(key, False) or ran
            for name, lines in out.items():
                mine = total.setdefault(name, {})
                for n, (ran, by) in lines.items():
                    x = mine.setdefault(n, [False, {}])
                    x[0] = x[0] or ran
                    for size, ways in by.items():
                        x[1][size] = [p or q for p, q in zip(x[1].get(size, [False] * size), ways)]
    # an object built and never part of a run program: no data, and that has to be said
    idle = sorted(p for p in noted if not os.path.exists(p + ".gcda"))
    for (name, _), ran in functions.items():
        FUNCTIONS.setdefault(name, []).append(ran)
    # (one line built in several ways, NDS_CHECKED or not: the way with the most branches stands for it)
    return {name: ({n: ran for n, (ran, _) in lines.items()},
                   {n: by[max(by)] for n, (_, by) in lines.items() if max(by)}) for name, lines in total.items()}, bad, idle


def python_lines(d):
    data = os.path.join(d, "work", "data")              # (combine looks for files of this same name)
    rc, py = os.path.join(d, "work", "coveragerc"), python()
    sh(py, "-m", "coverage", "combine", "--rcfile", rc, "--keep", "--data-file", data, os.path.join(d, "python"), cwd=ROOT)
    report = os.path.join(d, "work", "python.json")
    sh(py, "-m", "coverage", "json", "--rcfile", rc, "--data-file", data, "-o", report, cwd=ROOT)
    with open(report) as f:
        files = json.load(f)["files"]
    out = {}
    for name, x in files.items():
        lines = {**dict.fromkeys(x["missing_lines"], False), **dict.fromkeys(x["executed_lines"], True)}
        ways = collections.defaultdict(list)
        for taken, key in ((True, "executed_branches"), (False, "missing_branches")):
            for a, b in x[key]:
                ways[a].append((b, taken))
        FUNCTIONS[os.path.relpath(os.path.join(ROOT, name), ROOT)] = [f["summary"]["covered_lines"] > 0 for k, f in x.get("functions", {}).items() if k]
        out[os.path.relpath(os.path.join(ROOT, name), ROOT)] = (lines, {n: [t for _, t in sorted(w)] for n, w in ways.items()})
    return out


def spans(numbers):
    """[1, 2, 3, 7] -> "1-3 7"."""
    out = []
    for n in sorted(numbers):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return " ".join("%d-%d" % (a, b) if a != b else str(a) for a, b in out)


def numbers(text):
    return {n for x in text.split() for a, _, b in [x.partition("-")] for n in range(int(a), int(b or a) + 1)}


def report(d):
    with open(os.path.join(d, "run.json")) as f:
        info = json.load(f)
    with open(os.path.join(d, "checks.json")) as f:
        checks = json.load(f)
    trouble = ["%s: %s" % (c["name"], c["state"]) for c in checks if c["state"] in ("FAIL", "ERROR")]
    if info["exit"] and not trouble:
        trouble.append("tests/check.py: exit code %d" % info["exit"])
    gone = [x for x in info["data"] if not os.path.exists(os.path.join(d, x))]
    trouble += ["data missing: %s" % x for x in gone]
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        a, b, c = ex.submit(rust_lines, d, info), ex.submit(cpp_lines, d), ex.submit(python_lines, d)
        rust, (cpp, bad, idle), py = a.result(), b.result(), c.result()
    trouble += ["gcov: " + x for x in bad]
    found = {"rust": rust, "c++": cpp, "python": py}
    out = {"complete": not trouble, "trouble": trouble, **{k: info[k] for k in ("commit", "changed", "command", "seeds", "versions")},
           "checks": checks, "files": {}, "not measured": {}, "objects never run": len(idle)}
    alone = tests_alone()
    for lang, names in ours().items():
        for name in names:
            if name in alone:                           # (tests, not what is tested)
                continue
            if name not in found[lang]:
                out["not measured"][name] = lang
                continue
            lines, ways = found[lang][name]
            x = {"language": lang, "lines": len(lines), "covered": sum(lines.values()), "missed": spans(n for n, ran in lines.items() if not ran),
                 "ran": spans(n for n, ran in lines.items() if ran)}
            if name in FUNCTIONS:
                x.update(functions=len(FUNCTIONS[name]), called=sum(FUNCTIONS[name]))
            if ways is not None:
                x.update(branches=sum(map(len, ways.values())), taken=sum(map(sum, ways.values())),
                         partly={str(n): "".join("+" if t else "-" for t in w) for n, w in sorted(ways.items()) if not all(w)})
            out["files"][name] = x
    for name, (ran, not_ran) in FIXTURE.items():        # the measure itself, measured
        x = out["files"].pop(name, None)
        if not x or ran not in numbers(x["ran"]) or not_ran not in numbers(x["missed"]) or ("branches" in x and x["taken"] * 2 != x["branches"]):
            sys.exit("%s: one of its two ways ran, and the report does not say so: %s" % (name, x))
    with open(os.path.join(d, "report.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(out, f, indent=1, sort_keys=True)
    text = page(out)
    with open(os.path.join(d, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return out, text


def percent(a, b):
    return "%5.1f%%" % (100.0 * a / b) if b else "-"


def part(name):
    """The module a file belongs to: its folder, tests' own apart."""
    return os.path.dirname(name) or "."


def page(r):
    out = ["# Coverage", "", "%s · commit %s%s" % ("complete" if r["complete"] else "**INCOMPLETE**", r["commit"][:12], ", with changes" if r["changed"] else ""), "",
           "`%s` · seeds %s · %s" % (r["command"], r["seeds"], ", ".join("%s %s" % x for x in sorted(r["versions"].items()))), ""]
    out += ["- %s" % x for x in r["trouble"][:20]] + ([""] if r["trouble"] else [])
    out += ["A line that ran is not a line whose result was checked.", "", "| Part | Lines | | Branches | | Functions | |", "|---|---:|---:|---:|---:|---:|---:|"]

    def row(title, xs):
        n, c = sum(x["lines"] for x in xs), sum(x["covered"] for x in xs)
        measured = [x for x in xs if "branches" in x]
        b, t = sum(x["branches"] for x in measured), sum(x["taken"] for x in measured)
        f, g = sum(x.get("functions", 0) for x in xs), sum(x.get("called", 0) for x in xs)
        return "| %s | %d of %d | %s | %s | %s | %d of %d | %s |" % (title, c, n, percent(c, n), "%d of %d" % (t, b) if measured else "not measured", percent(t, b), g, f, percent(g, f))
    for lang in EXTENSIONS:
        mine = {n: x for n, x in r["files"].items() if x["language"] == lang}
        out.append(row("**%s**" % lang, list(mine.values())))
        for p in sorted({part(n) for n in mine}):
            out.append(row(p, [x for n, x in mine.items() if part(n) == p]))
    out += ["", "| Check | State | Cases | Failed | Incomplete | Skipped |", "|---|---|---:|---:|---:|---:|"]
    for c in r["checks"]:
        n = c["cases"] or {}
        out.append("| %s | %s | %s | %s | %s | %s |" % (c["name"], c["state"], *(n.get(k, "?") for k in ("run", "failed", "incomplete", "skipped"))))
    total = {k: sum((c["cases"] or {}).get(k, 0) for c in r["checks"]) for k in ("run", "failed", "incomplete", "skipped")}
    out.append("| all | %d checks | %s |" % (len(r["checks"]), " | ".join(str(total[k]) for k in ("run", "failed", "incomplete", "skipped"))))
    out += ["", "| File | Lines | Branches | Lines that did not run |", "|---|---:|---:|---|"]
    for n, x in sorted(r["files"].items()):
        gap = x["missed"]
        out.append("| %s | %s | %s | %s |" % (n, percent(x["covered"], x["lines"]), percent(x["taken"], x["branches"]) if "branches" in x else "not measured",
                                              gap if len(gap) < 160 else gap[:160].rsplit(" ", 1)[0] + " ..."))
    out += ["", "Not measured: nothing here builds or loads them.", ""] + ["- %s" % n for n in sorted(r["not measured"])]
    return "\n".join(out) + "\n"


def compare(a, b):
    """What changed between two reports; None when they cannot be compared."""
    for k in ("versions", "seeds"):
        if a[k] != b[k]:
            return None, ["not to be compared: %s are %s and %s" % (k, a[k], b[k])]
    if not (a["complete"] and b["complete"]):
        return None, ["not to be compared: %s" % " and ".join(n + " is incomplete" for n, r in (("the first", a), ("the second", b)) if not r["complete"])]
    said, lost = [], 0
    old, new = a["files"], b["files"]
    gone, come = sorted(set(old) - set(new)), sorted(set(new) - set(old))
    pairs = {n: n for n in set(old) & set(new)}
    for n in gone:                                      # the same lines, run or not, under another name
        same = [m for m in come if all(old[n].get(k) == new[m].get(k) for k in ("language", "ran", "missed", "partly"))]
        if len(same) == 1:
            pairs[n] = same[0]
            come.remove(same[0])
            said.append("renamed: %s -> %s" % (n, same[0]))
        else:
            said.append("no longer there: %s" % n)
    said += ["new: %s (%d of %d lines run)" % (n, new[n]["covered"], new[n]["lines"]) for n in come]
    for n, m in sorted(pairs.items()):
        x, y = old[n], new[m]
        less, more = numbers(x["ran"]) & numbers(y["missed"]), numbers(x["missed"]) & numbers(y["ran"])
        lost += len(less)
        said += ["%s: no longer run: %s" % (m, spans(less))] if less else []
        said += ["%s: run now: %s" % (m, spans(more))] if more else []
        if not less and not more and (x["ran"], x["missed"]) != (y["ran"], y["missed"]):
            said.append("%s: its lines moved: %d of %d run, now %d of %d" % (m, x["covered"], x["lines"], y["covered"], y["lines"]))
        ways = sorted(set(x.get("partly", {}).items()) ^ set(y.get("partly", {}).items()), key=lambda z: int(z[0]))
        if ways and (x["ran"], x["missed"]) == (y["ran"], y["missed"]):
            said.append("%s: other branches taken at %s" % (m, spans({int(k) for k, _ in ways})))
    return lost, said or ["no difference"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--out", default=os.path.join(CACHE, "cover"))
    ap.add_argument("--together", type=int, default=max(1, (os.cpu_count() or 4) // 5), help="checks at once")
    ap.add_argument("--report", metavar="DIR")
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"))
    a = ap.parse_args()
    if a.compare:
        two = []
        for p in a.compare:
            with open(p, encoding="utf-8") as f:
                two.append(json.load(f))
        lost, said = compare(*two)
        print("\n".join(said))
        return 2 if lost is None else 0
    d = os.path.abspath(a.report or a.out)
    if not a.report:
        measure(d, a.full, a.together)
    r, text = report(d)
    print("\n" + text.split("| Check |")[0].rstrip() + "\n\n%s" % os.path.join(d, "report.md"))
    return 0 if r["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
