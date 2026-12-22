"""The Switch's compiler and libraries, without an administrator and without installing anything else:

    python tools/get_toolchain.py [DIR] [--only gcc|libs] [--wait-on-error]

Linux:    devkitPro's tools out of devkitPro's own container image (devkitpro/devkita64 on Docker Hub),
          into ~/.nds-nx/devkitpro. About 370 MB to download, 1.1 GB on the disk.
Windows:  the same version of GCC from Arm (developer.arm.com), and out of that image only devkitPro's
          headers and libraries (libnx, deko3d, newlib, libstdc++), which are the same on every system;
          into %LOCALAPPDATA%/nds-nx/toolchain. About 530 MB to download, 600 MB on the disk.
          --only gcc or --only libs: one of the two (the installer's components).
--wait-on-error: a failure waits for Enter (the installer runs this in a window of its own).
"""
import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

REPO = "devkitpro/devkita64"
TYPES = ("application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, "
         "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json")
PREFIX = "opt/devkitpro/"
GCC = "15.2.0"                                       # the two must be of one version: it is checked
ARM = ("https://developer.arm.com/-/media/Files/downloads/gnu/15.2.rel1/binrel/"
       "arm-gnu-toolchain-15.2.rel1-mingw-w64-x86_64-aarch64-none-elf.zip",
       "6f6cfd8732d7f5b5ef62ad0663bfe0ad5b89ee3a123ff3f6feda7d8018dd48c1", 168321100)
# of the image, for Windows: its folder → ours. The last two of a compiler: the libraries for -fPIC code
A64 = PREFIX + "devkitA64/"
WANTED = [(A64 + "aarch64-none-elf/include/", "include/"), (A64 + "aarch64-none-elf/lib/pic/", "lib/"),
          (A64 + "lib/gcc/aarch64-none-elf/%s/pic/" % GCC, "gcc/"), (PREFIX + "libnx/", "libnx/"),
          (PREFIX + "licenses/", "licenses/")]


