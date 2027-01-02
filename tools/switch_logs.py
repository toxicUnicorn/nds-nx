"""What the games' logs from the Switch say: each game's speed, how its session ended, and two sets compared.

    python tools/switch_logs.py summary DIR              a line a game of DIR's logs (DIR/<CODE>/log.txt, as on the
                                                         card's nds-nx/saves; log.txt.prev, the session before, too)
    python tools/switch_logs.py compare OLD NEW          the same games of two sets, was -> is (a baseline and now)
    python tools/switch_logs.py runs DIR --plan "map 1x, map 6x, level 1x, level 6x" [--each 3] [--last 60] [--first NNNN] [--handheld]
                                                         one game's folder, the same scenes measured several times, a
                                                         session each, in the plan's order (each of the plan's EACH
                                                         times before the next): a line a run, then each scene's mean
                                                         and spread; what was not as the plan says is told, exit 1
    python tools/switch_logs.py import DIR [--write]     what the logs say into compat/games.json: the build, frame
                                                         rates, resolution and overclock of each game there; --write
                                                         changes the file (its status is the player's to set)

    python tools/switch_logs.py missed DIR [--all] [--least MS]
                                                         the code the recompiler missed: what the interpreter cost in
                                                         each game and the places it ran the most, and the same by what
                                                         sent it there; log.txt anywhere under DIR, each cartridge's
                                                         newest (--all: every one)

missed: a place's cause is the line the log has of it (once a place and cause; a place with two has both, as "jump+changed"): "jump", a jump or a return the recompiler did not
foresee; "no module", code that no module holds (copied, unpacked or never found); "changed", a function written over;
"context", a context saved by code not known. "-": the log has no such line, as for what was left out past its limit.
The time is the interpreter's own, in ms a frame: all it cost on average, its share of the emulation's time, and the
worst window of ten seconds. It is the most that better analysis could give back, not what it would: recompiled code
costs something too. "stale": how often in a frame a function was found not to be as built. A window names its five
dearest places alone, and an older build none: what it does not name is the row "not named". The runtime divides the
interpreter's time among the places by the instructions each ran: a place's time is an estimate, the whole is measured.

A log names its build ("build: ID; commit ...; cartridge CODE rev N ..."); one with none (an older build) is shown,
not imported. A log that lost lines (the card did not take them in time: "[log: N lines were lost ...]") is not whole: "lost" says how
many, its numbers may leave something out, and runs and import do not take it. The session's end is what it was. A log's end: its last "exit:" line (NORMAL_EXIT, GUEST_FATAL, HOST_EXCEPTION, OUT_OF_MEMORY,
STACK_OVERFLOW, GPU_FAULT); none: INCOMPLETE_LOG (the program stopped with the log not written to its end).

The numbers: the session line ("session: ... FPS on average, 1% low ...", builds that write it) or else the
"speed:" lines' frame rates (their mean, their lowest second: shown, not imported as the 1% low); from the "perf," lines, a frame's time of the ARM9,
the 3D, the captures, the 2D's waits and the interpreter (the mean of the windows, and the interpreter's highest
frame), the GPU's wait from the "speed:" lines; the 3D's scale and the clocks as last logged.

With "Measure the GPU" on (Diagnostics in the menu), the CPU's time for the decoded textures (platform/switch/decoded.h: a
frame's, and the most in one frame) and the GPU's own time a frame, by pass, and what a capture's wait was
made of. That is not the wait for the GPU: the wait has in it whatever the GPU had to do before.

runs reads the session's log, the one before and logs/0001.txt... (the sessions before those, kept by the game), and of
each only the last LAST seconds but the very last 10 (the way into the scene and out of it are not the scene's).
Shorter sessions are left out. --first says which log the series begins with (0007, log.txt.prev): there must then be
as many runs as the plan has. Without it the last ones are taken, and a short session among them is told, for it may be
one of the plan's, with an older run in its place.

A plan's scene says its scale ("map 5x"), its clocks when they are not the stock ones ("map 5x 1963/307/1331", CPU/GPU/
memory), and "test" when something is left out of the 3D on purpose ("map 5x test textures"). --handheld: the console
was in the hands all along, not in the dock. A window in which something changed (the clocks, the scale, the menu) is no
measurement: the run is told."""
import argparse
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

