"""How fast recompiled code runs, on this computer with no window: a game converted one way or another, or two
versions of nds-nx on the same programs, or a version against a baseline kept here. (Linux or WSL; needs what
validate.py needs.) Nothing here is the Switch's speed, and no number here lets a change pass or stops it.

    python tools/benchmark.py GAME.nds [--frames 2400] [--runs 3] [--profiles DIR] [-- CORE OPTIONS ...]

The game is converted as build.py would (-O1), then again with each
set of the core's options given after --, or with its profile (profile.py's folder) when --profiles says where
they are, and each build is played --runs times, the builds in turn, with validate.py's input. What it prints:
for each build the median frames a second of its good runs (exit code 0, all the frames) and their spread, and
the checksums of the picture and of main RAM of those very runs, which say whether a build plays the game as
the first one does (an optimisation must not change them). A change inside the spread is said to be so.

    python tools/benchmark.py --commits A B [--pairs 3] [--workloads all | GAME.nds] [--json FILE] [-- CORE OPTIONS ...]

Two commits, each with its own recompiler and runtime, built apart from this folder (git archive: nothing here is
touched) with the same compiler and options. "tree" is this folder as it is, "dir:PATH" another one: neither is said
to be a commit when it differs from one. The programs are tests/workloads.py's (--workloads compute,calls: some). The
runs go AB, BA, AB..., so that a computer that warms up or is busy for a while does not always take from the same
side. --json: all of it, each run in its order. Exit code: 0 measured (slower or not), 3 not a measurement (a run
failed or was cut short, or a side's own runs differ), 4 the two do not do the same (picture or memory).

    python tools/benchmark.py --trend COMMIT [--store DIR] [--pairs 5] [--new-baseline REASON]

THE command for the baseline and the trend. The first time on a computer it measures COMMIT against itself and keeps
that in DIR as the baseline, with how much two equal builds differ here, for each workload. From then on it measures
COMMIT against the baseline's commit, both now; what looks slower is measured a second time at once, and only what
is slower again is "confirmed by repeat". Every series is kept, and the changes of all that were measured are shown.
DIR (~/.cache/nds-nx/performance) has a folder for each computer, compiler, set of options and version of the
workloads: only what is alike in all of these is compared. The baseline changes only by --new-baseline, with why:
the old one and the comparison of the two are kept with it. For a baseline that says something: a computer with
nothing else to do, on mains power, and --pairs 5 or more. On a shared machine (GitHub's) it is a trend, no gate."""
import argparse
import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
import build                                            # noqa: E402
import runenv                                           # noqa: E402
import rominfo                                          # noqa: E402
import validate                                         # noqa: E402

FORMAT = "nds-nx-benchmark 1"
OPT = "-O1"
INVALID, DIFFERS = 3, 4                                 # exit codes
MIN_PAIRS = 3                                           # fewer say nothing of a slowdown


# ---- the rules: only numbers in, only words and numbers out (tests/benchmark_rules.py) ---------------
def run_of(code, text, frames, units=None):
    """What a run of headless came to. ok: it ended well, did all its frames in some time, and all its units."""
    m = re.search(r"(\d+) frames in ([\d.]+) s.*?2D ([0-9A-F]{8}), RAM ([0-9A-F]{8})", text)
    r = {"exit": code, "frames": int(m[1]) if m else 0, "seconds": float(m[2]) if m else 0.0, "sums": [m[3], m[4]] if m else None, "ok": False}
    if code != 0:
        r["why"] = "exit code %s, %d of %d frames" % (code, r["frames"], frames)
    elif r["frames"] != frames or not frames:
        r["why"] = "%d of %d frames" % (r["frames"], frames)
    elif r["seconds"] <= 0:
        r["why"] = "no time measured"
    elif units is not None:
        import workloads
        got = workloads.peeked(text)
        r["units"] = got[1] if got else None
        r["why"] = "no work to measure" if units == 0 else "" if got and got[0] and got[1] == units else \
            "not finished: %s of %d units" % (r["units"], units)
    else:
        r["why"] = ""
    r["ok"] = not r["why"]
    return r


