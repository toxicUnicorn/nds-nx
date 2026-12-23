"""What the games' logs from the Switch say: each game's speed, how its session ended, and two sets compared.

    python tools/switch_logs.py summary DIR              a line a game of DIR's logs (DIR/<CODE>/log.txt, as on the
                                                         card's nds-nx/saves; log.txt.prev, the session before, too)
    python tools/switch_logs.py compare OLD NEW          the same games of two sets, was -> is (a baseline and now)
    python tools/switch_logs.py import DIR [--write]     what the logs say into compat/games.json: the build, frame
                                                         rates, resolution and overclock of each game there; --write
                                                         changes the file (its status is the player's to set)

A log names its build ("build: ID; commit ...; cartridge CODE rev N ..."); one with none (an older build) is shown,
not imported. A log's end: its last "exit:" line (NORMAL_EXIT, GUEST_FATAL, HOST_EXCEPTION, OUT_OF_MEMORY,
STACK_OVERFLOW); none: INCOMPLETE_LOG (the program stopped with the log not written to its end).

The numbers: the session line ("session: ... FPS on average, 1% low ...", builds that write it) or else the
"speed:" lines' frame rates (their mean, their lowest second: shown, not imported as the 1% low); from the "perf," lines, a frame's time of the ARM9,
the 3D, the captures, the 2D's waits and the interpreter (the mean of the windows, and the interpreter's highest
frame), the GPU's wait from the "speed:" lines; the 3D's scale and the clocks as last logged.
"""
import argparse
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

ENDS = ("NORMAL_EXIT", "GUEST_FATAL", "HOST_EXCEPTION", "OUT_OF_MEMORY", "STACK_OVERFLOW")
# (key, what the table calls it, a regular expression on a "perf," line), each a frame's time in ms
PERF = [("arm9", "ARM9", r": ARM9 (\d+(?:\.\d+)?)"), ("gx", "3D", r", 3D (\d+(?:\.\d+)?)"), ("cap", "captures", r"captures (\d+(?:\.\d+)?)"),
        ("wait2d", "2D waits", r"waiting for its threads (\d+(?:\.\d+)?)"), ("interp", "interpreter", r"interpreter (\d+(?:\.\d+)?) \(")]


def mean(v):
    return sum(v) / len(v) if v else None


def parse(text, code=None):
    """One log's numbers (a dict; None where the log has nothing to say)."""
    lines = text.splitlines()
    g = {"code": code, "rev": None, "low_seconds": False, "build": None, "end": "INCOMPLETE_LOG", "fps": None, "low": None, "late": None, "longest": None,
         "scale": None, "clocks": None, "gpu": None, "interp_max": None, "seconds": 0}
    fps, gpu, perf, imax = [], [], {k: [] for k, _, _ in PERF}, []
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
    g["seconds"] = 10 * len(fps)
    g["gpu"] = mean(gpu)
    for k, _, _ in PERF:
        g[k] = mean(perf[k])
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


COLUMNS = [("fps", "FPS", "%.1f"), ("low", "1% low", "%.1f"), ("arm9", "ARM9", "%.2f"), ("gx", "3D", "%.2f"),
           ("cap", "capt.", "%.2f"), ("wait2d", "2D w.", "%.2f"), ("interp", "interp.", "%.2f"), ("gpu", "GPU w.", "%.1f")]


def summary(top):
    rows = [read(p, c) for c, p in logs(top)]
    head = "%-5s %-6s %-14s %-12s %5s " % ("game", "", "end", "build", "3D") + " ".join("%7s" % t for _, t, _ in COLUMNS)
    print(head)
    for g in rows:
        print("%-5s %-6s %-14s %-12s %5s " % (g["code"], g["session"], g["end"], g["build"] or "(older)",
                                            "%dx" % g["scale"] if g["scale"] else "-")
              + " ".join("%7s" % num(g[k], f) for k, _, f in COLUMNS))
    print("(ms a frame, but FPS; a session with no speed lines has none)")
    return rows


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
        print("%s: %s; %s" % (c, end, "; ".join(parts)))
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
    a = ap.parse_args(argv)
    if a.what == "summary":
        summary(a.dir)
    elif a.what == "compare":
        compare(a.old, a.new)
    else:
        return import_logs(a.dir, a.write, a.date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