LOST = re.compile(r"\[log: (\d+) lines were lost")         # (platform/switch/log_writer.h's words)
ENDS = ("NORMAL_EXIT", "GUEST_FATAL", "HOST_EXCEPTION", "OUT_OF_MEMORY", "STACK_OVERFLOW", "GPU_FAULT")
# (key, what the table calls it, a regular expression on a "perf," line), each a frame's time in ms
PERF = [("arm9", "ARM9", r": ARM9 (\d+(?:\.\d+)?)"), ("gx", "3D", r", 3D (\d+(?:\.\d+)?)"), ("cap", "captures", r"captures (\d+(?:\.\d+)?)"),
        ("wait2d", "2D waits", r"waiting for its threads (\d+(?:\.\d+)?)"), ("interp", "interpreter", r"interpreter (\d+(?:\.\d+)?) \("),
        # (only with "3D geometry on more cores": what the other cores did of it, and how long the game waited for them)
        ("gxthere", "3D there", r"the 2D's threads: (\d+\.\d+) ms a frame there"), ("gxwait", "3D waits", r"a frame there, (\d+\.\d+) waited for")]
# the same on the "window:" lines and the "gpu" ones, each the mean of the windows
WINDOW = [("p95", "P95", r"^window: .* ms, P95 (\d+\.\d+)"), ("p99", "P99", r"^window: .* P99 (\d+\.\d+)"),
          ("own", "GPU", r"^gpu, \d+ pictures: (\d+\.\d+) ms a frame"), ("own95", "GPU P95", r"^gpu, .* on average, P95 (\d+\.\d+)"),
          ("own99", "GPU P99", r"^gpu, .* on average, P95 [\d.]+, P99 (\d+\.\d+)"),
          ("g3d", "GPU 3D", r"^gpu passes, ms: 3D (\d+\.\d+)"), ("gfog", "GPU fog", r"^gpu passes, .*?; fog and edges (\d+\.\d+)"),
          ("gscr", "screens", r"^gpu passes, .*; screens (\d+\.\d+)"), ("g1x", "1x 3D", r"^gpu passes, .*; 1x 3D (\d+\.\d+)"),
          ("layers", "layers", r"^gpu fragments, pictures: (\d+\.\d+) layers"),
          ("texdec", "decoding", r"^textures: a frame's decoding (\d+\.\d+)"), ("texcmp", "comparing", r"^textures: .*, comparing (\d+\.\d+)"),
          ("texmost", "most in one", r"^textures: .*, the most in one (\d+\.\d+)"),
          ("capw", "a capture", r"^gpu captures: .*; a wait (\d+\.\d+)"), ("cappic", "its queue", r"^gpu captures: .*; a wait .* the pictures before it (\d+\.\d+)")]


def mean(v):
    return sum(v) / len(v) if v else None


