"""What tools/switch_logs.py reads in a log from the Switch, and what it imports: python tests/switch_logs.py"""
import contextlib
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import switch_logs                                      # noqa: E402

NEW = """[    0:000 -] build: 0123456789ab; commit abc; cartridge YM7E rev 0, sha256 00; runtime contract 1; -O2; gcc
[  553:192 -] speed: 58.4 FPS, 58 new pictures, the longest frame 23.9 ms (1 of the last 10 s below 58); a frame: game 15.8 ms (2D waited for 0.8; captures: the GPU waited for 1.6, its 3D converted 0.1, composed 0.1), drawing 0.6, GPU waited for 0.5; 3D 6x; CPU/GPU/memory 1020/768/1600 MHz
[  553:192 -] perf, 554 frames: emulation 7.00 ms a frame (P95 17.55, P99 22.44, max 29.53): ARM9 1.10, ARM7 0.37, interpreter 0.010 (0.1%; max 0.300 in a frame), 2D 0.29 (and waiting for its threads 0.76, 1 times a frame of 563), captures 3.36, 3D 0.65, sound 0.13, other 0.33
[ 1077:192 -] speed: 52.0 FPS, 52 new pictures, the longest frame 23.5 ms (10 of the last 10 s below 58); a frame: game 18.0 ms, drawing 0.6, GPU waited for 1.5; 3D 6x; CPU/GPU/memory 1785/768/1600 MHz
[ 1077:192 -] perf, 524 frames: emulation 17.18 ms a frame (P95 21.24, P99 21.48, max 28.86): ARM9 2.10, ARM7 0.43, interpreter 0.030 (0.2%; max 0.500 in a frame), 2D 0.25 (and waiting for its threads 0.24, 1 times a frame of 556), captures 11.64, 3D 1.35, sound 0.17, other 0.35
[ 1100:000 -] session: 1100 frames in 19.9 s: 55.30 FPS on average, 1% low 41.2 FPS (its frames 24.3 ms), 99% of frames within 23.1 ms, 3 over 33.4 ms, the longest 40.2 ms
[ 1100:000 -] exit: NORMAL_EXIT
"""

OLD = """[  553:192 -] speed: 58 FPS, 58 new pictures, the longest frame 23.9 ms; a frame: game 15.8 ms, drawing 0.6, GPU waited for 0.0; 3D 4x; CPU/GPU/memory 1020/768/1600 MHz
[ 1077:192 -] speed: 50 FPS, 50 new pictures, the longest frame 23.5 ms; a frame: game 18.0 ms, drawing 0.6, GPU waited for 1.0; 3D 4x; CPU/GPU/memory 1020/768/1600 MHz
    stack: 037FF0D4
"""