def compare(runs, share=None, least=0.0, same=False):
    """A's runs and B's, of one program: {state, why, a, b, ratios, change, verdict}. state: "comparable"; "invalid", when
    a run failed or a side's own runs differ; "behaviour differs", when the two do not do the same. Only the first has a
    change: B's median time against A's, in percent, more is slower. Failed runs are never left out in silence. same: the
    two are built of the same sources, and whatever is between them is the computer's doing.
    "slower" and "faster" take ranges that do not meet and medians further apart than either range is wide (and than
    the clock can tell): of three runs each, two equal builds give ranges that just miss each other one time in ten."""
    sides = {}
    for s in "AB":
        mine = [r for r in runs if r["side"] == s]
        t = [r["seconds"] for r in mine if r["ok"]]
        sides[s] = {"runs": len(mine), "failed": len(mine) - len(t), "median": round(statistics.median(t), 6) if t else None,
                    "min": min(t, default=None), "max": max(t, default=None), "sums": sorted({tuple(r["sums"]) for r in mine if r["ok"]})}
    a, b = sides["A"], sides["B"]
    out = {"state": "comparable", "why": "", "a": a, "b": b, "ratios": [], "change": None, "verdict": None}
    bad = [(s, r) for s in "AB" for r in runs if r["side"] == s and not r["ok"]]
    if bad:
        out.update(state="invalid", why="; ".join("%s: %s" % (s, r["why"]) for s, r in bad[:3]) + (" and %d more" % (len(bad) - 3) if len(bad) > 3 else ""))
    elif not a["runs"] or a["runs"] != b["runs"]:
        out.update(state="invalid", why="no pair of runs" if not a["runs"] else "%d runs of A, %d of B" % (a["runs"], b["runs"]))
    elif len(a["sums"]) > 1 or len(b["sums"]) > 1:
        out.update(state="invalid", why="the runs of %s differ from each other" % ("A" if len(a["sums"]) > 1 else "B"))
    elif a["sums"] != b["sums"]:
        what = [n for n, x, y in zip(("picture", "memory"), a["sums"][0], b["sums"][0]) if x != y]
        out.update(state="behaviour differs", why="another " + " and another ".join(what))
    if out["state"] != "comparable":
        return out
    pairs = {}
    for r in runs:
        pairs.setdefault(r["pair"], {})[r["side"]] = r["seconds"]
    if any(len(x) != 2 for x in pairs.values()):
        return dict(out, state="invalid", why="a pair with one side only")
    out["ratios"] = [round(x["B"] / x["A"], 6) for _, x in sorted(pairs.items())]
    out["change"] = round(100 * (b["median"] / a["median"] - 1), 2)
    if share is not None and share < least:
        out["verdict"] = "no measure of the CPU: %.0f%% of its time is work" % (100 * share)
    elif a["runs"] == 1:
        out["verdict"] = "one run of each: nothing known of the spread"
    elif same:
        out["verdict"] = "the same build: this is the spread"
    elif b["min"] <= a["max"] and a["min"] <= b["max"] or abs(b["median"] - a["median"]) <= max(a["max"] - a["min"], b["max"] - b["min"], 0.02):
        out["verdict"] = "within the spread"
    else:
        out["verdict"] = "slower" if out["change"] > 0 else "faster"
    return out


def noise(comparison):
    """How far apart two runs of the same build came, at most (a part of 1): of a commit against itself."""
    return max(abs(r - 1) for r in comparison["ratios"])


