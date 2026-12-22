"""The release: nds-nx's files with a Python of their own, and an installer of them.

    python tools/package.py [--iscc PATH/ISCC.exe]        → dist/nds-nx/, dist/nds-nx-VERSION-setup.exe

Windows only; run by a Python that has PySide6-Essentials and ninja (nds-nx.bat's own does). Python's embeddable
package comes from python.org, for the version of the Python that runs this.
"""
import argparse
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.join(ROOT, "client")]
import build                                                                         # noqa: E402

# of PySide6, what the window uses
QT = ["Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Svg.dll", "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "QtSvg.pyd", "pyside6.abi3.dll",
      "__init__.py", "_config.py", "_git_pyside_version.py", "msvcp140*.dll", "vcruntime140*.dll", "concrt140.dll",
      "plugins/platforms/qwindows.dll", "plugins/styles/*.dll", "plugins/imageformats/qjpeg.dll", "plugins/imageformats/qico.dll", "plugins/imageformats/qsvg.dll",
      "plugins/iconengines/qsvgicon.dll", "translations/qtbase_uk.qm"]
OURS = ["LICENSE", "ndskit/runtime", "ndskit/LICENSE", "ndskit/VENDORED_FROM.txt", "core/bin/nds-core.exe", "client", "tools", "platform/switch", "README.md", "README.uk.md", "ARCHITECTURE.md", "ARCHITECTURE.uk.md"]
PYTHON_SHA256 = {"3.12.10": "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iscc", default=shutil.which("ISCC") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")
    a = ap.parse_args()
    dist = os.path.join(ROOT, "dist")
    app = os.path.join(dist, "nds-nx")
    shutil.rmtree(app, ignore_errors=True)
    os.makedirs(app)
    for x in OURS:
        src, to = os.path.join(ROOT, x), os.path.join(app, x)
        if os.path.isdir(src):
            shutil.copytree(src, to, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git*", "package.py", "validate.py"))
        else:
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copy2(src, to)
    shutil.copy2(os.path.join(ROOT, "installer", "NOTICE.txt"), app)

    runtime = os.path.join(app, "runtime")
    version = "%d.%d.%d" % sys.version_info[:3]
    cached = os.path.join(build.HOME, "dl", "python-%s-embed.zip" % version)
    if not os.path.exists(cached):
        os.makedirs(os.path.dirname(cached), exist_ok=True)
        urllib.request.urlretrieve("https://www.python.org/ftp/python/%s/python-%s-embed-amd64.zip" % (version, version), cached)
    with open(cached, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    print("Python %s: %s%s" % (version, digest, "" if PYTHON_SHA256.get(version) == digest else "   (compare with python.org's)"))
    with zipfile.ZipFile(cached) as z:
        z.extractall(runtime)
    # where that Python looks for modules: its own and ours, nothing of the user's
    pth = glob.glob(os.path.join(runtime, "python*._pth"))[0]
    with open(pth, "w", encoding="utf-8") as f:
        f.write("%s.zip\n.\nLib\\site-packages\n..\n..\\tools\n..\\client\n" % os.path.basename(pth)[:-5])
    import PySide6
    import shiboken6
    site = os.path.join(runtime, "Lib", "site-packages")
    qt = os.path.dirname(PySide6.__file__)
    for pattern in QT:
        found = glob.glob(os.path.join(qt, pattern))
        if not found:
            sys.exit("PySide6 has no %s" % pattern)
        for f in found:
            to = os.path.join(site, "PySide6", os.path.relpath(f, qt))
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copy2(f, to)
    shutil.copytree(os.path.dirname(shiboken6.__file__), os.path.join(site, "shiboken6"), ignore=shutil.ignore_patterns("__pycache__", "*.pyi", "*.lib"))
    shutil.copy2(build.ninja(), runtime)

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    q = QGuiApplication.instance() or QApplication([])
    import ui
    if not ui.app_icon().pixmap(256, 256).scaled(256, 256).save(os.path.join(app, "client", "assets", "nds-nx.ico"), "ICO"):
        sys.exit("the icon could not be written")
    del q
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(app) for f in fs)
    print("dist/nds-nx: %d MB" % (size >> 20))
    if not os.path.exists(a.iscc):
        sys.exit("Inno Setup is not here (%s): https://jrsoftware.org/isdl.php; or --iscc" % a.iscc)
    subprocess.run([a.iscc, "/Q", "/DVersion=" + build.VERSION, "/DApp=" + app, "/DOut=" + dist, os.path.join(ROOT, "installer", "nds-nx.iss")], check=True)
    setup = os.path.join(dist, "nds-nx-%s-setup.exe" % build.VERSION)
    with open(setup, "rb") as f:
        print("%s: %d MB, sha256 %s" % (setup, os.path.getsize(setup) >> 20, hashlib.sha256(f.read()).hexdigest()))


if __name__ == "__main__":
    main()
