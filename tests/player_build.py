"""A player's build, whole: an installed nds-nx makes a real .nro of a cartridge written here, and the .nro holds what it should.

    python tests/player_build.py --app DIR       the folder nds-nx is installed in (its nds-nx.exe is run, nothing else of it)
    python tests/player_build.py --setup SETUP   installs it first, in a folder of this test's, and removes it: only on
                                                 GitHub's own machines or with --disposable, as tests/installer.py
      --tools DIR    the compiler it fetched (default: %LOCALAPPDATA%\\nds-nx\\toolchain): it is copied, not touched
    python tests/player_build.py --self          the reader of .nro files alone, on right and wrong ones: needs no Windows

Twice, side by side: with plain folders, then with the program, the user's own folder (so the compiler too), the cartridge
and the result all under names with Cyrillic letters and spaces. The program finds no Python, compiler or make of this
machine: its PATH is Windows' own. All is in a temporary folder, the user's folder too. Exit code: 0 all as it should be,
1 something is not."""
import argparse
import concurrent.futures
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "tests")]
# (the last two: the cartridge's file, and what the .nro is named: with no Latin letter in it, after the cartridge's title)
WAYS = (("plain", "program", "user", "games", "my game", "my_game"), ("Cyrillic and spaces", "Мої програми", "Користувач Ї", "Мої ігри", "проба гри", "Synthetic"))
TITLE = "Проба Test"


def files_of(image):
    """{path: bytes} of a romfs, read by its own tables."""
    size, _, _, dirs, dirs_n, _, _, at, n, data = struct.unpack_from("<10Q", image)
    if size != 0x50 or dirs + dirs_n > len(image) or at + n > len(image):
        raise ValueError("the romfs's header is not one")
    out = {}

    def walk(d, path, depth):
        _, sibling, sub, f, _, k = struct.unpack_from("<6I", image, dirs + d)
        here = path + image[dirs + d + 24:dirs + d + 24 + k].decode() + ("/" if k or not path else "")
        while f != 0xFFFFFFFF:
            _, after, off, m, _, k = struct.unpack_from("<IIQQII", image, at + f)
            name = image[at + f + 32:at + f + 32 + k].decode()
            if here + name in out or data + off + m > len(image):
                raise ValueError("the romfs's %s is not whole" % (here + name))
            out[here + name] = image[data + off:data + off + m]
            f = after
        for to, p in ((sub, here), (sibling, path)):
            if to != 0xFFFFFFFF:
                if depth > 50:
                    raise ValueError("the romfs's folders do not end")
                walk(to, p, depth + 1)
    walk(0, "", 0)
    return out


def wrong(nro, rom, title):
    """What is not as it should be with a .nro built of that cartridge: a list."""
    bad = []
    if nro[0x10:0x14] != b"NRO0" or len(nro) < 0x80:
        return ["it is no NRO"]
    size, = struct.unpack_from("<I", nro, 0x18)
    parts = [struct.unpack_from("<2I", nro, 0x20 + 8 * k) for k in range(3)]
    end = 0
    for what, (at, n) in zip(("code", "constants", "data"), parts):
        if at != end or not n or at & 0xFFF or n & 0xFFF:
            bad.append("its %s is at %X, %X long" % (what, at, n))
        end = at + n
    if end != size or size > len(nro):
        return bad + ["it says it has %X bytes, its parts %X, the file %X" % (size, end, len(nro))]
    mod, = struct.unpack_from("<I", nro, 4)
    if nro[mod:mod + 4] != b"MOD0":
        bad.append("its code has no MOD0")
    if not any(nro[0x40:0x60]):
        bad.append("it has no build ID")
    words = ("cartridge %s rev %d, sha256 %s" % (rom[12:16].decode(), rom[0x1E], hashlib.sha256(rom).hexdigest()[:16])).encode()
    if words not in nro[:size]:
        bad.append("its code does not name this cartridge (%s)" % words.decode())
    if nro[size:size + 4] != b"ASET":
        return bad + ["it has no icon, title and files"]
    _, icon, icon_n, nacp, nacp_n, romfs, romfs_n = struct.unpack_from("<I6Q", nro, size + 4)
    if size + romfs + romfs_n != len(nro):
        bad.append("its files end at %X, the file at %X" % (size + romfs + romfs_n, len(nro)))
    if nro[size + icon:size + icon + 3] != b"\xFF\xD8\xFF" or nro[size + icon + icon_n - 2:size + icon + icon_n] != b"\xFF\xD9":
        bad.append("its icon is no JPEG")
    named = nro[size + nacp:size + nacp + 0x200].split(b"\0")[0].decode(errors="replace")
    if nacp_n != 0x4000 or named != title:
        bad.append("its title is %r" % named)
    try:
        have = files_of(nro[size + romfs:size + romfs + romfs_n])
    except (ValueError, struct.error, RecursionError) as x:
        return bad + [str(x)]
    if have.get("/game.nds") != rom:
        bad.append("the cartridge in it is not the one given (%s)" % ", ".join(sorted(have)))
    bad += ["its %s is empty" % n for n in sorted(have) if not have[n]]
    if not any(n.endswith(".dksh") for n in have):
        bad.append("it has no shaders")
    return bad