def parse(text, code=None, last=None):
    """One log's numbers (a dict; None where the log has nothing to say). last: of so many of its 10 s windows only,
    the very last one not counted."""
    lines = text.splitlines()
    g = {"code": code, "rev": None, "low_seconds": False, "build": None, "end": "INCOMPLETE_LOG", "fps": None, "low": None, "late": None, "longest": None,
         "scale": None, "clocks": None, "gpu": None, "interp_max": None, "seconds": 0,
         "scales": [], "all_clocks": [], "how": [], "windows": 0, "changed": [], "test": "Nothing", "game": None, "measured": 0, "whole": 0, "lost": 0}
    fps, gpu, perf, imax, game = [], [], {k: [] for k, _, _ in PERF + WINDOW}, [], []
    g["lost"] = sum(int(m.group(1)) for m in map(LOST.match, lines) if m)
    if last:
        at = [i for i, ln in enumerate(lines) if "] speed: " in ln]
        g["seconds"] = 10 * len(at)
        at = at[-last - 1:]
        lines = [ln for i, ln in enumerate(lines) if len(at) > last and at[0] <= i < at[-1] or not re.search(r"\] (speed: |perf, |session: |window: |gpu|textures: )", ln)]
    for ln in lines:
        body = ln.split("] ", 1)[1] if ln.startswith("[") and "] " in ln else ln
        if body.startswith("build: "):
            g["build"] = body[7:].split(";")[0].strip()
            m = re.search(r"cartridge (\w{4}) rev (\d+)", body)
            if m:
                g["code"], g["rev"] = m.group(1), int(m.group(2))
        elif body.startswith("exit: "):
            g["end"] = body[6:].strip()
        elif body.startswith("session: "):
            m = re.search(r"(\d+(?:\.\d+)?) FPS on average, 1% low (\d+(?:\.\d+)?) FPS", body)
            if m:
                g["fps"], g["low"] = float(m.group(1)), float(m.group(2))
            m = re.search(r"(\d+) over 33\.4 ms, the longest (\d+(?:\.\d+)?) ms", body)
            if m:
                g["late"], g["longest"] = int(m.group(1)), float(m.group(2))
        elif body.startswith("speed: "):
            m = re.match(r"speed: (\d+(?:\.\d+)?) FPS", body)
            if m:
                fps.append(float(m.group(1)))
            m = re.search(r"GPU waited for (\d+(?:\.\d+)?); 3D (\d+)x; CPU/GPU/memory (\d+/\d+/\d+) MHz", body)
            if m:
                gpu.append(float(m.group(1)))
                g["scale"], g["clocks"] = int(m.group(2)), m.group(3)
                g["scales"].append(g["scale"])
                g["all_clocks"].append(g["clocks"])
            m = re.search(r"; in (\d+) s: (\d+\.\d+) FPS, game (\d+\.\d+) ms, GPU (\d+\.\d+) ms$", body)
            whole = last and m and 9 <= int(m.group(1)) <= 12
            if whole:                                   # (all of its 10 s; the line's others are of the last one)
                g["whole"] += 1
                fps[-1:], gpu[-1:] = [float(m.group(2))], [float(m.group(4))]
                game.append(float(m.group(3)))
            m = re.search(r"MHz; (\w+), the 3D's scale ([^;]+)", body)
            g["how"].append("%s, %s" % m.groups() if m else None)
            m = re.search(r"a frame: game (\d+(?:\.\d+)?)", body)
            if m and not whole:
                game.append(float(m.group(1)))
        elif body.startswith(("window: ", "gpu", "textures: ")):
            for k, _, rx in WINDOW:
                m = re.search(rx, body)
                if m:
                    perf[k].append(float(m.group(1)))
            if body.startswith("window: "):
                g["windows"] += 1
                m = re.search(r"; changed: (.*)$", body)
                if m:
                    g["changed"].append(m.group(1))
        elif body.startswith("display: left out of the 3D's picture"):
            g["test"] = body.rsplit(": ", 1)[1].strip()
        elif body.startswith("perf, "):
            for k, _, rx in PERF:
                m = re.search(rx, body)
                if m:
                    perf[k].append(float(m.group(1)))
            m = re.search(r"max (\d+(?:\.\d+)?) in a frame", body)
            if m:
                imax.append(float(m.group(1)))
    if g["fps"] is None and fps:                        # (no session line: the seconds' frame rates, the lowest one)
        g["fps"], g["low"], g["low_seconds"] = round(mean(fps), 1), min(fps), True
    if not last:
        g["seconds"] = 10 * len(fps)
    g["gpu"], g["game"] = mean(gpu), mean(game)
    g["measured"] = len(perf["arm9"])                   # (its windows with a perf line)
    for k, _, _ in PERF + WINDOW:
        g[k] = mean(perf[k])
    g["texmost"] = max(perf["texmost"], default=None)   # (the most in one frame of them all)
    g["interp_max"] = max(imax) if imax else None
    return g


