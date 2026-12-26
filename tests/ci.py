"""What GitHub Actions does around tests/check.py (.github/workflows), so that it can be done anywhere:

    python tests/ci.py core                 the versions of the tools, and core/bin/nds-core for Linux
    python tests/ci.py mark                 beside core/bin/nds-core, its sum and that of the sources it was just built from
    python tests/ci.py summary FILE         check.py's --json as a table (into GitHub's summary of the run)
    python tests/ci.py speed CODE FILE      benchmark.py's exit code and --json: red, a warning, or nothing to say
    python tests/ci.py version              the release's version: one, wherever it is written
    python tests/ci.py inno DIR             Inno Setup, the version below, into DIR (Windows)
    python tests/ci.py artifact KIND DIR    KIND's files copied into DIR, a new folder, to be uploaded
    python tests/ci.py sums DIR             DIR's files against its SHA256SUMS

An artifact holds the files its kind names and no others, and nothing that looks like a game, a save, an archive or
a path of someone's computer: with one of those there is no artifact, and the job fails."""
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUST = "1.100.1"
INNO = ("https://github.com/jrsoftware/issrc/releases/download/is-6_5_4/innosetup-6.5.4.exe", "fa73bf47a4da250d185d07561c2bfda387e5e20db77e4570004cf6a133cc10b1")
KINDS = {"checks": ["checks.json", "fuzz*/failures.txt"],                                  # under check.py's --out
         "mutants": ["runtime.json"],                                                      # under mutants.py's --out
         "speed": ["speed.json"],                                                          # benchmark.py's --json
         "windows": ["core/bin/nds-nx.exe", "core/bin/nds-core.exe"],                      # under the repository
         "release": ["dist/nds-nx-*-setup.exe"]}
GAME = (".nds", ".nro", ".sav", ".srl", ".elf", ".nacp", ".bin", ".3d")
ARCHIVE = (b"PK\3\4", b"\x1f\x8b", b"\xfd7zXZ", b"7z\xbc\xaf", b"Rar!", b"BZh", b"\x28\xb5\x2f\xfd")
SOMEONE = re.compile(rb"/home/(?!runner\b)[\w.-]+|/Users/(?!runner\b)[\w.-]+|/mnt/[a-z]/|[A-Za-z]:[\\/]+Users[\\/]+(?!runneradmin\b)[\w.-]+", re.I)


def core_sources(root=ROOT):
    """The sum of what the recompiler is built from, whatever the ends of the lines."""
    h = hashlib.sha256()
    for p in sorted(glob.glob(os.path.join(root, "core", "src", "**", "*.rs"), recursive=True)) + [os.path.join(root, *x) for x in (("core", "Cargo.toml"), ("Cargo.toml",), ("Cargo.lock",))]:
        with open(p, "rb") as f:
            b = f.read().replace(b"\r\n", b"\n")
        h.update(b"%s %d\n" % (os.path.relpath(p, root).replace(os.sep, "/").encode(), len(b)) + b)
    return h.hexdigest()


def made_of(root):
    """The recompiler that is there, and the sources that are."""
    return "%s %s\n" % (digest(os.path.join(root, "core", "bin", "nds-core")), core_sources(root))


def mark(root=ROOT):
    with open(os.path.join(root, "core", "bin", "sources.sha256"), "w", newline="\n") as f:
        f.write(made_of(root))


def old_core(root=ROOT):
    """Why the checks would try another recompiler than the sources', or None."""
    try:
        with open(os.path.join(root, "core", "bin", "sources.sha256")) as f:
            same = f.read() == made_of(root)
    except OSError:
        return "core/bin/nds-core does not say what it was built from: bash core/build.sh"
    return None if same else "core/bin/nds-core is not the one built from the sources there are now: bash core/build.sh"


def core():
    env = dict(os.environ, RUSTUP_TOOLCHAIN=RUST)
    for cmd in (["g++", "--version"], ["cmake", "--version"], ["ninja", "--version"], [sys.executable, "--version"], ["cargo", "--version"], ["rustc", "--version"]):
        print(subprocess.run(cmd, env=env, check=True, capture_output=True, text=True).stdout.split("\n")[0], flush=True)
    target = os.environ.get("CARGO_TARGET_DIR") or os.path.expanduser("~/.cache/nds-nx/ws-test")
    subprocess.run(["cargo", "build", "--release", "--locked", "-p", "nds-core", "--target-dir", target], cwd=ROOT, env=env, check=True)
    os.makedirs(os.path.join(ROOT, "core", "bin"), exist_ok=True)
    shutil.copy2(os.path.join(target, "release", "nds-core"), os.path.join(ROOT, "core", "bin"))
    mark()


