"""Whether games run once converted: each cartridge converted, built for this computer and played without a window.

    python tools/validate.py ROM.nds|FOLDER ... [--frames 3600] [--jobs N] [--at-once 2] [--work DIR]
                             [--report FILE.json] [--input SCRIPT] [--off fold,flags,calls,blocks,regs|all] [--blocks]

Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL). Each game is played four times with the same input:

  recompiled    as on the console;
  interpreted   no recompiled code at all: a game that fails only recompiled has its fault in the
                recompiler, one that fails both ways in the machine (the timers, the DMA, the BIOS...);
  checked       each function's 1st, 10th, 100th and 1000th call is run by the interpreter and by the
                recompiled code from the same state, and what they leave is compared;
  threaded      recompiled, the 2D drawn on three threads as on the console (the others draw it on one).

A game's result is PASS, or the first of these that holds (the report has all of them, as "problems"):

  BUILD_FAILED        not a cartridge, not converted or not compiled
  TIMEOUT             one of the runs did not end in time
  INTERPRETER_CRASH   it ended early, or with an error, interpreted: the machine's fault
  NATIVE_CRASH        ... recompiled
  CHECK_FAILED        ... checked
  CHECK_INCOMPLETE    nothing was compared
  SEMANTIC_MISMATCH   a call left something else than the interpreter did: those calls are kept as
                      WORK/checked/case-*.bin, and run again alone by
                      NDS_REPLAY=case-....bin WORK/build/headless ROM.nds 0
  THREAD_MISMATCH     played with its 2D on threads, as on the console, the game's picture or RAM comes out
                      otherwise than with one thread
  NO_PROGRESS         the picture stands still from before the middle on

With --blocks the calls of the checked run are compared basic block by basic block too, also those that reach the hardware,
as far as there; "[blocks]" in WORK/checked/log.txt names the first block that leaves something else.

PASS says that this much of the game runs, not that it can be finished."""
import argparse
import concurrent.futures
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402
import rominfo                                          # noqa: E402

FRAMES = re.compile(r"(\d+) frames in ([\d.]+) s.*?2D ([0-9A-F]{8}), RAM ([0-9A-F]{8}).*?last change at (\d+)")
CHECKED = re.compile(r"checked: (\d+) functions, (\d+) calls: (\d+) alike, (\d+) different, (\d+) not")
# (the 2D on one thread, for runs that can be compared; "threaded" as on the console, its 2D on 3 threads)
MODES = {"recompiled": {}, "interpreted": {"NDS_INTERP": "1"}, "checked": {"NDS_CHECK": "1"}, "threaded": {"NDS_2D_THREADS": "3"}}
DIFFER = 3                                              # headless's exit code when calls differed


def judge(r, frames, blocks=False):
    """[(status, why)] of a game that was built, the gravest first; empty when nothing is wrong."""
    out = [("TIMEOUT", "%s: %s" % (m, r[m]["why"])) for m in MODES if r[m]["code"] == "hangs"]
    for m, status in (("interpreted", "INTERPRETER_CRASH"), ("recompiled", "NATIVE_CRASH"), ("threaded", "NATIVE_CRASH"),
                      ("checked", "CHECK_FAILED")):
        x = r[m]
        fine = (0, DIFFER) if m == "checked" else (0,)
        # (a crash of both recompiled runs is told once)
        if x["code"] != "hangs" and (x["code"] not in fine or x["frames"] != frames) and status not in {s for s, _ in out}:
            out.append((status, "%sframe %d of %d, exit code %s: %s" % ("threaded: " if m == "threaded" else "", x["frames"], frames,
                                                                         x["code"], x["why"])))
    n = r["checked"].get("checked")
    if not n or not n["alike"] + n["different"]:
        out.append(("CHECK_INCOMPLETE", "no call was compared"))
    elif n["different"] or r["checked"]["code"] == DIFFER:
        out.append(("SEMANTIC_MISMATCH", "%d of %d compared calls differ" % (n["different"], n["alike"] + n["different"])))
    if blocks and not r["checked"].get("blocks_compared"):
        out.append(("CHECK_INCOMPLETE", "no basic block was compared"))
    if r["checked"].get("blocks_differ"):
        out.append(("SEMANTIC_MISMATCH", "%d calls have a basic block that differs: %s" % (r["checked"]["blocks_differ"], r["checked"]["block_differences"][0])))
    a, b = r["recompiled"], r["threaded"]
    if a.get("picture") and b.get("picture") and (a["picture"], a["ram"]) != (b["picture"], b["ram"]):
        out.append(("THREAD_MISMATCH", "the 2D on threads, as on the console, makes another game: 2D %s RAM %s, not %s %s"
                    % (b["picture"], b["ram"], a["picture"], a["ram"])))
    still = r["recompiled"].get("last_change")
    if still is not None and still < frames // 2:
        out.append(("NO_PROGRESS", "the picture stands still from frame %d" % still))
    return out


