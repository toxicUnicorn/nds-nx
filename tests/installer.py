"""The Windows package and its installer, from the package to its removal, with no clicks:

    python tests/installer.py --iscc ISCC.exe    makes the package and the installer, then the whole cycle
      --packaged     dist/ as tools/package.py left it, not made again
      --disposable   this machine is one to throw away (a virtual machine, Windows Sandbox): not needed on GitHub's
    python tests/installer.py --self             what needs no Windows: what a package may hold, and the refusals

It installs an older version, then this one over it, then removes it; in a folder of its own, then in one whose
name has a space and Cyrillic letters, then in a folder that has somebody's files in it. What must stay as it was:
the tools, the settings and the games of a user, and any file nds-nx did not bring.

NEVER on a machine that is somebody's: the installer's AppId is the real one, so the user's own nds-nx would be
replaced and removed. The script looks for one first and stops if there is any trace of it, whatever is asked, and
else runs only on GitHub's own machines or with --disposable. Nothing is downloaded (/COMPONENTS=app).
Exit code: 0 all as it should be, 1 something is not, 2 BLOCKED: it could not be tried here, which is no pass."""
import argparse
import contextlib
import hashlib
import io
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import package                                          # noqa: E402

APP_ID = "{6E0B7C52-8C1D-4B55-9C0E-3D5B1F6A7E21}_is1"  # (installer/nds-nx.iss, AppId)
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + APP_ID
OLD = "0.0.1"
NEEDED = ("nds-nx.exe", "nds-nx.ico", "NOTICE.txt", "LICENSE", "ndskit/LICENSE", "fonts/PixelifySans-OFL.txt", "fonts/PressStart2P-OFL.txt",
          "ndskit/runtime/arm.h", "ndskit/runtime/core.cpp", "platform/switch/main_switch.cpp", "platform/switch/shaders/dksh/sources.sha256")
FOREIGN = re.compile(r"(^|/)(__pycache__|\.git[^/]*)(/|$)|\.(pyc|nds|sav|nro|elf|srl)$", re.I)
# the folders of an older version that the installer empties (InstallDelete): only its own
EMPTIED = ("ndskit", "core", "client", "tools", "platform", "runtime")
BAD, RAN = [], []


def check(what, got, want):
    RAN.append(what)
    if got != want:
        BAD.append("%s: %r, not %r" % (what, got, want))
        print("  NOT SO: " + BAD[-1][:1500], flush=True)


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def tree(d):
    """{path from d, with "/": its SHA-256}"""
    return {os.path.relpath(os.path.join(at, f), d).replace("\\", "/"): digest(os.path.join(at, f)) for at, _, fs in os.walk(d) for f in fs}


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def cargo_version(root=ROOT):
    with open(os.path.join(root, "crates", "nds-nx", "Cargo.toml"), encoding="utf-8") as f:
        return next(x.split('"')[1] for x in f if x.startswith("version"))


def packaged(dist, v):
    """What is wrong with a package (dist/nds-nx and its installer of the version v): a list."""
    app = os.path.join(dist, "nds-nx")
    have = tree(app)
    bad = ["no " + n for n in NEEDED if n not in have] + ["it holds " + n for n in sorted(have) if FOREIGN.search(n)]
    if not os.path.exists(os.path.join(dist, "nds-nx-%s-setup.exe" % v)):
        bad.append("no installer of the version " + v)
    return bad


# ---- whether it may run here ------------------------------------------------------------------------------------