def summary(path):
    if not os.path.exists(path):                        # (the step that stopped it says why; this one adds no fault of its own)
        print("no check has run: the run stopped before them")
        return
    with open(path, encoding="utf-8") as f:
        rows = json.load(f)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    out = ["Commit %s" % commit, "", "| Check | State | Cases | Failed | Incomplete | Skipped | Seconds | Again |", "|---|---|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        n = r["cases"] or {}
        out.append("| %s | %s | %s | %s | %s | %s | %.0f | `python tests/check.py --only %s%s` |"
                   % (r["what"], r["state"], n.get("run", "?"), n.get("failed", "?"), n.get("incomplete", "?"), n.get("skipped", "?"), r["seconds"], r["name"], " --seeds " + r["seeds"] if r["seeds"] else ""))
    text = "\n".join(out) + "\n"
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    print(text)


def speed(code, path):
    """What a measurement says to whoever looks at the run: red where there is none (benchmark.py's 3, a crash, no file),
    a warning to be looked into where the two versions do not do the same (4), a warning where the later is slower."""
    code = int(code)
    if not os.path.exists(path):
        sys.exit("::error title=speed::nothing was measured: exit code %d and no report" % code)
    with open(path, encoding="utf-8") as f:
        programs = json.load(f)["programs"]
    said = [(p["name"], p["comparison"]) for p in programs]
    for name, c in said:
        if c["state"] == "behaviour differs":
            print("::warning title=%s: not the same work::%s. No speed is to be read from it: find out why first" % (name, c["why"]))
        elif c["state"] == "invalid":
            print("::error title=%s: no measurement::%s" % (name, c["why"]))
        elif c["verdict"] == "slower":
            print("::warning title=%s: slower::%+.1f%%, on a machine shared with others" % (name, c["change"]))
    states = {c["state"] for _, c in said}
    want = 3 if "invalid" in states or not said else 4 if "behaviour differs" in states else 0
    if code != want:
        sys.exit("::error title=speed::exit code %d, and the report says %d" % (code, want))
    if want == 3:
        sys.exit("not a measurement")
    print("%d programs measured" % len(said) if not want else "measured, and not the same work: see the warnings")


def version(root=ROOT):
    found = {}
    for path, what in (("crates/nds-nx/Cargo.toml", r'^version = "([^"]+)"'), ("crates/nds-build/Cargo.toml", r'^version = "([^"]+)"'),
                       ("tools/build.py", r'^VERSION = "([^"]+)"'), ("Cargo.lock", r'name = "nds-nx"\nversion = "([^"]+)"'),
                       ("CHANGELOG.md", r"^## \[?v?(\d+\.\d+\.\d+)")):
        with open(os.path.join(root, path), encoding="utf-8") as f:
            m = re.search(what, f.read(), re.M)
        found[path] = m[1] if m else None
    if len(set(found.values())) != 1 or None in found.values():
        sys.exit("not one version: %s" % ", ".join("%s %s" % x for x in found.items()))
    print(next(iter(found.values())))
    return next(iter(found.values()))


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def inno(d):
    os.makedirs(d, exist_ok=True)
    setup = os.path.join(d, "innosetup.exe")
    urllib.request.urlretrieve(INNO[0], setup)
    if digest(setup) != INNO[1]:
        sys.exit("%s: its SHA-256 is %s, not %s" % (INNO[0], digest(setup), INNO[1]))
    subprocess.run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/CURRENTUSER", "/PORTABLE=1", "/DIR=" + os.path.abspath(os.path.join(d, "inno"))], check=True)
    if not os.path.exists(os.path.join(d, "inno", "ISCC.exe")):
        sys.exit("Inno Setup did not install")


def wrong(path):
    """Why a file must not be uploaded, or None."""
    with open(path, "rb") as f:
        data = f.read()
    name = os.path.basename(path)
    program = data[:2] == b"MZ" and name.endswith(".exe")
    if name.lower().endswith(GAME) or data[0x10:0x14] == b"NRO0" or data[:4] == b"\x7fELF" or data[0x15C:0x15E] == b"\x56\xCF":
        return "it is a game, a save or a program made of one"
    if data.startswith(ARCHIVE) or data[257:262] == b"ustar":
        return "it is an archive: what is in it is not looked at"
    said = None if program else SOMEONE.search(data)    # (a program of ours keeps the paths it was compiled at)
    return "it names a path of someone's computer" if said else None


def artifact(kind, d, base=ROOT):
    if os.path.exists(d) and os.listdir(d):
        sys.exit("%s is not empty" % d)
    os.makedirs(d, exist_ok=True)
    found = [p for x in KINDS[kind] for p in sorted(glob.glob(os.path.join(base, x)))]
    bad = ["%s: %s" % (os.path.relpath(p, base), w) for p in found for w in [wrong(p)] if w]
    if bad or not found:
        sys.exit("no artifact: " + ("; ".join(bad) or "none of its files is there"))
    for p in found:
        folder = os.path.basename(os.path.dirname(p))
        name = os.path.basename(p) if kind != "checks" or folder == os.path.basename(os.path.abspath(base)) else "%s-%s" % (folder, os.path.basename(p))
        shutil.copyfile(p, os.path.join(d, name))
    names = sorted(os.listdir(d))
    with open(os.path.join(d, "SHA256SUMS"), "w", newline="\n") as f:
        f.writelines("%s  %s\n" % (digest(os.path.join(d, n)), n) for n in names)
    for n in names:
        print("%10d  %s" % (os.path.getsize(os.path.join(d, n)), n))


def sums(d):
    with open(os.path.join(d, "SHA256SUMS")) as f:
        listed = dict(reversed(x.split()) for x in f if x.strip())
    there = set(os.listdir(d)) - {"SHA256SUMS"}
    bad = [n for n in sorted(there | set(listed)) if n not in there or n not in listed or digest(os.path.join(d, n)) != listed[n]]
    if bad or not listed:
        sys.exit("not as SHA256SUMS has them: " + (", ".join(bad) or "nothing listed"))
    print("%d files as SHA256SUMS has them" % len(listed))


def main(args):
    todo = {"core": (core, 0), "mark": (mark, 0), "summary": (summary, 1), "version": (version, 0), "speed": (speed, 2), "inno": (inno, 1), "artifact": (artifact, 2), "sums": (sums, 1)}
    if not args or args[0] not in todo or len(args) - 1 not in (todo[args[0]][1], todo[args[0]][1] + (args[0] == "artifact")):
        sys.exit(__doc__)
    todo[args[0]][0](*args[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
