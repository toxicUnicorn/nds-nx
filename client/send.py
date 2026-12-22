"""A .nro to the console: over USB (MTP), to the SD card in the PC, or over FTP.

What goes wrong is raised as SendError(key, ...): a text of lang.py."""
import ftplib
import os
import shutil
import struct
import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FOLDER = ("switch",)                           # on the SD card: where the Homebrew Menu and sphaira look
HERE = os.path.dirname(os.path.abspath(__file__))
# what this PC has sent over USB, console by console (send_mtp.ps1 reads and adds to it): there the file on the
# console cannot be read, and switch/ holds other homebrew too, so only a file on this list is replaced
SENT = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.nds-nx"), "nds-nx", "sent.txt")


def ours(read):
    """Whether a .nro is one of ours (its NACP's author is nds-nx). read(offset, n) gives its bytes there."""
    try:
        h = read(0x10, 0x10)
        if h[:4] != b"NRO0":
            return False
        size = struct.unpack_from("<I", h, 8)[0]
        a = read(size, 0x38)
        if a[:4] != b"ASET":
            return False
        nacp = struct.unpack_from("<Q", a, 0x18)[0]
        return read(size + nacp + 0x200, 0x100).split(b"\0")[0] == b"nds-nx"
    except struct.error:                           # too short to be a .nro: not ours. A read that fails is raised
        return False




class SendError(Exception):
    pass


class Cancelled(Exception):
    pass


class Job:
    """What a sending tells and is told: progress(done, all) and say(key) are the caller's."""
    def __init__(self, progress=lambda done, size: None, say=lambda key: None):
        self.progress, self.say, self.cancelled, self.process = progress, say, False, None

    def cancel(self):
        self.cancelled = True
        if self.process:
            self.process.kill()

    def step(self, done, size):
        if self.cancelled:
            raise Cancelled
        self.progress(done, size)


def usb(path, job, check=False):
    """Through Windows's own view of the console (DBI's or haze's MTP responder)."""
    args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(HERE, "send_mtp.ps1")]
    args += ["-Check"] if check else ["-File", os.path.abspath(path)]
    if not check:
        args += ["-List", SENT]
    p = job.process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    word = ""
    for line in p.stdout:
        word = line.decode("utf-8", "replace").strip() or word
        if word in ("replacing", "copying"):
            job.say("usb_replace" if word == "replacing" else "usb_wait")
    p.wait()
    if job.cancelled:
        raise Cancelled
    if p.returncode:
        raise SendError({"none": "x_none_long", "folder": "x_folder", "kept": "x_kept", "other": "x_not_ours"}.get(word, "x_time"))


def free(root):
    """The card's free bytes; SendError when it is not a console's."""
    if not root or not os.path.isdir(root):
        raise SendError("card_none")
    if not os.path.isdir(os.path.join(root, "switch")):
        raise SendError("card_not")
    return shutil.disk_usage(root).free


def card(root, path, job):
    size, done = os.path.getsize(path), 0
    if free(root) < size:
        raise SendError("x_space")
    dest = os.path.join(root, *FOLDER)
    os.makedirs(dest, exist_ok=True)
    final = os.path.join(dest, os.path.basename(path))
    if os.path.exists(final):
        def read(at, n):
            with open(final, "rb") as f:
                f.seek(at)
                return f.read(n)
        if not ours(read):
            raise SendError("x_not_ours")
    try:
        with open(path, "rb") as a, open(final + ".part", "wb") as b:
            while chunk := a.read(1 << 20):
                b.write(chunk)
                done += len(chunk)
                job.step(done, size)
            b.flush()
            os.fsync(b.fileno())
        os.replace(final + ".part", final)
    except BaseException:
        if os.path.exists(final + ".part"):
            os.remove(final + ".part")
        raise


def connect(host, port):
    if not host.strip():
        raise SendError("x_address")
    f = ftplib.FTP()
    try:
        f.connect(host.strip().removeprefix("ftp://").rstrip("/"), int(port or 5000), timeout=8)
        f.login()
    except (OSError, ValueError, EOFError, *ftplib.all_errors) as e:
        f.close()
        raise SendError("x_ftp", e) from e
    return f


def ftp_check(host, port):
    """How long the console takes to answer, in ms."""
    f = connect(host, port)
    try:
        t = time.perf_counter()
        f.voidcmd("NOOP")
        return max(1, round((time.perf_counter() - t) * 1000))
    except (OSError, EOFError, *ftplib.all_errors) as e:
        raise SendError("x_ftp", e) from e
    finally:
        f.close()


def ftp(host, port, path, job):
    f = connect(host, port)
    name, size, done = os.path.basename(path), os.path.getsize(path), 0
    part = name + ".part"

    def sent(chunk):
        nonlocal done
        done += len(chunk)
        job.step(done, size)
    try:
        f.cwd("/")
        for d in FOLDER:
            try:
                f.cwd(d)
            except ftplib.error_perm:
                f.mkd(d)
                f.cwd(d)
        f.sock.settimeout(60)
        # a file of the name there, its case aside (the card's FAT does not tell names apart by it)
        try:
            listed = [os.path.basename(n) for n in f.nlst()]
            there = next((n for n in listed if n.lower() == name.lower()), None)
        except ftplib.error_perm:                  # an empty folder, or a listing refused: then a read says
            listed, there = None, name

        def read(at, n):
            # a connection of its own, closed after: a transfer cut short must not unsettle the one that sends
            g = connect(host, port)
            try:
                g.cwd("/" + "/".join(FOLDER))
                g.voidcmd("TYPE I")
                conn = g.transfercmd("RETR " + there, rest=at)
                got = b""
                with conn:
                    while len(got) < n and (chunk := conn.recv(n - len(got))):
                        got += chunk
                return got
            finally:
                g.close()
        if there:
            try:
                mine = ours(read)
            except ftplib.error_perm as e:
                # 550 "no such file" is taken at its word only when the folder could not be listed; a file the
                # listing showed, or any other refusal, is not known to be ours, so it is not replaced
                if listed is not None or not str(e).startswith("550"):
                    raise
                mine = True
            if not mine:
                raise SendError("x_not_ours")
        with open(path, "rb") as fh:
            f.storbinary("STOR " + part, fh, 1 << 18, sent)
        try:
            f.delete(name)                     # the older one only now that the new one is whole
        except ftplib.error_perm:
            pass
        f.rename(part, name)
    except Cancelled:
        f.close()                              # the transfer breaks off; what came is of no use
        try:
            f = connect(host, port)
            f.cwd("/" + "/".join(FOLDER))
            f.delete(part)
        except (SendError, OSError, EOFError, *ftplib.all_errors):
            pass
        raise
    except (OSError, EOFError, *ftplib.all_errors) as e:
        raise SendError("x_ftp", e) from e
    finally:
        f.close()