def folders():
    """The user's own, by the names Windows has for them."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
        return {n: winreg.QueryValueEx(k, n)[0] for n in ("Local AppData", "Programs", "Desktop", "Personal")}


def keys():
    """{where the installer is written down as installed: its version}"""
    import winreg
    out = {}
    for name, hive in (("HKCU", winreg.HKEY_CURRENT_USER), ("HKLM", winreg.HKEY_LOCAL_MACHINE)):
        for bits, view in (("64", winreg.KEY_WOW64_64KEY), ("32", winreg.KEY_WOW64_32KEY)):
            with contextlib.suppress(OSError), winreg.OpenKey(hive, UNINSTALL, 0, winreg.KEY_READ | view) as k:
                out[name if name == "HKCU" else name + bits] = winreg.QueryValueEx(k, "DisplayVersion")[0]
    return out


def traces():
    """What there is of an nds-nx on this Windows, none of it opened: names without the user's own paths."""
    f = folders()
    places = {r"%LOCALAPPDATA%\Programs\nds-nx": (f["Local AppData"], "Programs", "nds-nx"), r"%LOCALAPPDATA%\nds-nx": (f["Local AppData"], "nds-nx"),
              r"Documents\nds-nx": (f["Personal"], "nds-nx"), "its shortcut in the Start menu": (f["Programs"], "nds-nx.lnk"),
              "its shortcut on the desktop": (f["Desktop"], "nds-nx.lnk")}
    return ["installed (%s)" % k for k in keys()] + [n for n, p in places.items() if os.path.lexists(os.path.join(*p))]


def refusal(system, build, found, env, disposable, iscc):
    """Why it must not run here, or None. What was found of an nds-nx is never overruled."""
    if system != "Windows":
        return "it needs Windows"
    if build < 17763:
        return "it needs Windows 10 1809 or later"
    if found:
        return "nds-nx is on this machine, and would be replaced and removed: " + ", ".join(found)
    if not disposable and (env.get("GITHUB_ACTIONS"), env.get("RUNNER_ENVIRONMENT")) != ("true", "github-hosted"):
        return "this is not a machine of GitHub's; one that is to be thrown away says so with --disposable"
    if not iscc:
        return "Inno Setup is not here: --iscc"
    return None


# ---- the cycle ----------------------------------------------------------------------------------------------------

def run(cmd, limit=300):
    """Its exit code, or "stopped" when it did not end (a message box nobody closes): stopped with all it started."""
    p = subprocess.Popen(cmd)
    try:
        return p.wait(limit)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        p.wait()
        return "stopped"


def cartridge():
    """The header of a cartridge of our own: its title, its code, and the checksum every logo has."""
    rom = bytearray(0x4000)
    rom[:5], rom[0xC:0x10], rom[0x15C:0x15E] = b"SYNTH", b"ABCE", struct.pack("<H", 0xCF56)
    return bytes(rom)