SPOTS = [(128, 96), (60, 170), (128, 150), (196, 170)]       # the middle, and where menus put their buttons


def presses(frames):
    """The screen touched and A and START pressed, over and over; now and then a stroke across it."""
    out = ["200:A"]
    for k, t in enumerate(range(260, frames - 100, 80)):
        x, y = SPOTS[k % len(SPOTS)]
        out += ["%d:tap:%d:%d" % (t, x, y), "%d:A" % (t + 30), "%d:START" % (t + 50)]
        if k % 4 == 3:
            out.append("%d:drag:60:70:200:130:20" % (t + 60))
    return ",".join(out)


def play(exe, rom, frames, keys, out, env, limit):
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    t = time.time()
    with open(os.path.join(out, "log.txt"), "wb") as log:
        try:
            p = subprocess.run([exe, rom, str(frames), keys], stdout=subprocess.PIPE, stderr=log, timeout=limit,
                               env=runenv.clean(**{"NDS_OUT": out, "NDS_2D_THREADS": "0", "NDS_COVERAGE": os.path.join(out, "coverage.txt"), **env}))
            code, text = p.returncode, p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            code, text = "hangs", ""
    m = FRAMES.search(text)
    r = {"code": code, "seconds": round(time.time() - t, 1), "frames": int(m[1]) if m else 0}
    if m:
        r.update(picture=m[3], ram=m[4], last_change=int(m[5]))
    with open(os.path.join(out, "log.txt"), encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    r["replaced"] = sum("is not as it was built" in x for x in lines)
    r["interpreted"] = sum("interpreted" in x for x in lines)
    i = re.search(r"interpreted: (\d+) instructions", text)
    r["interpreted_instructions"] = int(i[1]) if i else 0
    r["why"] = "over %d s" % limit if code == "hangs" else \
        next((x for x in lines if "fatal" in x.lower()), lines[-1] if lines else "")[:300]
    c = CHECKED.search(text)
    if c:
        r["checked"] = dict(zip(("functions", "calls", "alike", "different", "not_comparable"), map(int, c.groups())))
        r["differences"] = [x[8:] for x in lines if x.startswith("[check]")][:20]
    b = re.search(r"blocks: ((\d+) compared.*?(\d+) different.*)", text)
    if b:
        r["blocks"], r["blocks_compared"], r["blocks_differ"] = b[1], int(b[2]), int(b[3])
        r["block_differences"] = [x[9:] for x in lines if x.startswith("[blocks]")][:20]
    return r


def digest(rom):
    h = hashlib.sha256()
    with open(rom, "rb") as f:
        while part := f.read(1 << 20):
            h.update(part)
    return h.hexdigest()


def place(code, sha):
    """The folder of a cartridge, in --work: its code as far as it is letters and digits, and its hash."""
    return "%s-%s" % (re.sub(r"[^A-Za-z0-9]", "_", code)[:8], sha[:12])


def one(rom, sha, a):
    r = {"rom": os.path.basename(rom), "sha256": sha, "status": "BUILD_FAILED", "problems": []}

    def fails(why):
        r["result"] = why
        r["problems"].append(["BUILD_FAILED", why])
        return r
    try:
        info = rominfo.read(rom)
    except (OSError, ValueError) as e:
        return fails("not a cartridge: %s" % e)
    r.update(code=info["code"], name=info.get("name") or info["title"])
    work = os.path.join(a.work, place(info["code"], sha))
    code, made = os.path.join(work, "code"), os.path.join(work, "build")
    r["work"] = work
    os.makedirs(work, exist_ok=True)
    with open(os.path.join(work, "rom.txt"), "w", encoding="utf-8") as f:
        f.write(os.path.abspath(rom) + "\n")

    prof = a.profiles and os.path.join(a.profiles, os.path.basename(work), "profile.txt")
    prof = prof if prof and os.path.exists(prof) else None
    r["profile"] = prof

    def step(name, *cmd):
        t = time.time()
        with open(os.path.join(work, name + ".txt"), "wb") as f:
            ok = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT).returncode == 0
        r[name + "_seconds"] = round(time.time() - t, 1)
        if not ok:
            fails("%s fails: see %s" % (name, os.path.join(work, name + ".txt")))
        return ok

    if not step("convert", build.core(), "recompile", os.path.abspath(rom), "--out", code, "--jobs", str(a.jobs),
                "--coverage", os.path.join(work, "coverage.txt"), *(["--off", a.off] if a.off else []), *["--blocks"] * a.blocks,
                *(["--profile", prof] if prof else [])):
        return r
    if not (step("configure", "cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made,
                 "-DRECOMP_DIR=" + code, "-DOPT=" + a.opt, "-DCMAKE_BUILD_TYPE=None", "-DCHECKED=1")
            and step("compile", "ninja", "-C", made, "-j", str(a.jobs))):
        return r
    keys, limit = a.input or presses(a.frames), 30 + a.frames // 20
    with concurrent.futures.ThreadPoolExecutor(len(MODES)) as ex:
        runs = {m: ex.submit(play, os.path.join(made, "headless"), os.path.abspath(rom), a.frames, keys,
                             os.path.join(work, m), env, limit) for m, env in MODES.items()}
        r.update({m: x.result() for m, x in runs.items()})
    r["problems"] = judge(r, a.frames, a.blocks)
    r["status"] = r["problems"][0][0] if r["problems"] else "PASS"
    r["result"] = "; ".join(why for _, why in r["problems"])
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("roms", nargs="+")
    ap.add_argument("--frames", type=int, default=3600)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="for each game")
    ap.add_argument("--at-once", type=int, default=2, help="how many games")
    ap.add_argument("--opt", default="-O0", help="the recompiled code's optimisation")
    ap.add_argument("--off", default="", help="the core's optimisations off: fold,flags,calls,blocks,regs or all (to tell which one a fault comes of)")
    ap.add_argument("--blocks", action="store_true", help="the checked run compares basic block by basic block too")
    ap.add_argument("--conservative", action="store_true", help="the same as --off all")
    ap.add_argument("--profiles", help="profile.py's folder: each game converted with its profile, when it has one")
    ap.add_argument("--input", help="as platform/headless takes it (default: touches, A and START)")
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/validate"))
    ap.add_argument("--report", help="everything measured, as JSON")
    ap.add_argument("--baseline", help="an earlier --report: what got better or worse since")
    a = ap.parse_args()
    if a.conservative:
        a.off = "all"
    roms = []
    for r in a.roms:
        roms += sorted(glob.glob(os.path.join(glob.escape(r), "**", "*.nds"), recursive=True)) if os.path.isdir(r) else [r]
    if not roms:
        sys.exit("no .nds there")
    if not build.core():
        sys.exit("the recompiler is not built: bash core/build.sh")
    games = {}                                          # (one cartridge under two names is played once)
    for f in roms:
        try:
            games.setdefault(digest(f), f)
        except OSError as e:
            sys.exit("%s: %s" % (f, e))
    done = []
    with concurrent.futures.ThreadPoolExecutor(a.at_once) as ex:
        for f in concurrent.futures.as_completed([ex.submit(one, rom, sha, a) for sha, rom in games.items()]):
            r = f.result()
            done.append(r)
            print("%-28s %-17s %s" % (r["rom"][:28], r["status"], r["result"]), flush=True)
            c = r.get("checked", {}).get("checked")
            if c:
                print("%-28s   %d functions checked, %d calls alike, %d different, %d not comparable; %d functions replaced in memory"
                      % ("", c["functions"], c["alike"], c["different"], c["not_comparable"], r["recompiled"]["replaced"]), flush=True)
            if r.get("checked", {}).get("blocks"):
                print("%-28s   blocks: %s" % ("", r["checked"]["blocks"]), flush=True)
            if a.report:
                with open(a.report, "w", encoding="utf-8") as out:
                    json.dump(done, out, ensure_ascii=False, indent=1)
    good = sum(r["status"] == "PASS" for r in done)
    causes = {}                                         # the same cause in many games is one thing to fix
    for r in done:
        for status, why in r["problems"]:
            causes.setdefault((status, re.sub(r"[0-9A-F]{8}|\d+", "N", why)[:90]), []).append(r["rom"])
    if causes:
        print("\nby cause:")
        for (status, why), roms in sorted(causes.items(), key=lambda x: -len(x[1])):
            print("  %3d  %-17s %s  (%s)" % (len(roms), status, why, ", ".join(roms[:6])))
    if a.baseline:
        with open(a.baseline, encoding="utf-8") as f:
            was = {r.get("sha256"): r for r in json.load(f)}
        print("\nsince %s:" % a.baseline)
        for r in done:
            old = was.get(r["sha256"], {}).get("status")
            if old and old != r["status"]:
                print("  %-28s %s -> %s" % (r["rom"], old, r["status"]))
    print("%d of %d pass" % (good, len(done)))
    sys.exit(good != len(done))


if __name__ == "__main__":
    main()
