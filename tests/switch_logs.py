"""What tools/switch_logs.py reads in a log from the Switch, and what it imports: python tests/switch_logs.py"""
import os
import sys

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

    print("cases: %d run, %d failed" % (len(ran), len(bad)))
    print("\n".join(bad) if bad else "switch_logs: all as expected")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
