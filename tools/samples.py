#!/usr/bin/env python3
"""python3 tools/samples.py LOG game.elf [-n 40] [--at NAME] [--by NAME]: whose the places are that a build made with --sample put
into its log (platform/switch/sample.h). The functions with the most of them; --at: the places within one function; --by: who
called one that calls no other."""
import argparse
import bisect
import re
import shutil
import subprocess


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log")
    ap.add_argument("elf")
    ap.add_argument("-n", type=int, default=40)
    ap.add_argument("--at")
    ap.add_argument("--by")
    ap.add_argument("--nm", default=shutil.which("nm"))
    a = ap.parse_args()
    got, called = {}, {}
    with open(a.log, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("sample "):
                w = line.split()[1:]
                for p, lr, n in zip(w[::3], w[1::3], w[2::3]):
                    p, lr, n = int(p, 16), int(lr, 16), int(n)
                    got[p] = got.get(p, 0) + n
                    called[p, lr] = called.get((p, lr), 0) + n
            elif "] sample: " in line:
                print(line.split("] ", 1)[1].strip())
    names = []
    for line in subprocess.run([a.nm, "-C", "--defined-only", a.elf], capture_output=True, text=True, check=True).stdout.splitlines():
        m = re.match(r"([0-9a-f]+) [tTwWiu] (.*)", line)
        if m and not m[2].startswith("$"):
            names.append((int(m[1], 16), m[2]))
    names.sort()
    starts = [x[0] for x in names]

    def whose(p):
        i = bisect.bisect_right(starts, p) - 1
        return names[i][1] if i >= 0 else "?"
    by, places, total = {}, {}, sum(got.values()) or 1
    for p, n in got.items():
        name = whose(p)
        by[name] = by.get(name, 0) + n
        places.setdefault(name, []).append((p, n))
    game = sum(n for k, n in by.items() if re.search(r"::f_[0-9A-F]{8}", k))
    print("%d places, %d functions; %.1f%% in the game's own code" % (len(got), len(by), 100 * game / total))
    if a.by:
        of = {}
        for (p, lr), n in called.items():
            if a.by in whose(p):
                of[whose(lr), lr] = of.get((whose(lr), lr), 0) + n
        for (k, lr), n in sorted(of.items(), key=lambda x: -x[1])[:a.n]:
            print("%7d  %8x  %s" % (n, lr, k[:110]))
        return
    if a.at:
        for k in by:
            if a.at in k:
                for p, n in sorted(places[k]):
                    print("%8x %6d  %s" % (p, n, k[:60]))
        return
    for k, n in sorted(by.items(), key=lambda x: -x[1])[:a.n]:
        print("%6.2f%% %7d  %5d places  %s" % (100 * n / total, n, len(places[k]), k[:110]))


if __name__ == "__main__":
    main()