def main():
    bad, ran = [], []

    def check(what, got, want):
        ran.append(what)
        if got != want:
            bad.append("%s: %r, not %r" % (what, got, want))

    g = switch_logs.parse(NEW, "dir")
    check("code and revision from the build line", (g["code"], g["rev"]), ("YM7E", 0))
    check("build", g["build"], "0123456789ab")
    check("end", g["end"], "NORMAL_EXIT")
    check("FPS from the session line", (g["fps"], g["low"], g["late"], g["longest"]), (55.3, 41.2, 3, 40.2))
    check("ARM9", round(g["arm9"], 3), 1.6)
    check("3D", round(g["gx"], 3), 1.0)
    check("captures", round(g["cap"], 3), 7.5)
    check("2D waits", round(g["wait2d"], 3), 0.5)
    check("interpreter", (round(g["interp"], 3), g["interp_max"]), (0.02, 0.5))
    check("GPU wait", g["gpu"], 1.0)
    check("scale and clocks: the last logged", (g["scale"], g["clocks"]), (6, "1785/768/1600"))

    gone = "[log: 7 lines were lost: the card did not take them in time]\n"
    part = NEW.replace("[ 1100:000 -] session:", gone + "[ 1100:000 -] session:")
    p = switch_logs.parse(part, "dir")
    check("a log with lines lost is told so, its end and numbers as they are", (p.pop("lost"), p), (7, {k: v for k, v in g.items() if k != "lost"}))
    check("... and a whole one is not", g["lost"], 0)
    check("... by missed too", [switch_logs.interpreted(x)["lost"] for x in (NEW, part)], [0, 7])
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as said:
        for code, text in (("AAAA", NEW), ("BBBB", part)):
            os.mkdir(os.path.join(d, code))
            with open(os.path.join(d, code, "log.txt"), "w") as f:
                f.write(text)
        switch_logs.summary(d)
        switch_logs.import_logs(d, False, "2026-12-30")
    rows = said.getvalue().splitlines()
    with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as said:
        for side, text in (("old", NEW), ("new", part)):
            os.makedirs(os.path.join(d, side, "AAAA"))
            with open(os.path.join(d, side, "AAAA", "log.txt"), "w") as f:
                f.write(text)
        switch_logs.compare(os.path.join(d, "old"), os.path.join(d, "new"))
        switch_logs.compare(os.path.join(d, "old"), os.path.join(d, "old"))
    check("a comparison says which side is not whole", [ln.split("  (")[1:] for ln in said.getvalue().splitlines()], [["NOT WHOLE, the new log: 7 lines lost)"], []])
    check("the summary marks that one alone", [ln.split()[0] for ln in rows if "NOT WHOLE: 7 lines lost" in ln], ["YM7E"])
    check("... and it is not imported", [ln for ln in rows if "not imported" in ln], ["BBBB: the log is not whole, 7 lines lost: not imported"])
    wait = NEW.replace("captures: the GPU waited for 1.6,", "captures: the last picture waited for 5.1, the GPU waited for 1.6,")
    check("the captures' wait for the last picture is not the GPU's", (wait != NEW, switch_logs.parse(wait, "dir")), (True, g))

    o = switch_logs.parse(OLD, "AMCE")
    check("an older build: no build", (o["build"], o["code"]), (None, "AMCE"))
    check("no exit line", o["end"], "INCOMPLETE_LOG")
    check("FPS from the seconds", (o["fps"], o["low"]), (54.0, 50.0))
    check("no perf lines", o["arm9"], None)

    entry = {"game_code": "YM7E", "status": "minor", "build": "v0.5.0", "tested_at": "2026-12-23", "fps_average": None,
             "fps_1_percent_low": None, "resolution": "max", "overclock": False, "issues": ["x"]}
    e = switch_logs.imported(entry, g, "2026-12-30")
    check("imported", {k: e[k] for k in ("build", "tested_at", "fps_average", "fps_1_percent_low", "resolution", "overclock")},
          {"build": "0123456789ab", "tested_at": "2026-12-30", "fps_average": 55.3, "fps_1_percent_low": 41.2,
           "resolution": "6x", "overclock": True})
    check("status and issues kept", (e["status"], e["issues"]), ("minor", ["x"]))
    crash = switch_logs.parse(NEW.replace("[ 1100:000 -] session:", "[ 1100:000 -] (no) session:"), "dir")
    e = switch_logs.imported(entry, crash, "2026-12-30")
    check("no session line: the seconds' mean, no 1% low", (e["fps_average"], e["fps_1_percent_low"]), (55.2, None))
    check("a damaged number is not read", switch_logs.parse("[ 1:0 -] speed: 1.2.3 FPS, x", "X")["fps"], None)
    check("the entry itself unchanged", entry["build"], "v0.5.0")

    # the geometry on the 2D's cores (gx_deferred)
    more = "; 3D a frame: 45460 words, 1347 matrix commands, 9239 vertices, 2948 polygons (604 kept); the geometry on the 2D's threads: 3.20 ms a frame there, 0.10 waited for, 1.0 times a frame; 0.0 with no room left, at most 9000 words behind"
    t = switch_logs.parse(NEW.replace("other 0.35", "other 0.35" + more), "dir")
    check("the geometry on other cores", (t["gxthere"], t["gxwait"], round(t["gx"], 3)), (3.2, 0.1, 1.0))
    check("... and where it is not", (g["gxthere"], g["gxwait"]), (None, None))

    # the lines of a measured window (gpu_time.h's and frames.h's own words, as tests/display.cpp has them)
    measured = """[  1:0 -] display: left out of the 3D's picture, for a measurement: Textures
[  2:0 -] window: 100 frames in 1.63 s: 61.43 FPS on average; from one to the next 16.280 ms, P95 16.000, P99 20.000, the longest 40.000; %s
[  2:0 -] gpu, 2 pictures: 11.050 ms a frame with the captures; a picture 10.500 ms on average, P95 12.000, P99 12.500; the slowest 13.000 (at VBlank 101: 3D 10.000, fog and edges 1.000, 2D up 0.200, screens 0.800)
[  2:0 -] gpu passes, ms: 3D 9.000 (P95 10.000, 2 times); fog and edges %s; 2D up 0.200 (P95 0.200, 2 times); screens 0.800 (P95 0.800, 2 times); 1x 3D 1.000 (P95 1.000, 1 times); 1x fog and edges none; 1x copied 0.100 (P95 0.100, 1 times)
[  2:0 -] gpu fragments, pictures: 2.000 layers shaded, 0.750 passed (786432 and 294912 of 393216 pixels)
[  2:0 -] gpu captures: 1 waited for, 0 of a clear plane alone, 1 the same picture again; a wait 8.600 ms: the pictures before it 7.000, else before it 0.000, its 1x 3D 1.000, its copy 0.100, after 0.500
[  2:0 -] textures: a frame's decoding 0.333 ms, comparing 0.250 ms, the most in one 1.500 ms (1024 texels at most); 4 asked for, 2 found, 1 new, 0 changed, 0 put out; 1024 texels made
"""
    m = switch_logs.parse(measured % ("nothing changed", "1.500 (P95 1.500, 1 times)"), "A2DE")
    check("the window's and the GPU's numbers", {k: m[k] for k, _, _ in switch_logs.WINDOW},
          {"p95": 16.0, "p99": 20.0, "own": 11.05, "own95": 12.0, "own99": 12.5, "g3d": 9.0, "gfog": 1.5, "gscr": 0.8, "g1x": 1.0, "layers": 2.0,
           "texdec": 0.333, "texcmp": 0.25, "texmost": 1.5, "capw": 8.6, "cappic": 7.0})
    more = "[  %d:0 -] textures: a frame's decoding %.3f ms, comparing 0.100 ms, the most in one %.3f ms (9 texels at most); 4 asked for\n"
    second = "[  %d:0 -] speed: 60.0 FPS, the longest frame 17.0 ms (0 of the last 10 s below 58); a frame: game 9.0 ms, drawing 0.6, GPU waited for 1.0; 3D 5x; CPU/GPU/memory 1020/307/1331 MHz\n"
    three = "".join(second % k + more % (k, k, 10 - k) for k in range(1, 6))
    t = switch_logs.parse(three, "A2DE")
    check("the textures' most is the most of all windows, the rest their mean", (t["texdec"], t["texmost"]), (3.0, 9.0))
    t = switch_logs.parse(three, "A2DE", 2)
    check("... and of the last windows alone, where those are asked for", (t["texdec"], t["texmost"]), (3.5, 7.0))
    check("nothing changed, and what was left out", (m["changed"], m["test"]), ([], "Textures"))
    m = switch_logs.parse(measured % ("changed: clocks, the menu", "none"), "A2DE")
    check("a pass that was not there is none, not 0", (m["gfog"], m["changed"]), (None, ["clocks, the menu"]))
    check("an older log has none of it", (g["p95"], g["own"], g["texdec"], g["changed"]), (None, None, None, []))

    # a series of runs: 4 scenes, 3 each, in the folder as the card has it
    def session(fps, scale=6, windows=9, how="; docked, the 3D's scale fixed", clocks="1020/768/1600", end="NORMAL_EXIT", whole="; in 10 s: %.2f FPS, game 9.00 ms, GPU %.2f ms"):
        out = ["[ 0:000 -] build: 0123456789ab; commit abc; cartridge A2DE rev 0, sha256 00; x"]
        for w in range(windows):
            v = fps if 2 <= w < windows - 1 else 5.0        # (the way into the scene and out of it)
            out += ["[ %d:0 -] speed: %.1f FPS, the longest frame 17.0 ms (0 of the last 10 s below 58); a frame: game 9.0 ms, drawing 0.6, "
                    "GPU waited for 9.9; 3D %dx; CPU/GPU/memory %s MHz%s%s" % (w, 60.0, scale, clocks, how, whole and whole % (v, scale)),
                    "[ %d:0 -] perf, 600 frames: emulation 7.00 ms a frame: ARM9 %.2f, ARM7 0.37, 3D 0.65, sound 0.13" % (w, v / 10)]
        return "\n".join(out + ["[ 9:0 -] exit: " + end]) + "\n"

    def series(sessions, first=None, beside=False):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "logs"))
            names = ["logs/%04d.txt" % (k + 9995) for k in range(len(sessions) - 2)] + ["log.txt.prev", "log.txt"]
            for n, s in zip(names[-len(sessions):], sessions):
                with open(os.path.join(d, n), "w") as f:
                    f.write(s)
            if beside:
                with open(os.path.join(d, "log-0001.txt"), "w") as f:
                    f.write(session(1, 1))
            with contextlib.redirect_stdout(io.StringIO()) as said:
                wrong, of = switch_logs.runs(d, ["map 1x", "map 6x", "level 1x", "level 6x"], 3, 60, first)
            return wrong, {s: [g["fps"] for g in v] for s, v in of.items()}, said.getvalue()

    plan = [(50 + k, 6 if k // 3 % 2 else 1) for k in range(12)]
    ok = [session(f, s) for f, s in plan]
    wrong, of, said = series(ok)
    check("12 runs as planned, past the number 9999", (wrong, of), ([], {"map 1x": [50, 51, 52], "map 6x": [53, 54, 55], "level 1x": [56, 57, 58], "level 6x": [59, 60, 61]}))
    check("the mean and the spread", "map 6x       FPS      54.0 (53.0 to 55.0, 3 runs)" in said and "GPU w.   6.0 (6.0 to 6.0, 3 runs)" in said, True)
    check("short ones before them left out, older ones too", series([session(1), session(2, windows=6)] + ok)[:2], ([], of))
    lost = [session(1, 1), session(50, 1, windows=6)] + ok[1:]       # (the first new run too short, an old one long enough)
    check("a short one among them, an older run in its place: told", len(series(lost)[0]), 1)
    check("... with the series' first log said: a run too few", any("the last ones are missing" in w for w in series(lost, "9996")[0]), True)
    check("a short one among them, the first log said: left out", series([session(1)] + ok[:5] + [session(3, windows=0)] + ok[5:], "9996")[:2], ([], of))
    check("one run too many since the first: told", len(series([session(1, 1)] + ok, "9995")[0]) >= 1, True)
    check("a log that is not whole: told", [w.split(": ", 1)[1] for w in series(ok[:4] + [gone + ok[4]] + ok[5:])[0]], ["the log is not whole: 7 lines lost"])
    check("logs beside logs/: told", any("order is not known" in w for w in series(ok, beside=True)[0]), True)
    says = "[ 0:000 -] logs: the log before the last session's could not be kept, and is lost\n"
    check("a log lost within the series: told", len(series(ok[:4] + [says + ok[4]] + ok[5:])[0]), 1)
    check("... and in a short session of it, the first log said", len(series(ok[:4] + [says + session(1, windows=0)] + ok[4:], "9995")[0]), 1)
    for k in (0, 1, 2):                                 # (session k says it: what was lost was played before session k - 1)
        said = ok[:k] + [says + ok[k]] + ok[k + 1:]
        check("said in the series' run %d" % (k + 1), [len(series(said, f)[0]) for f in ("9995", None)], [int(k == 2)] * 2)
    check("one lost before it: no matter", series([says + session(1)] + ok)[0], [])
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(os.path.join(d, "game"))
        for k, text in enumerate(ok[:10]):
            with open(os.path.join(d, "game", "log-%04d.txt" % (k + 1)), "w") as f:
                f.write(text)
        for n, text in zip(("log.txt.prev", "log.txt"), ok[10:]):
            with open(os.path.join(d, "game", n), "w") as f:
                f.write(text)
        was = os.getcwd()
        os.chdir(d)
        with contextlib.redirect_stdout(io.StringIO()):
            got = [switch_logs.runs(p, ["map 1x", "map 6x", "level 1x", "level 6x"], 3, 60)[0] for p in ("./game", "game/", os.path.join(d, "game"))]
        os.chdir(was)
    check("the logs beside alone, however the folder is written", got, [[], [], []])
    for first, told in (("log-0001", True), ("9996", True), ("log.txt.prev", False), ("log.txt", False)):
        said = series(ok, first, beside=True)[0]
        check("... with --first %s" % first, any("order is not known" in w for w in said), told)
    check("one run too few", len(series(ok[:11])[0]), 1)
    for what, other in (("another scale", session(51, 6)), ("lowered when slow", session(51, 1, how="; docked, the 3D's scale lowered when slow")),
                        ("in the hand", session(51, 1, how="; handheld, the 3D's scale fixed")), ("not said how", session(51, 1, how="")),
                        ("the last second alone", session(51, 1, whole="")), ("a pause in it", session(51, 1, whole="; in 14 s: %.2f FPS, game 9.00 ms, GPU %.2f ms")),
                        ("a crash", session(51, 1, end="GUEST_FATAL")), ("no load shown", "\n".join(x for x in session(51, 1).splitlines() if "perf" not in x)),
                        ("the load shown for a part of it", "\n".join(x for x in session(51, 1).splitlines() if "perf" not in x or x.startswith("[ 3:")))):
        check(what + ": told, once", len(series(ok[:1] + [other] + ok[2:])[0]), 1)
    check("a boost: told, and that the runs differ", len(series(ok[:1] + [session(51, 1, clocks="1785/768/1600")] + ok[2:])[0]), 2)
    for clocks in ("1020/921/1600", "1020/0/0"):
        check("all at %s: told of each" % clocks, len(series([session(f, s, clocks=clocks) for f, s in plan])[0]), 12)
    check("another build: told", len(series(ok[:1] + [ok[1].replace("0123456789ab", "ffffffffffff")] + ok[2:])[0]), 1)

    # in the hands, one clock raised at a time, and a test
    hand = "; handheld, the 3D's scale fixed"
    window = "[ 5:0 -] window: 356 frames in 10.01 s: 35.56 FPS on average; from one to the next 28.120 ms, P95 33.400, P99 33.500, the longest 50.100; %s\n"

    def hands(sessions, plan=("map 5x", "map 5x 1963/307/1331", "map 5x test textures")):
        with tempfile.TemporaryDirectory() as d:
            for n, s in zip(("log-0001.txt", "log.txt.prev", "log.txt"), sessions):
                with open(os.path.join(d, n), "w") as f:
                    f.write(s)
            with contextlib.redirect_stdout(io.StringIO()) as said:
                return switch_logs.runs(d, list(plan), 1, 60, None, True)[0], said.getvalue()
    left = "[ 1:0 -] display: left out of the 3D's picture, for a measurement: Textures\n"

    def with_window(s, how):                            # (in the fifth of its windows)
        at = s.index("[ 5:0 -] perf")
        return s[:at] + window % how + s[at:]
    good = [with_window(session(35, 5, how=hand, clocks="1020/307/1331"), "nothing changed"), session(36, 5, how=hand, clocks="1963/307/1331"),
            left + session(50, 5, how=hand, clocks="1020/307/1331")]
    wrong, said = hands(good)
    check("in the hands, other clocks and a test, as planned", wrong, [])
    check("the P95 told", "map 5x       P95      33.40 (33.40 to 33.40, 1 runs)" in said, True)
    check("other clocks not said in the plan", len(hands([good[0], good[1], good[2]], ("map 5x", "again 5x", "map 5x test"))[0]), 2)
    check("a test not said in the plan, and one said and not made", len(hands([good[2], good[1], good[0]])[0]), 2)
    check("docked, where the hands were asked for", len(hands([session(35, 5)] + good[1:])[0]), 2)
    check("something changed in the measurement", [w for w in hands([with_window(good[2][len(left):], "changed: the menu")] + good[1:])[0]],
          ["log-0001.txt (map 5x): changed in the measurement: the menu"])

    # the code the recompiler missed: its cost by place and by cause
    head = "[ 0:0 -] build: 0123456789ab; commit abc; cartridge %s rev 0, sha256 00; runtime contract 1\n"
    perf = ("[ 9:192 -] perf, %d frames: emulation 10.00 ms a frame (P95 11.00): ARM9 1.00, ARM7 1.00, interpreter %.3f (9.0%%; max 2.0 in a frame), other 0.40; "
            "interpreter entries 9 (calls back into recompiled code 1), code writes 7, stale %d%s; 3D a frame: 1 words; the slowest frames: frame 8: 7.8 ms (ARM9 2.7; stale 12)\n")
    most = "; interpreted the most: ARM9 01FF87D8 %.1f ms (99 instructions) in 4 calls, ARM7 03801BD7 50.0 ms (9 instructions) in 2 calls"
    why = ("[ 1:0 9] ARM9: a jump to 01FF87D8, not known beforehand (for 020D8A5C): interpreted\n"
           "[ 1:0 7] ARM7: 03801BD7 interpreted (lr 00000000): no module holds it\n[ 1:0 9] ARM9: 03801BD7 is not as it was built: interpreted (lr 0)\n")
    one = head % "AAAE" + why + perf % (100, 2, 300, most % 150) + perf % (300, 1, 100, most % 250)
    m = switch_logs.interpreted(one)
    check("the interpreter: frames, its time, the emulation's, the worst window, stale", (m["frames"], m["ms"], m["whole"], m["worst"], m["stale"]), (400, 500.0, 4000.0, 2.0, 400))
    check("a place: its time, calls and cause, by the processor too", m["places"], {(9, "01FF87D8"): [400.0, 8, "jump"], (7, "03801BD7"): [100.0, 4, "no module"]})
    for line, cause in (("ARM9: 01FF87D8 is not as it was built: interpreted (lr 0)", "changed"), ("ARM9: a context goes to 01FF87D8 (lr 0), saved by nothing known: interpreted", "context"),
                        ("ARM9: 01FF87D9 interpreted (lr 0): no module holds it", "-")):
        got = switch_logs.interpreted("[ 1:0 9] " + line + "\n" + perf % (100, 2, 0, most % 150))["places"][9, "01FF87D8"][2]
        check("cause: " + line, got, cause)
    both = "[ 1:0 9] ARM9: 01FF87D8 is not as it was built: interpreted (lr 0)\n[ 1:0 9] ARM9: a jump to 01FF87D8, not known beforehand (for 0): interpreted\n"
    check("two causes of one place", switch_logs.interpreted(both + both + perf % (100, 2, 0, most % 150))["places"][9, "01FF87D8"][2], "changed+jump")
    with tempfile.TemporaryDirectory() as d:
        for n, s in (("old", head % "AAAE" + perf % (100, 9, 0, "")), ("new", one), ("other", head % "BBBE" + perf % (2000, 0.5, 0, "")), ("cut", head % "BBBE"), ("none", head % "CCCE" + perf % (100, 0, 0, "")), ("no code", perf % (100, 9, 0, ""))):
            os.mkdir(os.path.join(d, n))
            with open(os.path.join(d, n, "log.txt"), "w") as f:
                f.write(s)
            os.utime(os.path.join(d, n, "log.txt"), (5, 5) if n == "old" else (12, 12) if n == "cut" else (9, 9))
        with contextlib.redirect_stdout(io.StringIO()) as said:
            shown, by = switch_logs.missed(d)
            every = switch_logs.missed(d, True)[0]
    check("each cartridge's newest log, the dearest first, the clean one left out", [(g["code"], g["ms"]) for g in shown], [("AAAE", 500.0), ("BBBE", 1000.0)])
    check("every log", [g["ms"] for g in every], [900.0, 500.0, 1000.0])
    check("a newest log without a measurement: told", "BBBE: %s ended before its first measurement; an older log" % os.path.join(d, "cut", "log.txt") in said.getvalue(), True)
    check("by cause, and what is not named", {k: (round(v[0], 3), sorted(v[1])) for k, v in by.items()},
          {"jump": (1.0, ["AAAE"]), "no module": (0.25, ["AAAE"]), "not named": (0.5, ["BBBE"])})
    check("its line", "AAAE  0123456789ab       1.25  12.5%   2.00    1.0  ARM9 01FF87D8 1.00, 8, jump; ARM7 03801BD7 0.25, 4, no module" in said.getvalue(), True)

    print("cases: %d run, %d failed" % (len(ran), len(bad)))
    print("\n".join(bad) if bad else "switch_logs: all as expected")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
