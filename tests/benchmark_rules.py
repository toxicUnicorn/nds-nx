"""What tools/benchmark.py makes of its runs, on made-up numbers: python tests/benchmark_rules.py

Which runs count, what is no measurement, what is said of a change, the order of the runs, the baseline and the
trend: an even series, one with noise, a step, one outlier, a slow growth, a gain. Nothing is built or timed here.
Last, the same with a rule of benchmark.py taken out of a copy: each time some case must fail (CONTROLS)."""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
import workloads                                        # noqa: E402

SOURCE = os.path.join(ROOT, "tools", "benchmark.py")
OLD, NEW = "a" * 40, "b" * 40                           # commits


def module(text):
    m = types.ModuleType("benchmark_copy")
    m.__file__ = SOURCE
    exec(compile(text, SOURCE, "exec"), m.__dict__)
    return m


def line(frames=100, seconds=2.0, pic="0000000A", ram="0000000B", units=None, done=True):
    out = "%d frames in %.2f s (%.0f a second), 2D %s, RAM %s, 0 polygons, 3D pictures that differ: 1, last change at 1\n" % (
        frames, seconds, 0, pic, ram)
    if units is not None:
        out += "".join("peek %08X %08X\n" % x for x in ((workloads.DONE, workloads.DONE_WORD if done else 0), (workloads.DONE + 4, units), (workloads.DONE + 8, 0)))
    return out