def slowdown(comparison, usual):
    """(state, why) of a series against the baseline. Slower means: in every pair, and by its median more than the same
    build differs from itself (`usual`) and than the clock can tell (a hundredth of a second, at both ends)."""
    c = comparison
    if c["state"] != "comparable":
        return "invalid", "%s: %s" % (c["state"], c["why"])
    if (c["verdict"] or "").startswith(("no measure", "the same build")):
        return "no conclusion", c["verdict"]
    if len(c["ratios"]) < MIN_PAIRS:
        return "no conclusion", "%d pairs are too few" % len(c["ratios"])
    by, over = statistics.median(c["ratios"]) - 1, max(usual, 0.01 / c["a"]["median"])
    if all(r > 1 for r in c["ratios"]) and by > over:
        return "possible slowdown", "%.1f%% slower, every pair of %d; the same build differs by up to %.1f%%" % (100 * by, len(c["ratios"]), 100 * over)
    if all(r < 1 for r in c["ratios"]) and -by > over:
        return "no conclusion", "%.1f%% faster (the baseline stays as it is)" % (-100 * by)
    return "no conclusion", "%+.1f%%, within what the same build differs by (%.1f%%) or not in every pair" % (100 * by, 100 * over)


def paired(comparison):
    """The change the trend shows, in percent: by the pairs, as slowdown() judges (what a busy computer adds to a whole
    while it adds to both of a pair), or None where nothing was measured."""
    return round(100 * (statistics.median(comparison["ratios"]) - 1), 2) if comparison["ratios"] else None


def confirmed(first, second=None):
    """The state after the series measured again, when there was one: (state, why) of each."""
    if first[0] != "possible slowdown" or second is None or second[0] == "invalid":
        return second if second and second[0] == "invalid" else first
    if second[0] == "possible slowdown":
        return "confirmed by repeat", "%s; again: %s" % (first[1], second[1])
    return "no conclusion", "%s; measured again it was not: %s" % (first[1], second[1])


def key_of(report):
    """What two reports must have alike for their times to be compared."""
    e, o = report["environment"], report["options"]
    return {"format": report["format"], "machine": e["machine"], "cpu": e["cpu"], "cpus": e["cpus"], "compiler": e["compiler"], "options": o,
            "programs": {w["name"]: [w["version"], w["sha256"], w["frames"]] for w in report["programs"]}}


def unlike(one, other):
    """Why the times of two reports are not to be compared: the keys that differ (none: they are)."""
    return [k for k in one if one[k] != other.get(k)]


def trend(entries):
    """entries: [(commit, {workload: (change in %, state)})], the oldest first. {workload: {"steps": [(commit, change
    against the baseline, against the entry before, state)], "since": the commit a slowdown is confirmed from on, up to
    the last entry, or None}}. Each workload by itself: one that is faster does not make up for one that is slower."""
    out = {}
    for name in sorted({w for _, x in entries for w in x}):
        steps, since, before = [], None, None
        for commit, x in entries:
            if name not in x:
                continue
            change, state = x[name]
            step = None if None in (change, before) else round(100 * ((100 + change) / (100 + before) - 1), 2)
            steps.append((commit, change, step, state))
            since = (since or commit) if state == "confirmed by repeat" else None
            before = change if change is not None else before
        out[name] = {"steps": steps, "since": since}
    return out


def message(name, base, commit, state, why, comparison):
    """What is said of a slowdown: both commits, the workload, the spread, and how to see it again."""
    a, b = comparison["a"], comparison["b"]
    return "%s: %s, %s against %s: %s\n    A %.2f s (%.2f-%.2f), B %.2f s (%.2f-%.2f)\n    again: python tools/benchmark.py --commits %s %s --workloads %s --pairs %d" % (
        name, state, commit[:12], base[:12], why, a["median"], a["min"], a["max"], b["median"], b["min"], b["max"], base[:12], commit[:12], name, max(5, a["runs"]))


SOMEONE = re.compile(r"/home/|/Users/|/mnt/[a-z]/|/root/|/tmp/|[A-Za-z]:\\\\?[A-Za-z]")


def written(report):
    """A report as text; one that holds a path of someone's computer is not written."""
    text = json.dumps(report, indent=1) + "\n"
    if SOMEONE.search(text):
        raise ValueError("a path in the report: %s" % text[max(0, SOMEONE.search(text).start() - 60):][:100])
    return text


# ---- measuring -----------------------------------------------------------------------------------
def output(*cmd, **more):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **more).stdout.strip()