def one(way, app, tools, top, rom):
    """One build by a copy of the installed program: what is wrong."""
    what, program, user, games, name, called = way
    top = os.path.join(top, games)
    there, home, src, out = (os.path.join(top, x) for x in (program, user, name + ".nds", "out " + games))
    if os.path.abspath(app) != there:                   # (not where it was installed: a copy)
        shutil.copytree(app, there)
    shutil.copytree(tools, os.path.join(home, "nds-nx", "toolchain"))
    with open(src, "wb") as f:
        f.write(rom)
    windows = os.environ["SystemRoot"]
    env = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "ComSpec", "TEMP", "TMP", "NUMBER_OF_PROCESSORS") if k in os.environ}
    env.update(LOCALAPPDATA=home, USERPROFILE=home, PATH=os.path.join(windows, "System32") + os.pathsep + windows)
    with open(os.path.join(top, "said.txt"), "w+b") as said:    # (a file: a program it leaves behind would keep a pipe open)
        r = subprocess.run([os.path.join(there, "nds-nx.exe"), "build", src, "--title", TITLE, "--out", out, "--jobs", str(max(1, (os.cpu_count() or 2) // 2))],
                           cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT, timeout=900)
        said.seek(0)
        text = said.read().decode("utf-8", "replace")
    if r.returncode:
        return ["nds-nx build: exit code %d\n%s" % (r.returncode, text[-3000:])]
    made = [os.path.join(at, f) for at, _, fs in os.walk(out) for f in fs if f.endswith(".nro")]
    if [os.path.basename(p) for p in made] != [called + ".nro"]:
        return ["it made %r\n%s" % (made, text[-3000:])]
    with open(made[0], "rb") as f:
        nro = f.read()
    print("%s: %s, %d bytes" % (what, os.path.basename(made[0]), len(nro)), flush=True)
    return wrong(nro, rom, TITLE)


def cartridge():
    """One of tests/roms.py's, with what a DS cartridge has besides: the checksum of its logo, and a banner (icon and title)."""
    import roms
    rom = bytearray(roms.cartridge("code_copy", *roms.TESTS["code_copy"]()[:2]))
    rom[0x15C:0x15E] = struct.pack("<H", 0xCF56)
    rom[0x68:0x6C] = struct.pack("<I", len(rom))
    banner = bytearray(0xA00)
    banner[0], banner[0x20:0x220], banner[0x222:0x224] = 1, b"\x11" * 0x200, b"\x1F\0"     # (all of its colour 1, red)
    for k in range(6):
        t = "Synthetic\nnobody".encode("utf-16-le")
        banner[0x240 + 0x100 * k:0x240 + 0x100 * k + len(t)] = t
    rom += banner
    return bytes(rom)


def installed(setup, to):
    """This version's own installer, run as tests/installer.py runs it; nothing is fetched."""
    subprocess.run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LANG=en", "/COMPONENTS=app", "/DIR=" + to], check=True, timeout=300)


def builds(a):
    import installer
    if not a.app:
        # (the compiler's folder is there already, fetched before this; anything else of an nds-nx is somebody's)
        found = [x for x in installer.traces() if x != r"%LOCALAPPDATA%\nds-nx"]
        why = installer.refusal(installer.platform.system(), sys.getwindowsversion().build, found,
                                os.environ, a.disposable, "not needed")
        if why:
            sys.exit("BLOCKED: " + why)
    tools = a.tools or os.path.join(os.environ["LOCALAPPDATA"], "nds-nx", "toolchain")
    rom, bad = cartridge(), 0
    with tempfile.TemporaryDirectory(prefix="nds-nx-player-", ignore_cleanup_errors=True) as top:
        app = a.app or os.path.join(top, WAYS[1][3], WAYS[1][1])      # (the second way runs it where it is, the first a copy)
        try:
            if not a.app:
                installed(os.path.abspath(a.setup), app)
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                for way, r in [(w, pool.submit(one, w, app, tools, top, rom)) for w in WAYS]:
                    for x in r.result():
                        bad += 1
                        print("FAILED: %s: %s" % (way[0], x))
        finally:
            if not a.app and os.path.exists(os.path.join(app, "unins000.exe")):
                subprocess.run([os.path.join(app, "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, timeout=300)
                until = time.time() + 60                # (its last part is a program of its own, which ends after)
                while installer.keys() and time.time() < until:
                    time.sleep(0.2)
                if installer.keys():
                    bad += 1
                    print("FAILED: it is still installed: %r" % installer.keys())
    print("cases: %d run, %d failed" % (len(WAYS), bad))
    return bad


def itself():
    """wrong() on a .nro put together by tools/nro.py, then on the same with one thing spoilt."""
    import nro as made
    rom = bytes(12) + b"ABCE" + bytes(0x1F0)
    words = ("cartridge ABCE rev 0, sha256 " + hashlib.sha256(rom).hexdigest()[:16]).encode()
    head = bytearray(0x1000)
    head[4:8], head[8:12], head[0x10:0x14] = struct.pack("<I", 0x100), b"MOD0", b"NRO0"
    head[0x100:0x104], head[0x40:0x44], head[0x200:0x200 + len(words)] = b"MOD0", b"abcd", words
    struct.pack_into("<I", head, 0x18, 0x3000)
    struct.pack_into("<6I", head, 0x20, 0, 0x1000, 0x1000, 0x1000, 0x2000, 0x1000)
    program = bytes(head) + bytes(0x2000)
    icon = b"\xFF\xD8\xFF x \xFF\xD9"

    def whole(files, title=TITLE, icon=icon):
        with tempfile.TemporaryDirectory() as d:
            on_disk = {}
            for k, (n, data) in enumerate(files.items()):
                on_disk[n] = os.path.join(d, str(k))
                with open(on_disk[n], "wb") as f:
                    f.write(data)
            image = bytearray()
            for p in made.romfs(on_disk)[0]:
                if not isinstance(p, bytes):
                    with open(p, "rb") as f:
                        p = f.read()
                image += p
        info = made.nacp(title, "nds-nx", "1")
        at = 0x38 + len(icon)
        return program + b"ASET" + struct.pack("<I6Q", 0, 0x38, len(icon), at, len(info), at + len(info), len(image)) + icon + info + bytes(image)
    good = {"/game.nds": rom, "/shaders/a.dksh": b"x", "/deep/er/b": b"yy"}
    right = whole(good)
    shaders = {k: v for k, v in good.items() if "dksh" not in k}
    cases = [("a whole one", right, []),
             ("not an NRO", b"ELF" + right[3:0x10] + b"NRO1" + right[0x14:], ["it is no NRO"]),
             ("cut short", right[:-5], ["its files end at", "the romfs's header is not one"]),
             ("cut in its code", right[:0x2800], ["it says it has"]),
             ("no files", right[:0x3000], ["it has no icon"]),
             ("another cartridge in it", whole(dict(good, **{"/game.nds": rom[:-1] + b"z"})), ["the cartridge in it"]),
             ("the code of another", right.replace(words, words[:-1] + b"?"), ["its code does not name"]),
             ("no cartridge", whole({k: v for k, v in good.items() if k != "/game.nds"}), ["the cartridge in it"]),
             ("no shaders", whole(shaders), ["it has no shaders"]),
             ("an empty file", whole(dict(good, **{"/deep/er/b": b""})), ["its /deep/er/b is empty"]),
             ("another title", whole(good, "x"), ["its title is"]),
             ("no icon", whole(good, icon=b"no picture"), ["its icon"]),
             ("no build ID", right.replace(b"abcd", bytes(4), 1), ["it has no build ID"])]
    bad = 0
    for what, data, want in cases:
        got = wrong(data, rom, TITLE)
        if [g[:len(w)] for g, w in zip(got, want)] != want or len(got) != len(want):
            bad += 1
            print("FAILED: %s: %r" % (what, got))
    print("cases: %d run, %d failed" % (len(cases), bad))
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    of = ap.add_mutually_exclusive_group(required=True)
    of.add_argument("--app", type=os.path.abspath)
    of.add_argument("--setup")
    of.add_argument("--self", action="store_true")
    ap.add_argument("--tools", type=os.path.abspath)
    ap.add_argument("--disposable", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")
    sys.exit(bool(itself() if a.self else builds(a)))


if __name__ == "__main__":
    main()
