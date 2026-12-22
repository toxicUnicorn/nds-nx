"""A .nro to the console: over USB (MTP), to the SD card in the PC, or over FTP.

What goes wrong is raised as SendError(key, ...): a text of lang.py."""
import ftplib
import os
import shutil
import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FOLDER = ("switch", "nds-nx")                  # on the SD card
HERE = os.path.dirname(os.path.abspath(__file__))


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
        raise SendError({"none": "x_none_long", "folder": "x_folder", "kept": "x_kept"}.get(word, "x_time"))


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