class Progress:
    def __init__(self, total):
        self.total, self.done, self.said = total, 0, -1

    def add(self, n):
        self.done += n
        p = min(100, self.done * 100 // self.total)
        if p != self.said:
            self.said = p
            print("[%d/100] downloading: %d of %d MB" % (p, self.done >> 20, self.total >> 20), flush=True)


def fetch(response, path, digest, progress):
    h = hashlib.sha256()
    with response as r, open(path, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
            h.update(chunk)
            progress.add(len(chunk))
    if h.hexdigest() != digest:
        sys.exit("the download came damaged: try again")


class Image:
    def __init__(self, arch):
        url = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:%s:pull" % REPO
        with urllib.request.urlopen(url) as r:
            self.token = json.load(r)["token"]
        with self.get("manifests", "latest") as r:
            m = json.load(r)
        if "manifests" in m:
            ref = [x["digest"] for x in m["manifests"] if x.get("platform", {}).get("architecture") == arch]
            if not ref:
                sys.exit("no tools for this machine (%s)" % arch)
            with self.get("manifests", ref[0]) as r:
                m = json.load(r)
        self.layers = m["layers"]                    # devkitPro's packages are the last one

    def get(self, kind, ref):
        q = urllib.request.Request("https://registry-1.docker.io/v2/%s/%s/%s" % (REPO, kind, ref),
                                   headers={"Authorization": "Bearer " + self.token, "Accept": TYPES})
        return urllib.request.urlopen(q)

    def layer(self, path, progress):
        x = self.layers[-1]
        fetch(self.get("blobs", x["digest"]), path, x["digest"].removeprefix("sha256:"), progress)


def linux(dest):
    if os.path.exists(os.path.join(dest, "libnx", "switch.specs")):
        print("already there: %s" % dest)
        return
    if os.path.exists(dest):
        sys.exit("%s exists and is not devkitPro: move it away first" % dest)
    image = Image({"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine()))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="devkitpro-", dir=os.path.dirname(dest))
    try:
        part = os.path.join(tmp, "layer")
        image.layer(part, Progress(image.layers[-1]["size"]))
        print("unpacking", flush=True)
        with tarfile.open(part) as t:
            t.extractall(os.path.join(tmp, "root"), filter="tar",
                         members=(x for x in t if x.name.lstrip("./").startswith(PREFIX)))
        os.rename(os.path.join(tmp, "root", PREFIX.rstrip("/")), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def windows(dest, only=None):
    gcc, libs = os.path.join(dest, "gcc"), os.path.join(dest, "libs")
    need_gcc = only in (None, "gcc") and not os.path.exists(os.path.join(gcc, "bin", "aarch64-none-elf-g++.exe"))
    need_libs = only in (None, "libs") and not os.path.exists(os.path.join(libs, "libnx", "switch.ld"))
    if not (need_gcc or need_libs):
        print("already there: %s" % dest)
        return
    os.makedirs(dest, exist_ok=True)
    image = Image("amd64") if need_libs else None
    progress = Progress((ARM[2] if need_gcc else 0) + (image.layers[-1]["size"] if image else 0))
    tmp = tempfile.mkdtemp(prefix="part-", dir=dest)
    try:
        if need_gcc:
            part = os.path.join(tmp, "gcc.zip")
            fetch(urllib.request.urlopen(ARM[0]), part, ARM[1], progress)
            print("unpacking the compiler", flush=True)
            with zipfile.ZipFile(part) as z:
                z.extractall(os.path.join(tmp, "gcc"),
                             [n for n in z.namelist() if not n.startswith(("share/", "aarch64-none-elf/lib/", "aarch64-none-elf/include/"))])
            os.remove(part)
            shutil.rmtree(gcc, ignore_errors=True)
            os.rename(os.path.join(tmp, "gcc"), gcc)
        if need_libs:
            part, new = os.path.join(tmp, "layer"), os.path.join(tmp, "libs")
            image.layer(part, progress)
            print("unpacking the libraries", flush=True)
            with tarfile.open(part) as t:
                for x in t:
                    name = x.name.lstrip("./")
                    for a, b in WANTED:
                        if name.startswith(a) and (x.isfile() or x.issym() or x.islnk()):
                            path = os.path.normpath(os.path.join(new, b, name[len(a):]))
                            if not path.startswith(new + os.sep):
                                sys.exit("a strange name in the image: %s" % x.name)
                            os.makedirs(os.path.dirname(path), exist_ok=True)
                            with t.extractfile(x) as f, open(path, "wb") as g:
                                shutil.copyfileobj(f, g)
            if not os.path.exists(os.path.join(new, "gcc", "libgcc.a")) or not os.path.exists(os.path.join(new, "libnx", "switch.ld")):
                sys.exit("devkitPro has moved on from GCC %s: this version of nds-nx needs an update" % GCC)
            shutil.rmtree(libs, ignore_errors=True)
            os.rename(new, libs)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    args, only, wait = sys.argv[1:], None, False
    if "--wait-on-error" in args:
        args.remove("--wait-on-error")
        wait = True
    if "--only" in args:
        k = args.index("--only")
        only = args[k + 1] if k + 1 < len(args) else ""
        del args[k:k + 2]
        if only not in ("gcc", "libs"):
            sys.exit("--only gcc or --only libs")
    if os.name == "nt":
        dest = os.path.join(os.environ["LOCALAPPDATA"], "nds-nx", "toolchain")
        go = lambda d: windows(d, only)
    else:
        dest, go = "~/.nds-nx/devkitpro", linux
    dest = os.path.abspath(os.path.expanduser(args[0] if args else dest))
    try:
        go(dest)
    except (OSError, SystemExit) as e:
        print("the download failed: %s" % (e if isinstance(e, OSError) else e.code), flush=True)
        if wait:
            print("nds-nx can get it later: its Setup page has a button for it. Press Enter.", flush=True)
            try:
                input()
            except EOFError:
                pass
        sys.exit(1)
    print("ready: %s" % dest)


if __name__ == "__main__":
    main()