def cases(b):
    """(what, whether it holds), of the module b."""
    def runs(a_times, b_times, a_sums=("P", "R"), b_sums=("P", "R")):
        out = []
        for k, (x, y) in enumerate(zip(a_times, b_times)):
            pair = [{"side": s, "pair": k + 1, "seconds": t, "ok": True, "why": "", "sums": list(sums)} for s, t, sums in (("A", x, a_sums), ("B", y, b_sums))]
            out += pair if k % 2 == 0 else pair[::-1]
        return out

    # ---- a run
    for what, args, why in (
            ("a good run", (0, line(), 100), ""),
            ("a crash after all its frames", (-11, line(), 100), "exit code -11, 100 of 100 frames"),
            ("a crash that says nothing", (1, "", 100), "exit code 1, 0 of 100 frames"),
            ("a run that hangs", ("hangs", "", 100), "exit code hangs, 0 of 100 frames"),
            ("fewer frames, in less time", (0, line(60, 0.5), 100), "60 of 100 frames"),
            ("no frames at all asked for", (0, line(0, 0.0), 0), "0 of 0 frames"),
            ("no time", (0, line(seconds=0.0), 100), "no time measured"),
            ("all its units", (0, line(units=7), 100, 7), ""),
            ("a unit less", (0, line(units=6), 100, 7), "not finished: 6 of 7 units"),
            ("its units, but not at its end", (0, line(units=7, done=False), 100, 7), "not finished: 7 of 7 units"),
            ("nothing said of units", (0, line(), 100, 7), "not finished: None of 7 units"),
            ("no units to do: no speed", (0, line(units=0), 100, 0), "no work to measure")):
        r = b.run_of(*args)
        yield what, (r["why"], r["ok"]) == (why, not why)

    # ---- a comparison
    c = b.compare(runs((2.0, 2.2, 2.1), (2.1, 2.05, 2.15)))
    yield "A against A: the same, no more than the spread", (c["state"], c["verdict"], c["change"]) == ("comparable", "within the spread", 0.0)
    yield "the ratios of the pairs, in their order", c["ratios"] == [1.05, 0.931818, 1.02381]
    c = b.compare(runs((2.0, 2.2, 2.1), (3.0, 3.2, 3.1)))
    yield "work added: more time is slower", (c["verdict"], c["change"]) == ("slower", 47.62)
    yield "less time is faster", b.compare(runs((3.0, 3.2, 3.1), (2.0, 2.2, 2.1)))["verdict"] == "faster"
    c = b.compare(runs((3.36, 3.35, 3.41), (3.32, 3.31, 3.34)))        # (two equal builds gave these)
    yield "ranges that just miss each other say nothing", c["verdict"] == "within the spread"
    c = b.compare(runs((2.0, 2.2, 2.1), (3.0, 3.2, 3.1)), same=True)
    yield "the same sources: neither slower nor faster, ever", c["verdict"].startswith("the same build") and b.slowdown(c, 0.03)[0] == "no conclusion"
    yield "an even number of runs: the median between two", b.compare(runs((1.0, 2.0, 4.0, 9.0), (1.0, 2.0, 4.0, 9.0)))["a"]["median"] == 3.0
    yield "an odd one: the middle one", b.compare(runs((9.0, 1.0, 2.0), (1.0, 2.0, 9.0)))["a"]["median"] == 2.0
    c = b.compare(runs((2.0,), (3.0,)))
    yield "one run of each says nothing of the spread", c["state"] == "comparable" and c["verdict"].startswith("one run of each")
    for sums, what in ((("P", "X"), "another memory"), (("X", "R"), "another picture"), (("X", "X"), "another picture and another memory")):
        c = b.compare(runs((2.0, 2.0, 2.0), (1.0, 1.0, 1.0), b_sums=sums))
        yield "%s: no speed given, though it is less time" % what, (c["state"], c["why"], c["change"], c["verdict"]) == ("behaviour differs", what, None, None)
    for s in "AB":
        x = runs((2.0, 2.0, 2.0), (1.0, 1.0, 1.0))
        next(r for r in x if r["side"] == s and r["pair"] == 2)["sums"] = ["P", "other"]
        c = b.compare(x)
        yield "%s's own runs differ: no measurement" % s, (c["state"], c["change"], c["why"]) == ("invalid", None, "the runs of %s differ from each other" % s)
        x = runs((2.0, 2.0, 2.0), (1.0, 1.0, 1.0))
        next(r for r in x if r["side"] == s and r["pair"] == 2).update(ok=False, why="60 of 100 frames")
        c = b.compare(x)
        yield "a failed run of %s's: no measurement, and it is told" % s, \
            (c["state"], c["change"], c["why"], c[s.lower()]["failed"], c[s.lower()]["runs"]) == ("invalid", None, s + ": 60 of 100 frames", 1, 3)
    yield "no runs", b.compare([])["state"] == "invalid"
    yield "a run without its other half", b.compare(runs((2.0, 2.0), (2.0, 2.0))[:-1])["state"] == "invalid"
    yield "a program that mostly waits measures nothing", b.compare(runs((2.0, 2.0, 2.0), (3.0, 3.0, 3.0)), 0.05, 0.3)["verdict"].startswith("no measure of the CPU")

    # ---- a slowdown, by series of pairs against a baseline; the same build differs by 3% here
    def series(*ratios):
        return b.compare(runs([2.0] * len(ratios), [2.0 * r for r in ratios]))

    def state(first, second=None, usual=0.03):
        now = b.slowdown(series(*first), usual)
        return b.confirmed(now, b.slowdown(series(*second), usual) if second else None)[0]
    even, step, outlier = (1.0, 1.01, 0.99, 1.0, 1.005), (1.10, 1.12, 1.09, 1.11, 1.10), (1.0, 1.01, 1.9, 0.99, 1.0)
    yield "an even series: nothing said", state(even) == "no conclusion"
    yield "noise: nothing said", state((1.06, 0.95, 1.08, 0.93, 1.05)) == "no conclusion"
    yield "a step: possible", state(step) == "possible slowdown"
    yield "... and again: confirmed", state(step, step) == "confirmed by repeat"
    yield "... and not again: nothing proven", state(step, even) == "no conclusion"
    yield "... and a run failed the second time: no measurement", b.confirmed(("possible slowdown", ""), ("invalid", ""))[0] == "invalid"
    yield "one outlier: nothing said", state(outlier) == "no conclusion"
    yield "... and it stays in the numbers", series(*outlier)["b"]["max"] == 3.8 and 1.9 in series(*outlier)["ratios"]
    yield "slower in every pair, within what a build differs by from itself", state((1.02, 1.01, 1.02, 1.01, 1.02)) == "no conclusion"
    yield "... on a computer with less noise it is seen", state((1.02, 1.01, 1.02, 1.01, 1.02), usual=0.01) == "possible slowdown"
    yield "... but never what the clock cannot tell", state((1.004, 1.004, 1.004, 1.004, 1.004), usual=0.0) == "no conclusion"
    yield "faster: no slowdown, and it is told", state([1 / r for r in step]) == "no conclusion" \
        and "faster" in b.slowdown(series(*[1 / r for r in step]), 0.03)[1]
    yield "two pairs are too few, not passed", b.slowdown(series(1.5, 1.5), 0.03)[0] == "no conclusion" and "too few" in b.slowdown(series(1.5, 1.5), 0.03)[1]
    yield "another memory: invalid, though faster", b.slowdown(b.compare(runs((2.0,) * 3, (1.0,) * 3, b_sums=("P", "X"))), 0.03)[0] == "invalid"
    yield "how much a build differs from itself: both ways", round(b.noise(series(1.02, 0.95, 1.01)), 6) == 0.05

    c = b.compare(runs((1.0, 2.0, 3.0), (1.2, 2.4, 2.9)))
    yield "the trend shows the change by pairs, as it is judged", b.paired(c) == 20.0 and b.paired(b.compare([])) is None
    # ---- the trend over commits
    ok, slow = "no conclusion", "confirmed by repeat"
    t = b.trend([("c1", {"calls": (0.5, ok), "memory": (0.0, ok)}),
                 ("c2", {"calls": (10.0, slow), "memory": (-12.0, ok)}), ("c3", {"calls": (11.0, slow), "memory": (-12.0, ok)})])
    yield "a step is put to its commit and its workload", t["calls"]["since"] == "c2" and t["memory"]["since"] is None
    yield "against the one before it, too", [x[2] for x in t["calls"]["steps"]] == [None, 9.45, 0.91]
    t = b.trend([("c1", {"calls": (0.0, ok)}), ("c2", {"calls": (30.0, ok)}), ("c3", {"calls": (0.0, ok)})])["calls"]
    yield "an outlier stays in the trend, and is no slowdown", t["since"] is None and [x[1] for x in t["steps"]] == [0.0, 30.0, 0.0]
    t = b.trend([("c%d" % k, {"calls": (float(x), ok if x < 4 else slow)}) for k, x in enumerate((0, 2, 4, 6, 8))])["calls"]
    yield "a slow growth: each step small, the sum against the baseline seen", t["since"] == "c2" and max(x[2] or 0 for x in t["steps"]) < 3
    t = b.trend([("c1", {"calls": (10.0, slow)}), ("c2", {"calls": (0.0, ok)}), ("c3", {"calls": (9.0, slow)})])["calls"]
    yield "one that was mended counts from the new one", t["since"] == "c3"
    t = b.trend([("c1", {"calls": (None, "invalid")}), ("c2", {"calls": (1.0, ok)})])["calls"]["steps"]
    yield "one that was no measurement has no change, nor the one after it a step", (t[0][1], t[1][2]) == (None, None)
    text = b.message("calls", OLD, NEW, slow, "10.0% slower", series(*step))
    yield "what is said: both commits, the workload, the spread, how to repeat it", all(
        x in text for x in (OLD[:12], NEW[:12], "calls", "2.18-2.24", "python tools/benchmark.py --commits %s %s --workloads calls --pairs 5" % (OLD[:12], NEW[:12])))
    yield "a path of someone's is not written", all(refused(b, x) for x in ("/home/someone/x", "/mnt/c/x", "C:\\Users\\x", "/tmp/a"))

    # ---- a whole series, with the builds and the runs made up
    times = {(OLD, OLD): [1.0] * 10, (OLD, NEW): [1.0] * 10}
    b.environment = lambda machine: {"machine": machine or "own", "cpu": "a CPU", "cpus": 8, "system": "Linux x86_64", "compiler": "g++ 13"}
    b.side = lambda spec, work: ({"commit": spec, "tree": None, "sources": spec, "based_on": None, "changed": False}, "root of " + spec)
    b.recompiler = lambda root, sources, work: "core of " + root
    b.headless = lambda core, root, rom, folder, options, jobs: root
    now = {}

    def play(exe, rom, p, folder, **env):
        if env:
            return None, "perf, 9 frames: emulation 1.00 ms a frame (x): ARM9 0.80, ARM7 0.00, interpreter 0.000 (x), 2D 0.1 (x), " \
                         "captures 0.00, 3D 0.00, sound 0.1, other 0.0; outside it 0.10;"
        commit = exe[8:]
        n = now[p["name"], commit] = now.get((p["name"], commit), 0) + 1
        factor = times[commit].pop(0) if isinstance(times.get(commit), list) and p["name"] == "calls" else 1.0
        return {"exit": 0, "frames": p["frames"], "seconds": round(2.0 * factor + 0.01 * (n % 2), 2), "ok": True, "why": "", "units": p["units"],
                "sums": ["P", "changed" if commit in changed and p["name"] == "calls" else "R"]}, ""
    b.play = play
    changed = set()
    made = tempfile.TemporaryDirectory(prefix="nds-nx-rules-")      # (gone with this generator)
    work = made.name

    def told(*argv):
        """(exit code, what it printed) of benchmark.py called so"""
        out, was = io.StringIO(), sys.argv
        sys.argv = ["benchmark.py", "--work", work, *argv]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = b.main()
                except SystemExit as e:
                    code = e.code
        finally:
            sys.argv = was
        return code, out.getvalue()
    path = os.path.join(work, "report.json")
    code, text = told("--commits", OLD, NEW, "--workloads", "calls,memory", "--json", path, "--", "--profile", "/home/someone/profile.txt")
    with open(path) as f:
        r = json.load(f)
    yield "all runs in the report, in their order: AB, BA, AB", code == 0 and [(x["n"], x["program"], x["pair"], x["side"]) for x in r["runs"]] == [
        (4 * k + 2 * j + i + 1, n, k + 1, s) for k in range(3) for j, n in enumerate(("calls", "memory")) for i, s in enumerate(("AB", "BA")[k % 2])]
    yield "each median is that of the runs listed", all(
        p["comparison"][s.lower()]["median"] == sorted(x["seconds"] for x in r["runs"] if (x["program"], x["side"]) == (p["name"], s))[1]
        for p in r["programs"] for s in "AB")
    yield "both commits, the compiler, the programs' versions", (r["sides"]["A"]["commit"], r["sides"]["B"]["commit"], r["environment"]["compiler"]) == (OLD, NEW, "g++ 13") \
        and [(p["version"], len(p["sha256"])) for p in r["programs"]] == [(workloads.VERSION, 64)] * 2
    yield "a path given to the recompiler is not in it", r["options"]["core"] == ["--profile", "profile.txt"]
    yield "the text for a person is there too", "within the spread" in text and "calls" in text
    changed.add(NEW)
    code, text = told("--commits", OLD, NEW, "--workloads", "calls")
    yield "another memory: exit code 4, no speed", code == b.DIFFERS and "BEHAVIOUR DIFFERS" in text and "%" not in text.splitlines()[-1]
    changed.clear()

    # what two reports must have alike
    key = b.key_of(r)
    for what, where, value in (("cpu", ("environment", "cpu"), "another"), ("machine", ("environment", "machine"), "github-ubuntu24"),
                               ("compiler", ("environment", "compiler"), "g++ 14"), ("options", ("options", "build"), "-O2"),
                               ("format", ("format",), "nds-nx-benchmark 2")):
        other = json.loads(json.dumps(r))
        at = other
        for k in where[:-1]:
            at = at[k]
        at[where[-1]] = value
        yield "another %s is not compared" % what, b.unlike(key, b.key_of(other)) == [what]
    other = json.loads(json.dumps(r))
    other["programs"][0]["version"] += 1
    yield "another version of a workload is not compared", b.unlike(key, b.key_of(other)) == ["programs"]
    yield "the same is", b.unlike(key, b.key_of(json.loads(json.dumps(r)))) == []

    # ---- the baseline and the history, in files
    store = os.path.join(work, "store")

    def go(commit, *more, machine="own"):
        now.clear()
        return told("--trend", commit, "--store", store, "--machine", machine, *more)

    def files():
        return sorted(os.path.relpath(os.path.join(d, f), store).split(os.sep, 1)[1] for d, _, fs in os.walk(store) for f in fs)

    def the_baseline():
        found = [os.path.join(d, "baseline.json") for d, _, fs in os.walk(store) if "baseline.json" in fs]
        with open(found[0]) as f:
            return f.read()
    commits = {k: (k * 40)[:40] for k in "cdef"}
    code, text = go(OLD, "--pairs", "2")
    yield "too few pairs make no baseline", code not in (0, None) and not files()
    code, text = go(OLD)
    kept = the_baseline() if files() == ["baseline.json"] else "{}"
    yield "the first time: a baseline, of the commit against itself", code == 0 and json.loads(kept).get("commit") == OLD
    yield "... with all its runs, five pairs of each", len(json.loads(kept).get("report", {}).get("runs", ())) == 10 * len(workloads.WORKLOADS)
    yield "... and how much each workload differs from itself", set(json.loads(kept).get("noise", ())) == set(workloads.WORKLOADS)
    code, text = go(commits["c"])
    yield "nothing changed: kept, one series, nothing said", code == 0 \
        and "slowdown" not in text and "history%s0001-%s.json" % (os.sep, "c" * 12) in files() and "== again" not in text
    times[commits["d"]] = [1.2] * 10
    code, text = go(commits["d"])
    yield "a step in one workload: measured again by itself, confirmed, no gate", code == 0 and "== again: calls\n" in text and "calls: confirmed by repeat" in text
    yield "... from that commit on, in that workload alone", "calls   SLOWER since %s" % ("d" * 12) in text and text.count("SLOWER") == 1
    with open(next(os.path.join(d, f) for d, _, fs in os.walk(store) for f in fs if f.startswith("0002-"))) as f:
        entry = json.load(f)
    yield "... both series kept", [len(x["runs"]) for x in entry["series"]] == [10 * len(workloads.WORKLOADS), 10]
    times[commits["e"]] = [1.2] * 5 + [1.0] * 5
    code, text = go(commits["e"])
    yield "slower once, not again: no slowdown", "== again: calls\n" in text and "calls: no conclusion" in text and "SLOWER" not in text
    times[commits["f"]] = [0.7] * 10
    code, text = go(commits["f"])
    yield "a gain is told and does not move the baseline", code == 0 and "faster" in text and the_baseline() == kept
    changed.add(commits["c"])
    times.pop(commits["c"], None)
    code, text = go(commits["c"])
    yield "another memory: invalid, exit code 3", code == b.INVALID and "calls: invalid" in text
    changed.clear()
    code, text = go(commits["c"], machine="github-ubuntu24")
    yield "another kind of computer has its own baseline and history", code == 0 and files().count("baseline.json") == 2
    times[commits["f"]] = [0.7] * 20
    yield "a new baseline wants its reason", go(commits["f"], "--new-baseline", " ")[0] == 2
    code, text = go(commits["f"], "--new-baseline", "the gain is meant to stay")
    every = [json.load(open(os.path.join(d, "baseline.json"))) for d, _, fs in os.walk(store) if "baseline.json" in fs]
    new = next((x for x in every if x["commit"] == commits["f"]), {})
    yield "... and keeps the old one, why, and the two compared", code == 0 and new.get("reason") == "the gain is meant to stay" and new["previous"]["commit"] == OLD \
        and new["previous"]["old_against_new"]["sides"]["B"]["commit"] == commits["f"] and "baseline-until-%s.json" % ("f" * 12) in files()