class Cycle:
    def __init__(self, tmp, iscc, dist, v):
        self.tmp, self.iscc, self.app, self.v = tmp, iscc, os.path.join(dist, "nds-nx"), v
        self.new = os.path.join(dist, "nds-nx-%s-setup.exe" % v)
        f = folders()
        self.links = [os.path.join(f["Programs"], "nds-nx.lnk"), os.path.join(f["Desktop"], "nds-nx.lnk")]
        self.own = [os.path.join(f["Local AppData"], "nds-nx"), os.path.join(f["Personal"], "nds-nx")]
        self.logs, self.made = 0, []

    def compile(self, name, script=None, app=None, v=OLD):
        """An installer of its own (another version, folder or script), in a temporary folder."""
        out = os.path.join(self.tmp, name)
        subprocess.run([self.iscc, "/Q", "/DVersion=" + v, "/DApp=" + (app or self.app), "/DOut=" + out,
                        script or os.path.join(ROOT, "installer", "nds-nx.iss")], check=True)
        return os.path.join(out, "nds-nx-%s-setup.exe" % v)

    def user(self):
        """What a user has beside the program, made here: tools fetched, settings, a game."""
        found = traces()                                # (looked at again: the package and an installer took minutes)
        if found:
            sys.exit("nds-nx has come to this machine since the test began: " + ", ".join(found))
        for d in self.own:
            os.makedirs(d)                              # (an error if it is there: only what is made here is removed)
            self.made.append(d)
        put(os.path.join(self.own[0], "settings.json"), '{"made by": "tests/installer.py"}\n')
        put(os.path.join(self.own[0], "toolchain", "gcc", "a tool.txt"), "a tool\n")
        put(os.path.join(self.own[1], "game", "game.nro"), "a game\n")
        self.kept = [tree(d) for d in self.own]

    def untouched(self, when):
        check(when + ": the user's tools, settings and game are as they were, and nothing was fetched",
              [tree(d) if os.path.isdir(d) else {} for d in self.own], self.kept)

    def install(self, setup, to, limit=300):
        self.logs += 1
        self.log = os.path.join(self.tmp, "install-%d.log" % self.logs)
        return run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LANG=en", "/COMPONENTS=app", "/DIR=" + to, "/LOG=" + self.log], limit)

    def installed(self, what, setup, to, v, app, more):
        """Installed there, for this user alone: the files of `app` as they are, `more` beside them, and the shortcuts."""
        code = self.install(setup, to)
        check(what + ": exit code", code, 0)
        if code != 0 and os.path.exists(self.log):
            with open(self.log, encoding="utf-8", errors="replace") as f:
                print("\n".join("  | " + re.sub(r"(?i)[a-z]:\\Users\\[^\\]+", "~", x.rstrip()) for x in f.readlines()[-30:]))
        have = {k: x for k, x in tree(to).items() if not k.startswith("unins000.")}
        check(what + ": its files are the package's", {k: x for k, x in have.items() if k not in more}, tree(app))
        check(what + ": what else is there", sorted(k for k in have if k in more), sorted(more))
        check(what + ": for this user alone, with no administrator", keys(), {"HKCU": v})
        check(what + ": its shortcuts", [os.path.exists(x) for x in self.links], [True, True])
        self.untouched(what)

    def answers(self, what, to):
        """The installed program run from a folder that is not the repository, on a cartridge made here."""
        d = os.path.join(self.tmp, "elsewhere")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "game.nds"), "wb") as f:
            f.write(cartridge())
        r = subprocess.run([os.path.join(to, "nds-nx.exe"), "rominfo", "game.nds"], cwd=d, capture_output=True, text=True, timeout=60)
        check(what + ": nds-nx.exe rominfo", (r.returncode, r.stdout.split()), (0, ["ABCE", "SYNTH"]))

    def removed(self, what, to, more):
        check(what + ": exit code", run([os.path.join(to, "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]), 0)
        until = time.time() + 60                        # (its last part is a program of its own, which ends after)
        while time.time() < until and (keys() or os.path.exists(os.path.join(to, "unins000.exe")) or os.path.isdir(to) and not more):
            time.sleep(0.2)
        check(what + ": what is left there", sorted(tree(to)) if os.path.isdir(to) else None, sorted(more) if more else None)
        check(what + ": no longer installed", (keys(), [os.path.exists(x) for x in self.links]), ({}, [False, False]))
        self.untouched(what)

    def somebody(self, name):
        """A folder with a file of somebody's own in each folder that the installer empties in one of its own."""
        to = os.path.join(self.tmp, name)
        mine = [d + "/mine.txt" for d in EMPTIED] + ["nds-nx.bat"]
        for m in mine:
            put(os.path.join(to, m), "mine\n")
        return to, mine

    def whole(self):
        old_app = os.path.join(self.tmp, "old-app")     # an older version: a file it alone has, and one that changed since
        shutil.copytree(self.app, old_app)
        put(os.path.join(old_app, "tools", "gone.txt"), "a file of the older version\n")
        put(os.path.join(old_app, "README.md"), "an older one\n")
        old = self.compile("old", app=old_app)
        print("installers: %s %s, %s %s" % (OLD, digest(old), self.v, digest(self.new)), flush=True)
        self.user()

        to = os.path.join(self.tmp, "programs", "nds-nx")
        self.installed("the older version", old, to, OLD, old_app, [])
        self.answers("the older version", to)
        put(os.path.join(to, "tools", "stray.txt"), "left by a version before\n")
        put(os.path.join(to, "mine.txt"), "the user's own\n")
        self.installed("this version over it", self.new, to, self.v, self.app, ["mine.txt"])     # (tools/ went: stray.txt, gone.txt)
        self.answers("this version over it", to)

        with open(self.new, "rb") as f:
            data = f.read()
        cut = os.path.join(self.tmp, "cut-setup.exe")
        for n in (len(data) // 2, len(data) - 1000):
            with open(cut, "wb") as f:
                f.write(data[:n])
            before = tree(to), keys()
            check("an installer cut short: it does not succeed", self.install(cut, to, 45) == 0, False)
            check("an installer cut short: the version there is as it was", (tree(to), keys()), before)
        self.answers("after an installer cut short", to)
        self.removed("removed", to, ["mine.txt"])

        to = os.path.join(self.tmp, "Мої програми", "nds nx")
        self.installed("a space and Cyrillic", self.new, to, self.v, self.app, [])
        self.answers("a space and Cyrillic", to)
        self.removed("a space and Cyrillic, removed", to, [])

        to, mine = self.somebody("somebody")
        self.installed("into somebody's folder", self.new, to, self.v, self.app, mine)
        self.removed("into somebody's folder, removed", to, mine)

        # the test's own control: without the installer's `Check: Ours` on tools\, somebody's file there goes, and it shows
        with open(os.path.join(ROOT, "installer", "nds-nx.iss"), encoding="utf-8-sig") as f:
            text = f.read()
        line = 'Name: "{app}\\tools"; Check: Ours'
        check("the control: the line it spoils is there", text.count(line), 1)
        spoilt = os.path.join(self.tmp, "spoilt.iss")
        with open(spoilt, "w", encoding="utf-8-sig") as f:
            f.write(text.replace(line, 'Name: "{app}\\tools"'))
        to, mine = self.somebody("somebody2")
        check("the control: exit code", self.install(self.compile("spoilt", script=spoilt), to), 0)
        check("the control: what went", [m for m in mine if not os.path.exists(os.path.join(to, m))], ["tools/mine.txt"])
        self.removed("the control, removed", to, [m for m in mine if m != "tools/mine.txt"])

    def clean(self):
        """What user() made, after a failure too, and nothing else."""
        for d in self.made:
            shutil.rmtree(d, ignore_errors=True)


# ---- what needs no Windows ----------------------------------------------------------------------------------------

def itself():
    git = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
    good = ("Windows", 20348, [], git, False, "ISCC.exe")

    def why(**x):
        names = ("system", "build", "found", "env", "disposable", "iscc")
        return (refusal(*[x.get(n, v) for n, v in zip(names, good)]) or "it runs")[:24]
    check("GitHub's own machine", why(), "it runs")
    check("a machine to throw away", why(env={}, disposable=True), "it runs")
    check("anyone's machine", why(env={}), "this is not a machine of")
    check("a runner of one's own", why(env=dict(git, RUNNER_ENVIRONMENT="self-hosted")), "this is not a machine of")
    for what in ("installed (HKCU)", r"%LOCALAPPDATA%\nds-nx"):
        check("nds-nx is there: " + what, (why(found=[what]), why(found=[what], disposable=True)), ("nds-nx is on this machin",) * 2)
    check("Linux", why(system="Linux", disposable=True), "it needs Windows")
    check("an old Windows", why(build=17134), "it needs Windows 10 1809")
    check("no Inno Setup", why(iscc=None), "Inno Setup is not here: ")
    with open(os.path.join(ROOT, "installer", "nds-nx.iss"), encoding="utf-8-sig") as f:
        iss = f.read()
    check("the AppId looked for is the installer's", "AppId={" + APP_ID.replace("_is1", "") in iss, True)
    check("the folders it empties", re.findall(r'^Type: filesandordirs; Name: "\{app\}\\(\w+)"; Check: Ours$', iss, re.M), list(EMPTIED))
    check("... and nds-nx.bat, and no others", len(re.findall(r"^Type: ", iss.split("[InstallDelete]")[1].split("[Files]")[0], re.M)), len(EMPTIED) + 1)

    # tools/package.py itself, on a copy of what it takes, with a program and an Inno Setup that are not real ones
    with tempfile.TemporaryDirectory(prefix="nds-nx-package-") as top:
        for x in package.OURS + ["client/fonts", "installer", "crates/nds-nx/Cargo.toml"]:
            src, to = os.path.join(ROOT, x), os.path.join(top, x)
            if os.path.isdir(src):
                shutil.copytree(src, to, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                os.makedirs(os.path.dirname(to), exist_ok=True)
                shutil.copy2(src, to)
        put(os.path.join(top, "core", "bin", "nds-nx.exe"), "MZ")
        put(os.path.join(top, "ndskit", "runtime", "__pycache__", "x.pyc"), "")
        fake = os.path.join(top, "iscc.py")
        put(fake, "import sys\na = dict(x[2:].split('=', 1) for x in sys.argv[1:] if x.startswith('/D'))\n"
                  "open(a['Out'] + '/nds-nx-%s-setup.exe' % a['Version'], 'w').write('setup')\n")
        v, dist, real = cargo_version(top), os.path.join(top, "dist"), (package.ROOT, sys.argv, subprocess.run)
        try:
            package.ROOT, sys.argv = top, ["package.py", "--iscc", fake]
            subprocess.run = lambda cmd, **k: real[2]([sys.executable, *cmd], **k)
            with contextlib.redirect_stdout(io.StringIO()):
                package.main()
        finally:
            package.ROOT, sys.argv, subprocess.run = real
        check("the package", packaged(dist, v), [])
        check("another version's installer is not this one's", packaged(dist, "9.9.9"), ["no installer of the version 9.9.9"])
        for n in ("__pycache__/x.pyc", "ndskit/runtime/game.sav", "platform/switch/GAME.NDS", "game.nro"):
            p = os.path.join(dist, "nds-nx", n)
            put(p, "")
            check("a package with " + n, packaged(dist, v), ["it holds " + n])
            os.remove(p)
        os.remove(os.path.join(dist, "nds-nx", "NOTICE.txt"))
        check("a package without its notice", packaged(dist, v), ["no NOTICE.txt"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self", action="store_true")
    ap.add_argument("--iscc", default=shutil.which("ISCC"))
    ap.add_argument("--packaged", action="store_true")
    ap.add_argument("--disposable", action="store_true")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if a.self:
        itself()
    else:
        windows = platform.system() == "Windows"
        iscc = os.path.abspath(a.iscc) if a.iscc and os.path.exists(a.iscc) else None
        why = refusal(platform.system(), sys.getwindowsversion().build if windows else 0, traces() if windows else [], os.environ, a.disposable, iscc)
        if why:
            print("BLOCKED: %s\ncases: 0 run, 0 failed, 1 incomplete" % why)
            return 2
        if not a.packaged and os.path.lexists(os.path.join(ROOT, "dist", "nds-nx")):
            print("BLOCKED: dist/nds-nx is there, and packaging would replace it: remove it, or test it with --packaged\ncases: 0 run, 0 failed, 1 incomplete")
            return 2
        if not a.packaged:
            subprocess.run([sys.executable, os.path.join(ROOT, "tools", "package.py"), "--iscc", iscc], check=True)
        dist, v = os.path.join(ROOT, "dist"), cargo_version()
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        print("commit %s, Windows %s, Inno Setup's compiler %s" % (commit, platform.version(), digest(iscc)), flush=True)
        check("the package", packaged(dist, v), [])
        if not BAD:
            tmp = tempfile.mkdtemp(prefix="nds-nx-installer-")
            c = Cycle(tmp, iscc, dist, v)
            try:
                c.whole()
            finally:
                c.clean()
                shutil.rmtree(tmp, ignore_errors=True)
    print("cases: %d run, %d failed" % (len(RAN), len(BAD)))
    print("\n".join(BAD) if BAD else "the installer%s: as it should be" % ("'s check itself" if a.self else ""))
    return int(bool(BAD))


if __name__ == "__main__":
    sys.exit(main())