def digest_of(root):
    """Of the sources a build is made of: what a folder that is no commit is known by."""
    h = hashlib.sha256()
    for top in ("core", "ndskit/runtime", "platform/headless"):
        for folder, dirs, files in os.walk(os.path.join(root, top)):
            dirs[:] = sorted(d for d in dirs if d not in ("bin", "target", "__pycache__"))
            for f in sorted(files):
                path = os.path.join(folder, f)
                h.update(os.path.relpath(path, root).replace(os.sep, "/").encode() + b"\0")
                with open(path, "rb") as x:
                    h.update(x.read().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def side(spec, work):
    """(what the report says of it, its folder): a commit's sources, taken out into `work`; or a folder as it is."""
    if spec == "tree" or spec.startswith("dir:"):
        root = ROOT if spec == "tree" else os.path.abspath(spec[4:])
        said = {"commit": None, "tree": "the working tree" if spec == "tree" else "a folder", "sources": digest_of(root), "based_on": None, "changed": None}
        if spec == "tree":
            try:
                said["based_on"] = output("git", "rev-parse", "HEAD", cwd=ROOT)
                said["changed"] = bool(output("git", "status", "--porcelain", cwd=ROOT))
            except (subprocess.CalledProcessError, OSError):
                pass                                    # (git cannot say: then nothing is said)
            if said["changed"] is False:
                said["commit"] = said["based_on"]
        return said, root
    try:
        commit = output("git", "rev-parse", "--verify", "--end-of-options", spec + "^{commit}", cwd=ROOT)
    except subprocess.CalledProcessError as e:
        sys.exit("%s: no commit git knows here (%s)" % (spec, e.stderr.strip().splitlines()[-1] if e.stderr.strip() else "no word why"))
    root = os.path.join(work, "commits", commit)
    if not os.path.isdir(root):
        part = root + ".part"
        shutil.rmtree(part, ignore_errors=True)
        os.makedirs(part)
        tar = subprocess.run(["git", "archive", "--format=tar", commit], cwd=ROOT, check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", part], input=tar, check=True)
        os.replace(part, root)
    return {"commit": commit, "tree": None, "sources": digest_of(root), "based_on": None, "changed": False}, root


def recompiler(root, sources, work):
    """The recompiler of those sources, built from them once."""
    exe = os.path.join(work, "cores", sources, "nds-core")
    if not os.path.exists(exe):
        cargo = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
        target = os.path.join(work, "cargo")
        subprocess.run([cargo, "build", "--release", "--locked", "-q", "-p", "nds-core", "--target-dir", target], cwd=root, check=True)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        shutil.copy2(os.path.join(target, "release", "nds-core"), exe + ".part")
        os.replace(exe + ".part", exe)
    return exe


def headless(core, root, rom, folder, options, jobs):
    """The program, recompiled and built with that runtime; what an earlier build left is made anew where it differs."""
    code = os.path.join(folder, "code")
    subprocess.run([core, "recompile", rom, "--out", code, "--jobs", str(jobs), *options], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(root, "platform", "headless"), "-B", os.path.join(folder, "build"),
                    "-DRECOMP_DIR=" + code, "-DOPT=" + OPT, "-DCMAKE_BUILD_TYPE=None"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["ninja", "-C", os.path.join(folder, "build"), "-j", str(jobs)], check=True, stdout=subprocess.DEVNULL)
    return os.path.join(folder, "build", "headless")


def environment(machine):
    cpu = platform.processor() or platform.machine()
    try:
        with open("/proc/cpuinfo") as f:
            cpu = next((x.split(":", 1)[1].strip() for x in f if x.startswith("model name")), cpu)
    except OSError:
        pass
    if not machine:                                     # (a class of computers, not a name of one)
        machine = "github-%s" % os.environ.get("ImageOS", "hosted") if os.environ.get("GITHUB_ACTIONS") else "own"
    return {"machine": machine, "cpu": cpu, "cpus": os.cpu_count(), "system": "%s %s" % (platform.system(), platform.machine()),
            "compiler": output("g++", "--version").splitlines()[0]}


def programs(what, frames):
    """[{name, version, sha256, units, frames, keys, rom: its bytes}] of --workloads: a game, or some of the workloads."""
    import workloads
    if what.endswith(".nds"):
        with open(what, "rb") as f:
            rom = f.read()
        sha = hashlib.sha256(rom).hexdigest()           # (its name is the player's business: a report has this alone)
        return [{"name": "cartridge-" + sha[:12], "version": 0, "sha256": sha, "units": None, "frames": frames, "keys": validate.presses(frames), "rom": rom}]
    names = list(workloads.WORKLOADS) if what == "all" else what.split(",")
    unknown = [n for n in names if n not in workloads.WORKLOADS]
    if unknown:
        sys.exit("no such workload: %s (%s)" % (", ".join(unknown), ", ".join(workloads.WORKLOADS)))
    out = []
    for n in names:
        rom = workloads.cartridge(n)
        out.append({"name": n, "version": workloads.VERSION, "sha256": hashlib.sha256(rom).hexdigest(), "units": workloads.WORKLOADS[n].units,
                    "frames": workloads.frames(n), "keys": "", "rom": rom})
    return out


def play(exe, rom, p, folder, **env):
    import workloads
    os.makedirs(folder, exist_ok=True)
    for f in os.listdir(folder):                        # (no save of the run before: each starts as the first)
        if f.endswith(".sav"):
            os.remove(os.path.join(folder, f))
    try:
        r = subprocess.run([exe, rom, str(p["frames"]), *([p["keys"]] if p["keys"] else [])], capture_output=True, text=True, timeout=600,
                           env=runenv.clean(NDS_OUT=folder, NDS_2D_THREADS="0", NDS_PEEK=workloads.PEEK, **env))
        code, text = r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        code, text = "hangs", ""
    return run_of(code, text, p["frames"], p["units"]), text


def measure(specs, what, pairs, a):
    """The report of a series: the two sides built, then their runs in turn."""
    import workloads
    options = [os.path.basename(x) if "/" in x or "\\" in x else x for x in a.core]
    report = {"format": FORMAT, "date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
              "environment": environment(a.machine), "options": {"build": OPT, "2d_threads": 0, "core": options}, "sides": {}, "pairs": pairs, "programs": [], "runs": []}
    chosen, exes = programs(what, a.frames), {}
    for s, spec in zip("AB", specs):
        said, root = side(spec, a.work)
        report["sides"][s] = said
        core = recompiler(root, said["sources"], a.work)
        for p in chosen:
            rom = os.path.join(a.work, "programs", p["sha256"] + ".nds")
            os.makedirs(os.path.dirname(rom), exist_ok=True)
            with open(rom, "wb") as f:
                f.write(p["rom"])
            # (a folder for each side, also of the same sources: the two are built apart; and for each place these lie in)
            what_ = "\0".join([p["sha256"], root, *a.core])
            folder = os.path.join(a.work, "builds", "%s-%s-%s" % (s, said["sources"][:16], hashlib.sha256(what_.encode()).hexdigest()[:16]))
            exes[s, p["name"]] = headless(core, root, rom, folder, a.core, a.jobs), rom, os.path.join(folder, "run")
        print("%s: %s" % (s, name_of(said)), flush=True)
    for p in chosen:
        exe, rom, folder = exes["A", p["name"]]
        share = workloads.share(play(exe, rom, p, folder, NDS_PERF=1)[1])
        report["programs"].append({k: v for k, v in p.items() if k not in ("rom", "keys")} | {"share": share and round(share, 3)})
    for k in range(pairs):
        for p in chosen:
            for s in ("AB", "BA")[k % 2]:
                exe, rom, folder = exes[s, p["name"]]
                report["runs"].append({"n": len(report["runs"]) + 1, "program": p["name"], "pair": k + 1, "side": s, **play(exe, rom, p, folder)[0]})
    for p in report["programs"]:
        mine = [r for r in report["runs"] if r["program"] == p["name"]]
        p["comparison"] = compare(mine, p["share"], workloads.FIT if p["units"] is not None else 0.0,
                                  report["sides"]["A"]["sources"] == report["sides"]["B"]["sources"])
    return report


def name_of(said):
    if said["commit"]:
        return said["commit"][:12] + (" (the working tree)" if said["tree"] == "the working tree" else "")
    return "%s, no commit%s (sources %s)" % (said["tree"], ": %s and changes not committed" % said["based_on"][:12] if said["changed"] else "", said["sources"][:12])


def table(report):
    """The report for a person."""
    out = ["%-24s %17s %17s  %8s  %s" % ("program", "A: s (spread)", "B: s (spread)", "B's time", "")]
    for p in report["programs"]:
        c = p["comparison"]
        def times(x):
            return "-" if x["median"] is None else "%.2f (%.2f-%.2f)" % (x["median"], x["min"], x["max"])
        said = c["verdict"] if c["state"] == "comparable" else "%s: %s" % (c["state"].upper(), c["why"])
        out.append("%-24s %17s %17s  %8s  %s" % (p["name"], times(c["a"]), times(c["b"]), "-" if c["change"] is None else "%+.1f%%" % c["change"], said))
    return "\n".join(out)


def exit_code(report):
    states = [p["comparison"]["state"] for p in report["programs"]]
    return INVALID if "invalid" in states or not states else DIFFERS if "behaviour differs" in states else 0


def two_commits(a):
    report = measure(a.commits, a.rom or a.workloads, a.pairs, a)
    print(table(report))
    if a.json:
        with open(a.json, "w", encoding="utf-8", newline="\n") as f:
            f.write(written(report))
    return exit_code(report)


# ---- the baseline and the trend --------------------------------------------------------------------
def kept(folder):
    """The history's entries, in their order."""
    out = []
    for name in sorted(os.listdir(os.path.join(folder, "history"))) if os.path.isdir(os.path.join(folder, "history")) else []:
        with open(os.path.join(folder, "history", name), encoding="utf-8") as f:
            out.append(json.load(f))
    return out


def keep(path, what):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = written(what)
    with open(path + ".part", "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(path + ".part", path)


def baseline_of(report, reason, previous=None):
    """The baseline of a commit measured against itself."""
    return {"format": FORMAT, "commit": report["sides"]["A"]["commit"], "reason": reason, "key": key_of(report),
            "noise": {p["name"]: round(noise(p["comparison"]), 5) for p in report["programs"]}, "report": report, "previous": previous}


def judged(base, series):
    """{program: (state, why)} of one series or two against the baseline."""
    out = {}
    for k, report in enumerate(series):
        for p in report["programs"]:
            now = slowdown(p["comparison"], base["noise"][p["name"]])
            out[p["name"]] = confirmed(out[p["name"]], now) if k else now
    return out


def show_trend(base, entries):
    say = ["the baseline: %s (%s); the same build differs by up to %s" % (
        base["commit"][:12], base["reason"], ", ".join("%s %.1f%%" % (n, 100 * x) for n, x in base["noise"].items()))]
    for name, t in trend([(e["commit"], {n: (e["changes"][n], e["states"][n][0]) for n in e["states"]}) for e in entries]).items():
        say.append("%s%s" % (name, "   SLOWER since %s" % t["since"][:12] if t["since"] else ""))
        for commit, change, step, state in t["steps"]:
            say.append("    %s  %8s against the baseline, %8s against the one before   %s" % (
                commit[:12], "-" if change is None else "%+.1f%%" % change, "-" if step is None else "%+.1f%%" % step, state))
    return "\n".join(say)


def keep_trend(a):
    said, _ = side(a.trend, a.work)
    if a.trend == "tree" or not said["commit"]:
        sys.exit("--trend takes a commit: what is not committed belongs to no history")
    commit = said["commit"]
    # (the key before anything is built: which folder this computer's history is in)
    blank = {"format": FORMAT, "environment": environment(a.machine), "options": {"build": OPT, "2d_threads": 0, "core": []}, "programs": programs("all", 0)}
    key = key_of(blank)
    folder = os.path.join(a.store, hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12])
    path = os.path.join(folder, "baseline.json")
    base = None
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            base = json.load(f)
        if unlike(key, base["key"]):
            sys.exit("the baseline there is of another kind: %s" % ", ".join(unlike(key, base["key"])))
    if base is None or a.new_baseline:
        if a.pairs < MIN_PAIRS:
            sys.exit("a baseline takes %d pairs or more" % MIN_PAIRS)
        previous = None
        if base:
            print("== the old baseline and the new one")
            both = measure([base["commit"], commit], "all", a.pairs, a)
            print(table(both))
            previous = {"commit": base["commit"], "reason": base["reason"], "noise": base["noise"], "old_against_new": both}
        print("== %s against itself: how much the same build differs here" % commit[:12])
        report = measure([commit, commit], "all", a.pairs, a)
        print(table(report))
        if exit_code(report):
            print("no baseline: this is not a measurement")
            return INVALID
        if base:
            os.replace(path, os.path.join(folder, "baseline-until-%s.json" % commit[:12]))
        base = baseline_of(report, a.new_baseline or "the first one here", previous)
        keep(path, base)
        print(show_trend(base, []))
        return 0
    print("== %s against the baseline, %s" % (commit[:12], base["commit"][:12]))
    series = [measure([base["commit"], commit], "all", a.pairs, a)]
    print(table(series[0]))
    slow = [n for n, (state, _) in judged(base, series).items() if state == "possible slowdown"]
    if slow:
        print("== again: %s" % ", ".join(slow))
        series.append(measure([base["commit"], commit], ",".join(slow), a.pairs, a))
        print(table(series[1]))
    states = judged(base, series)
    first = {p["name"]: p["comparison"] for p in series[0]["programs"]}
    entries = kept(folder)
    entry = {"format": FORMAT, "commit": commit, "baseline": base["commit"], "key": key, "series": series, "states": states,
             "changes": {n: paired(c) for n, c in first.items()}}
    keep(os.path.join(folder, "history", "%04d-%s.json" % (len(entries) + 1, commit[:12])), entry)
    for name, (state, why) in states.items():
        if state in ("possible slowdown", "confirmed by repeat"):
            print(message(name, base["commit"], commit, state, why, first[name]))
        else:
            print("%s: %s: %s" % (name, state, why))
    # (entries against an earlier baseline are not of this line)
    print(show_trend(base, [e for e in entries if e["baseline"] == base["commit"]] + [entry]))
    return INVALID if any(state == "invalid" for state, _ in states.values()) else 0


def main():
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        extra, argv = argv[argv.index("--") + 1:], argv[:argv.index("--")]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom", nargs="?")
    ap.add_argument("--commits", nargs=2, metavar=("A", "B"))
    ap.add_argument("--pairs", type=int)
    ap.add_argument("--workloads", default="all")
    ap.add_argument("--json")
    ap.add_argument("--machine", help="what the report calls this kind of computer")
    ap.add_argument("--trend", metavar="COMMIT")
    ap.add_argument("--store", default=os.path.expanduser("~/.cache/nds-nx/performance"))
    ap.add_argument("--new-baseline", metavar="REASON")
    ap.add_argument("--frames", type=int, default=2400)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--profiles")
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/benchmark"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args(argv)
    a.work, a.core = os.path.abspath(a.work), extra
    if a.commits or a.trend:
        if a.commits and a.trend or a.trend and (a.rom or a.json or extra or a.workloads != "all") \
                or a.new_baseline is not None and not (a.trend and a.new_baseline.strip()):
            ap.error("--commits A B, or --trend COMMIT with nothing but --store, --pairs, --machine and --new-baseline REASON")
        a.pairs = (5 if a.trend else 3) if a.pairs is None else a.pairs
        if a.pairs < 1:
            ap.error("--pairs: 1 or more")
        try:
            return keep_trend(a) if a.trend else two_commits(a)
        except subprocess.CalledProcessError as e:
            print("nothing measured: %s ended with exit code %s" % (os.path.basename(e.cmd[0]), e.returncode))
            return INVALID
    if not a.rom:
        ap.error("a game, --commits or --trend")
    rom = os.path.abspath(a.rom)
    place = validate.place(rominfo.read(rom)["code"], validate.digest(rom))
    work = os.path.join(a.work, place)
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    variants = [("as it is", [])]
    if a.profiles:
        prof = os.path.join(a.profiles, place, "profile.txt")
        if not os.path.exists(prof):
            sys.exit("%s: no profile (python tools/profile.py %s)" % (prof, a.rom))
        variants.append(("profile", ["--profile", prof]))
    if extra:
        variants.append((" ".join(extra), extra))
    exes = []
    for k, (name, opts) in enumerate(variants):
        d = os.path.join(work, str(k))
        exes.append(headless(core, ROOT, rom, d, opts, a.jobs))
    # each run whole: its speed and its checksums together, its exit code and its frames; a run that crashed or
    # stopped short counts for nothing. Each build's speed: the median of its good runs, with their spread
    runs = [[] for _ in variants]
    keys = validate.presses(a.frames)
    for _ in range(a.runs):
        for k, exe in enumerate(exes):
            out = os.path.dirname(exe)
            for f in os.listdir(out):                    # (no save of the run before: each starts as the first)
                if f.endswith(".sav"):
                    os.remove(os.path.join(out, f))
            r = subprocess.run([exe, rom, str(a.frames), keys], capture_output=True, text=True,
                               env=runenv.clean(NDS_OUT=out, NDS_2D_THREADS="0"))
            m = re.search(r"(\d+) frames in ([\d.]+) s.*?2D ([0-9A-F]{8}), RAM ([0-9A-F]{8})", r.stdout)
            ok = r.returncode == 0 and m is not None and int(m[1]) == a.frames and float(m[2]) > 0
            runs[k].append({"ok": ok, "code": r.returncode, "frames": int(m[1]) if m else 0,
                            "fps": int(m[1]) / float(m[2]) if ok else 0.0, "sums": (m[3], m[4]) if m else None})
    print("%-28s %8s  %-15s  %s" % (os.path.basename(rom), "frames/s", "spread", "2D, RAM"))
    base = None
    for (name, _), rs in zip(variants, runs):
        good = [x for x in rs if x["ok"]]
        bad = len(rs) - len(good)
        if not good:
            print("  %-26s %8s  %-15s  no good run (%s)" % (name, "-", "-", ", ".join("exit %d, %d frames" % (x["code"], x["frames"]) for x in rs)))
            if base is None:
                print("  (no reference: the first build had no good run)")
                break
            continue
        fps = sorted(x["fps"] for x in good)
        med = fps[len(fps) // 2] if len(fps) % 2 else (fps[len(fps) // 2 - 1] + fps[len(fps) // 2]) / 2
        sums = {x["sums"] for x in good}
        note = []
        if len(sums) > 1:
            note.append("its runs differ: %s" % "; ".join(" ".join(x) for x in sorted(sums)))
        if bad:
            note.append("%d run(s) failed" % bad)
        s0 = sorted(sums)[0]
        if base is None:
            # the first build is the reference: one whose runs disagree, or that has none good, is none
            if name != variants[0][0] or len(sums) > 1:
                print("  %-26s %8.1f  %6.1f-%-8.1f  %s  (no reference: the first build %s)" % (
                    name, med, fps[0], fps[-1], " ".join(s0), "plays differently run to run" if len(sums) > 1 else "had no good run"))
                break
            base = (med, fps[0], fps[-1], s0)
        else:
            if s0 != base[3] or len(sums) > 1:
                note.append("plays otherwise")
            change = 100.0 * (med / base[0] - 1)
            # (a change inside either build's spread says nothing yet)
            within = fps[0] <= base[2] and base[1] <= fps[-1]
            note.append("%+.1f%%%s" % (change, ", within the spread" if within else ""))
        print("  %-26s %8.1f  %6.1f-%-8.1f  %s%s" % (name, med, fps[0], fps[-1], " ".join(s0),
                                                    ("  (" + "; ".join(note) + ")") if note else ""))
    # (a game whose runs failed, or that no two builds play alike, was not measured)
    return INVALID if any(not x["ok"] for rs in runs for x in rs) else DIFFERS if len({x["sums"] for rs in runs for x in rs}) > 1 else 0


if __name__ == "__main__":
    sys.exit(main())