def logs(top):
    """(code, path) of each game's log under top: top/<CODE>/log.txt, the session before (log.txt.prev) after it."""
    out = []
    for d in sorted(os.listdir(top)):
        for name in ("log.txt", "log.txt.prev"):
            p = os.path.join(top, d, name)
            if os.path.isfile(p):
                out.append((d, p))
    return out


def read(path, code):
    with open(path, encoding="utf-8", errors="replace") as f:
        g = parse(f.read(), code)
    g["session"] = "before" if path.endswith(".prev") else "last"
    return g


def num(v, form="%.1f"):
    return "-" if v is None else form % v


# what sends the interpreter to a place: the log's own lines
CAUSES = [("jump", re.compile(r"ARM([79]): a jump to ([0-9A-F]{8}), not known beforehand")),
          ("no module", re.compile(r"ARM([79]): ([0-9A-F]{8}) interpreted \(lr")),
          ("changed", re.compile(r"ARM([79]): ([0-9A-F]{8}) is not as it was built")),
          ("context", re.compile(r"ARM([79]): a context goes to ([0-9A-F]{8}) .*: interpreted"))]
PLACE = re.compile(r"ARM([79]) ([0-9A-F]{8}) (\d+(?:\.\d+)?) ms \((\d+) instructions\) in (\d+) calls")


def interpreted(text):
    """What one log says of the interpreter: {lost (lines), code, build, frames, ms (all of it), whole (the emulation's ms), worst (ms a frame
    in the worst window), stale, places: {(cpu, address): [ms, calls, cause]}}."""
    g = {"lost": 0, "code": None, "build": None, "frames": 0, "ms": 0.0, "whole": 0.0, "worst": 0.0, "stale": 0, "places": {}}
    cause = {}
    for ln in text.splitlines():
        body = ln.split("] ", 1)[1] if ln.startswith("[") and "] " in ln else ln
        lost = LOST.match(ln)
        g["lost"] += int(lost.group(1)) if lost else 0
        if body.startswith("build: "):
            g["build"] = body[7:].split(";")[0].strip()
            m = re.search(r"cartridge (\w{4}) rev", body)
            g["code"] = m.group(1) if m else None
        elif body.startswith("perf, "):
            m = re.match(r"perf, (\d+) frames: emulation (\d+(?:\.\d+)?) ms a frame.*?interpreter (\d+(?:\.\d+)?) \(", body)
            if not m:
                continue
            n, each = int(m.group(1)), float(m.group(3))
            g["whole"] += n * float(m.group(2))
            stale = re.search(r"code writes \d+, stale (\d+)", body)
            g["stale"] += int(stale.group(1)) if stale else 0
            g["frames"] += n
            g["ms"] += n * each
            g["worst"] = max(g["worst"], each)
            dear = body.split("; interpreted the most:", 1)
            for cpu, at, ms, _, calls in PLACE.findall(dear[1].split("; ", 1)[0]) if len(dear) > 1 else ():
                p = g["places"].setdefault((int(cpu), at), [0.0, 0, "-"])
                p[0] += float(ms)
                p[1] += int(calls)
        elif body.startswith("ARM"):
            for what, rx in CAUSES:
                m = rx.match(body)
                if m:
                    was = cause.setdefault((int(m.group(1)), m.group(2)), [])
                    if what not in was:
                        was.append(what)
                    break
    for k, p in g["places"].items():
        p[2] = "+".join(sorted(cause.get(k, "-")))
    return g