def refused(b, text):
    try:
        b.written({"why": text})
    except ValueError:
        return True
    return False


# A rule taken out of a copy of benchmark.py: some case must fail.
CONTROLS = [
    ("a failed run left out in silence", "    if bad:\n        out.update", "    if False:\n        out.update"),
    ("another memory compared all the same", '    elif a["sums"] != b["sums"]:', "    elif False:"),
    ("a side's own differences overlooked", '    elif len(a["sums"]) > 1 or len(b["sums"]) > 1:', "    elif False:"),
    ("one pair enough for an outlier", 'if all(r > 1 for r in c["ratios"]) and by > over:', 'if max(c["ratios"]) - 1 > over:'),
    ("the noise of the baseline forgotten", 'max(usual, 0.01 / c["a"]["median"])', '0.01 / c["a"]["median"]'),
    ("ranges that do not meet enough by themselves", ' or abs(b["median"] - a["median"]) <= max(a["max"] - a["min"], b["max"] - b["min"], 0.02):', ":"),
    ("always AB", '("AB", "BA")[k % 2]', '("AB", "AB")[k % 2]'),
    ("a slowdown taken for proven the first time", '    if first[0] != "possible slowdown" or', '    if first[0] == "possible slowdown":\n        return "confirmed by repeat", ""\n    if'),
]


def main():
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    with open(SOURCE, encoding="utf-8") as f:
        text = f.read()
    ran = bad = 0
    for what, ok in cases(module(text)):
        ran += 1
        if not ok:
            bad += 1
            print("BAD  " + what)
    for what, old, new in CONTROLS:
        ran += 1
        seen = "its place is no longer in benchmark.py"
        if text.count(old) == 1:
            try:
                seen = next((w for w, ok in cases(module(text.replace(old, new))) if not ok), None)
            except Exception as e:                      # (a rule gone may leave the rest nothing to work on)
                seen = "%s: %s" % (type(e).__name__, e)
        if text.count(old) != 1 or not seen:
            bad += 1
            print("BAD  the control \"%s\": %s" % (what, seen or "no case fails"))
        else:
            print("ok   without a rule (%s): %s" % (what, seen))
    print("cases: %d run, %d failed" % (ran, bad))
    return bad != 0


if __name__ == "__main__":
    sys.exit(main())