def missed(top, every=False, least=0.05):
    """The code the recompiler missed in the logs under top; the games shown and the time by cause."""
    found = []
    for at, _, names in os.walk(top):
        if "log.txt" in names:
            p = os.path.join(at, "log.txt")
            with open(p, encoding="utf-8", errors="replace") as f:
                g = interpreted(f.read())
            if g["code"]:
                found.append((os.path.getmtime(p), p, g))
    found.sort(key=lambda x: x[:2])
    for _, p, g in found if every else {g["code"]: (at, p, g) for at, p, g in found}.values():
        if not g["frames"]:
            print("%s: %s ended before its first measurement%s" % (g["code"], p, "" if every else "; an older log stands for it, if there is one"))
    found = [x for x in found if x[2]["frames"]]
    games = [g for _, _, g in found] if every else list({g["code"]: g for _, _, g in found}.values())
    games.sort(key=lambda g: -g["ms"] / g["frames"])
    shown = [g for g in games if g["ms"] / g["frames"] >= least or g["worst"] >= 20 * least]
    print("%d games, %d with the interpreter at %.2f ms a frame or more (or %.1f in a window)" % (len(games), len(shown), least, 20 * least))
    print("game  build         ms a frame  share  worst  stale  the places it ran the most (ms a frame, calls, cause)")
    by = {}
    for g in games:
        rest = g["ms"] - sum(p[0] for p in g["places"].values())
        if rest > 0.0005 * g["frames"]:                 # (the log's own rounding)
            c = by.setdefault("not named", [0.0, set(), 0])
            c[0] += rest / g["frames"]
            c[1].add(g["code"])
        for (cpu, at), (ms, calls, why) in g["places"].items():
            c = by.setdefault(why, [0.0, set(), 0])
            c[0] += ms / g["frames"]
            c[1].add(g["code"])
            c[2] += 1
    for g in shown:
        dear = sorted(g["places"].items(), key=lambda p: -p[1][0])[:3]
        print("%-5s %-13s %9.2f %5.1f%% %6.2f %6.1f  %s" % (
              g["code"], g["build"] or "-", g["ms"] / g["frames"], 100 * g["ms"] / (g["whole"] or 1), g["worst"], g["stale"] / g["frames"],
              "; ".join("ARM%d %s %.2f, %d, %s" % (cpu, at, p[0] / g["frames"], p[1], p[2]) for (cpu, at), p in dear) + ("  (NOT WHOLE: %d lines lost)" % g["lost"] if g["lost"] else "")))
    print("\ncause      games  places  ms a frame, all games together")
    for why, (ms, codes, n) in sorted(by.items(), key=lambda x: -x[1][0]):
        print("%-10s %5d %7d %9.2f" % (why, len(codes), n, ms))
    return shown, by


COLUMNS = [("fps", "FPS", "%.1f"), ("low", "1% low", "%.1f"), ("arm9", "ARM9", "%.2f"), ("gx", "3D", "%.2f"),
           ("cap", "capt.", "%.2f"), ("wait2d", "2D w.", "%.2f"), ("interp", "interp.", "%.2f"), ("gpu", "GPU w.", "%.1f")]


def summary(top):
    rows = [read(p, c) for c, p in logs(top)]
    head = "%-5s %-6s %-14s %-12s %5s " % ("game", "", "end", "build", "3D") + " ".join("%7s" % t for _, t, _ in COLUMNS)
    print(head)
    for g in rows:
        print("%-5s %-6s %-14s %-12s %5s " % (g["code"], g["session"], g["end"], g["build"] or "(older)",
                                            "%dx" % g["scale"] if g["scale"] else "-")
              + " ".join("%7s" % num(g[k], f) for k, _, f in COLUMNS) + ("  NOT WHOLE: %d lines lost" % g["lost"] if g["lost"] else ""))
    print("(ms a frame, but FPS; a session with no speed lines has none)")
    return rows


RUNS = [("fps", "FPS", "%.1f"), ("low", "slowest", "%.1f"), ("game", "game", "%.2f")] + COLUMNS[2:] + [(k, t, "%.2f") for k, t, _ in WINDOW + PERF[5:]]


def series(top):
    """The game's logs in the order played: logs/NNNN.txt, the session before the last, the last."""
    d = os.path.join(top, "logs")
    names = sorted((n for n in (os.listdir(d) if os.path.isdir(d) else []) if re.fullmatch(r"\d+\.txt", n)), key=lambda n: int(n[:-4]))
    beside = sorted((n for n in os.listdir(top) if re.fullmatch(r"log-\d+\.txt", n)), key=lambda n: int(n[4:-4]))
    out = [os.path.join(d, n) for n in names] + [os.path.join(top, n) for n in (*beside, "log.txt.prev", "log.txt")]
    return [p for p in out if os.path.isfile(p)]


STOCK = "1020/768/1600"                                 # the console's own clocks in the dock (CPU/GPU/memory, MHz)
STOCK_HAND = "1020/307/1331"                            # ... and in the hands


def runs(top, plan, each, last, first=None, handheld=False):
    """The plan's scenes, each measured `each` times: (what was not as it should be, {scene: its runs})."""
    wrong, good, short, lost = [], [], [], []
    files = series(top)
    kept = {"beside" if os.path.basename(p).startswith("log-") else "in logs/" for p in files if not os.path.basename(p).startswith("log.txt")}
    if len(kept) > 1 and first not in ("log.txt", "log.txt.prev"):      # (those two are after all the others)
        wrong.append("logs in logs/ and beside it (log-NNNN.txt): their order is not known, nor whose run is whose")
    if first:
        at = [i for i, p in enumerate(files) if first in (os.path.basename(p), os.path.basename(p)[:-4])]
        if len(at) != 1:
            sys.exit("--first %s: no such log in %s" % (first, top))
        files = files[at[0]:]
    for i, p in enumerate(files):
        with open(p, encoding="utf-8", errors="replace") as f:
            text = f.read()
        g = parse(text, last=last // 10)
        g["file"] = os.path.relpath(p, top).replace(os.sep, "/")
        if re.search(r"\] logs: .* is lost", text):
            lost.append((i - 2, g["file"]))                 # (the one lost was played just before the file before it)
        if g["fps"] is None:
            print("%-14s left out: %d s with speeds, %d needed" % (g["file"], g["seconds"], last + 10))
            short.append((len(good), g["file"]))
        else:
            g["at"] = i
            good.append(g)
    want = [s for s in plan for _ in range(each)]
    if len(good) < len(want):
        wrong.append("%d runs long enough, the plan has %d: the last ones are missing" % (len(good), len(want)))
    elif len(good) > len(want) and first:
        wrong.append("%d runs long enough since %s, the plan has %d: whose is whose is not known" % (len(good), first, len(want)))
    elif len(good) > len(want):
        print("the last %d of %d runs are taken" % (len(want), len(good)))
    skipped = max(0, len(good) - len(want))
    among = [f for n, f in short if skipped < n]
    if among and not first:
        wrong.append("too short, after the first run taken: %s. If it is one of the plan's, an older run is in its place: measure again, or say --first" % ", ".join(among))
    begun = 0 if first else good[skipped]["at"] if good else 0
    if any(n >= begun for n, _ in lost):
        wrong.append("a log was lost, as %s says: a run of the series may be missing" % ", ".join(f for n, f in lost if n >= begun))
    if not first:
        good = good[skipped:]
    shown = [c for c in RUNS if c[0] not in {k for k, _, _ in WINDOW} or any(g[c[0]] is not None for g in good)]
    print("%-14s %-12s " % ("", "scene") + " ".join("%7s" % t for _, t, _ in shown))
    of = {s: [] for s in plan}
    for s, g in zip(want, good):
        of[s].append(g)
        print("%-14s %-12s " % (g["file"], s) + " ".join("%*s" % (max(7, len(t)), num(g[k], f)) for k, t, f in shown))
        scale = re.search(r"(\d)x", s)
        asked = re.search(r"\d+/\d+/\d+", s)
        clocks = asked.group(0) if asked else STOCK_HAND if handheld else STOCK
        held = "handheld" if handheld else "docked"
        for bad, why in ((scale and set(g["scales"]) != {int(scale.group(1))}, "3D at %s, not %s" % (", ".join("%dx" % x for x in sorted(set(g["scales"]))), scale and scale.group(0))),
                         (set(g["how"]) != {held + ", fixed"}, "not %s with a fixed scale all along: %s" % (held, "; ".join(sorted({x or "not said (an older build)" for x in g["how"]})))),
                         (len(set(g["all_clocks"])) != 1 or g["all_clocks"][0] != clocks, "clocks %s, not %s%s all along" % (", ".join(sorted(set(g["all_clocks"]))), "" if asked else "the stock ", clocks)),
                         (g["changed"], "changed in the measurement: %s" % "; ".join(g["changed"])),
                         ((g["test"] != "Nothing") != ("test" in s.lower().split()), "left out of the 3D: %s" % g["test"]),
                         (g["whole"] != last // 10, "%d of %d lines say what their whole 10 s were (an older build, or a pause)" % (g["whole"], last // 10)),
                         (g["measured"] != last // 10, '%d of %d "perf" lines: "Show clocks and load" was off' % (g["measured"], last // 10)),
                         (g["lost"], "the log is not whole: %d lines lost" % g["lost"]),
                         (g["end"] != "NORMAL_EXIT", "ended %s" % g["end"])):
            if bad:
                wrong.append("%s (%s): %s" % (g["file"], s, why))
    for what, k in (("builds", "build"), ("clocks", "clocks")):
        if len({g[k] for g in good}) > 1 and not (k == "clocks" and any(re.search(r"\d+/\d+/\d+", s) for s in plan)):
            wrong.append("different %s: %s" % (what, ", ".join(sorted({str(g[k]) for g in good}))))
    print()
    for s in plan:
        for k, t, f in RUNS:
            v = [g[k] for g in of[s] if g[k] is not None]
            if v:
                print("%-12s %-8s %s (%s to %s, %d runs)" % (s, t, num(mean(v), f), num(min(v), f), num(max(v), f), len(v)))
    print("(ms a frame, but FPS and its slowest 10 s; of each run the last %d s but the very last 10)" % last)
    for w in wrong:
        print("NOT AS PLANNED: " + w)
    return wrong, of


def compare(old, new):
    """The last session of each game in both sets: was -> is."""
    a = {c: read(p, c) for c, p in logs(old) if p.endswith("log.txt")}
    b = {c: read(p, c) for c, p in logs(new) if p.endswith("log.txt")}
    both = [c for c in sorted(b) if c in a]
    for c in both:
        x, y = a[c], b[c]
        parts = []
        for k, t, f in COLUMNS:
            if x[k] is None and y[k] is None:
                continue
            arrow = "%s -> %s" % (num(x[k], f), num(y[k], f))
            if x[k] is not None and y[k] is not None and x[k] and k != "fps" and k != "low":
                arrow += " (%+.0f%%)" % (100.0 * (y[k] - x[k]) / x[k])
            parts.append("%s %s" % (t, arrow))
        end = x["end"] if x["end"] == y["end"] else "%s -> %s" % (x["end"], y["end"])
        holes = "".join("  (NOT WHOLE, the %s log: %d lines lost)" % (w, g["lost"]) for w, g in (("old", x), ("new", y)) if g["lost"])
        print("%s: %s; %s%s" % (c, end, "; ".join(parts), holes))
    for c in sorted(set(a) ^ set(b)):
        print("%s: only in %s" % (c, "the old set" if c in a else "the new set"))
    return both


def resolution(g):
    return "%dx" % g["scale"] if g["scale"] else None


def imported(entry, g, today):
    """The entry with what the log says (a copy); its status, issues and notes are left as they are."""
    e = dict(entry)
    e["build"] = g["build"]
    e["tested_at"] = today
    e["fps_average"] = round(g["fps"], 1) if g["fps"] is not None else None
    # (the lowest second is not the 1% low of the frames: only a session line's is taken)
    e["fps_1_percent_low"] = round(g["low"], 1) if g["low"] is not None and not g["low_seconds"] else None
    if resolution(g):
        e["resolution"] = resolution(g)
    if g["clocks"]:
        cpu = int(g["clocks"].split("/")[0])
        e["overclock"] = cpu > 1020                    # (the stock CPU clock: 1020 MHz)
    return e


def import_logs(top, write, today):
    import compat
    games = compat.load()
    by_code = {(g["game_code"], g["revision"]): i for i, g in enumerate(games)}
    changed = 0
    for code, path in logs(top):
        if not path.endswith("log.txt"):
            continue
        g = read(path, code)
        if not g["build"]:
            print("%s: an older build (no build line): shown by summary, not imported" % code)
            continue
        if g["lost"]:
            print("%s: the log is not whole, %d lines lost: not imported" % (code, g["lost"]))
            continue
        if (g["code"], g["rev"]) not in by_code:
            print("%s rev %s: not in compat/games.json (python tools/compat.py --add ROM)" % (g["code"], g["rev"]))
            continue
        i = by_code[(g["code"], g["rev"])]
        e = imported(games[i], g, today)
        diff = {k: (games[i].get(k), v) for k, v in e.items() if games[i].get(k) != v}
        print("%s: %s%s" % (g["code"], ", ".join("%s %r -> %r" % (k, *d) for k, d in diff.items()) or "nothing new",
                            "; ended %s" % g["end"] if g["end"] != "NORMAL_EXIT" else ""))
        if diff:
            games[i] = e
            changed += 1
    bad = compat.problems(games)
    if bad:
        print("\n".join(bad))
        return 1
    if write and changed:
        with open(compat.DB, "w", encoding="utf-8", newline="\n") as f:
            json.dump(games, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("compat/games.json: %d games changed; their status is yours to set, then python tools/compat.py" % changed)
    elif changed:
        print("(--write to change compat/games.json)")
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")      # (a console that cannot show a title's letters)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    s = sub.add_parser("summary")
    s.add_argument("dir")
    c = sub.add_parser("compare")
    c.add_argument("old")
    c.add_argument("new")
    i = sub.add_parser("import")
    i.add_argument("dir")
    i.add_argument("--write", action="store_true")
    i.add_argument("--date", default=datetime.date.today().isoformat())
    x = sub.add_parser("missed")
    x.add_argument("dir")
    x.add_argument("--all", action="store_true")
    x.add_argument("--least", type=float, default=0.05, metavar="MS")
    r = sub.add_parser("runs")
    r.add_argument("dir")
    r.add_argument("--plan", required=True)
    r.add_argument("--each", type=int, default=3)
    r.add_argument("--last", type=int, default=60)
    r.add_argument("--first")
    r.add_argument("--handheld", action="store_true")
    a = ap.parse_args(argv)
    if a.what == "summary":
        summary(a.dir)
    elif a.what == "runs":
        plan = [s.strip() for s in a.plan.split(",") if s.strip()]
        if not plan or len(set(plan)) != len(plan) or a.each < 1 or a.last < 10 or a.last % 10:
            ap.error("a plan of different scenes, at least one run each, and tens of seconds")
        return 1 if runs(a.dir, plan, a.each, a.last, a.first, a.handheld)[0] else 0
    elif a.what == "missed":
        missed(a.dir, a.all, a.least)
    elif a.what == "compare":
        compare(a.old, a.new)
    else:
        return import_logs(a.dir, a.write, a.date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
