"""nds-nx's window: a dump in, a .nro out, and off to the console.

Started by nds-nx.bat. The building itself is tools/build.py's; this shows how it goes. Each screen is
drawn from the window's state (paint_game, paint_console, paint_setup) and drawn anew when the state or
the language changes; what moves while something is going on is changed in place."""
import json
import locale
import os
import re
import signal
import struct
import subprocess
import sys
import time

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QRunnable, QStandardPaths, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QDialog, QFileDialog, QGridLayout, QLabel, QLineEdit, QMainWindow,
                               QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QSystemTrayIcon, QWidget)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "client"), os.path.join(ROOT, "tools")]
import build                                                                        # noqa: E402
import lang                                                                         # noqa: E402
import rominfo                                                                      # noqa: E402
import send                                                                         # noqa: E402
from lang import number, t                                                          # noqa: E402
from ui import (BAD, BLUE, BODY, CARD, DARK, DIM, GREEN, HERE, LINE, MINT, SIDE, STYLE, TEXT, WARN, Bar, Check,   # noqa: E402
                Choice, Drop, Elided, Pill, Ring, app_icon, art, boxed, button, cols, glyph, icon, line, load_fonts, panel,
                pixmap, raw_icon, rich, rows, span, svg, text, title)

# beside the sources for who works on them; installed, in Documents
GAMES = os.path.join(ROOT, "games") if os.path.isdir(os.path.join(ROOT, "platform", "headless")) else \
    os.path.join(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation).replace("/", os.sep), "nds-nx")
SETTINGS = os.path.join(build.HOME, "settings.json")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PYTHON = os.path.join(os.path.dirname(sys.executable), "python" + build.EXE)         # pythonw says nothing


class Task(QRunnable):
    """fn(told) off the window's thread; done(result, error) and on(what told is given) on it."""
    class Told(QObject):
        done = Signal(object, object)
        on = Signal(object)

    alive = set()

    def __init__(self, fn, done, on=None):
        super().__init__()
        self.setAutoDelete(False)
        self.fn, self.told = fn, Task.Told()
        self.told.done.connect(lambda r, e: (Task.alive.discard(self), done(r, e)))
        if on:
            self.told.on.connect(on)
        Task.alive.add(self)
        QThreadPool.globalInstance().start(self)

    def run(self):
        try:
            result, error = self.fn(self.told.on.emit), None
        except Exception as e:                                                      # told to the user
            result, error = None, e
        self.told.done.emit(result, error)


def clock(s):
    return "%d:%02d" % (int(s) // 60, int(s) % 60)


def took(s):
    return t("s", s) if s < 90 else t("min_s", s // 60, s % 60)


def thousands(n):
    return "{:,}".format(n).replace(",", "\u00a0" if lang.now == "uk" else ",")


def nro_info(path):
    """{name, icon}: what a .nro says of itself."""
    out = {"name": os.path.splitext(os.path.basename(path))[0], "icon": None}
    try:
        with open(path, "rb") as f:
            f.seek(0x18)
            size = struct.unpack("<I", f.read(4))[0]
            f.seek(size)
            head = struct.unpack("<4sI6Q", f.read(0x38))
            if head[0] == b"ASET":
                f.seek(size + head[2])
                img = QImage.fromData(f.read(min(head[3], 1 << 20)))
                f.seek(size + head[4])
                out["name"] = f.read(0x200).split(b"\0")[0].decode("utf-8", "replace") or out["name"]
                if not img.isNull():
                    edge = img.width() // 16
                    out["icon"] = img.copy(edge, edge, img.width() - 2 * edge, img.height() - 2 * edge)
    except (OSError, struct.error):
        pass
    return out


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("nds-nx")
        self.resize(1060, 720)
        self.setMinimumSize(980, 680)
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                self.set = json.load(f)
        except (OSError, ValueError):
            self.set = {}
        try:
            home = (locale.getlocale()[0] or "").lower()
        except ValueError:
            home = ""
        lang.now = self.set.get("lang") or ("uk" if home.startswith(("uk", "ukrain")) else "en")
        self.page = 0
        self.stage, self.bad = "empty", None            # empty, chosen, building, done, error
        self.rom = self.info = self.picture = self.proc = None
        self.file_name, self.best, self.log, self.log_open = "", bool(self.set.get("best")), [], False
        self.step, self.stopped, self.reason, self.t0, self.took1, self.seconds = 1, False, "", 0, 0, 0
        self.at, self.of, self.seen = 0, 0, set()
        self.games, self.game, self.way = [], None, self.set.get("way", "usb")
        self.links = {}                                 # how each way's last check went: (words, kind)
        self.sending = self.sent = None                 # a send.Job; (words, kind)
        self.tools, self.getting, self.get_error = {}, None, ""
        self.got, self.gwords = None, ""
        self.live = {}                                  # what is changed in place on the screen shown
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.look()
        self.tick = QTimer(self, interval=500, timeout=self.beat)
        QShortcut(QKeySequence("Ctrl+O"), self, self.browse)
        QShortcut(QKeySequence("F1"), self, self.help)
        self.draw()

    # ---- the frame --------------------------------------------------------------------------------
    def draw(self):
        side = QWidget(objectName="side")
        side.setFixedWidth(216)
        side.setStyleSheet("QWidget#side { background: %s; }" % SIDE)
        self.nav, items = QButtonGroup(self), []
        for i, key in enumerate(("game", "console", "setup")):
            b = QPushButton("  " + t(key), objectName="nav", checkable=True)
            b.setIconSize(b.iconSize() * 1.25)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.TabFocus)
            self.nav.addButton(b, i)
            items.append(b)
        self.nav.idClicked.connect(self.go)
        self.warn = QWidget(self.nav.button(2))
        self.warn.setGeometry(156, 19, 10, 10)
        self.warn.setAttribute(Qt.WA_StyledBackground)
        self.warn.setStyleSheet("background: %s; border-radius: 5px;" % WARN)
        self.warn.setToolTip(t("missing"))
        langs, picks = QButtonGroup(self), []
        for code, name in lang.LANGS:
            b = QPushButton(name, objectName="lang", checkable=True, checked=code == lang.now)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, c=code: self.speak(c))
            langs.addButton(b)
            picks.append(b)
        logo = text("<span style='color:%s'>nds</span><span style='color:%s'>-nx</span>" % (TEXT, MINT), 15, font="Press Start 2P",
                    rich=True, wrap=False, line=20)
        words = rows(text(t("version", build.VERSION), 12, DIM, wrap=False), text(t("help_key"), 12, DIM, wrap=False), gap=2)
        box = rows(cols(10, rows(logo, text("Nintendo DS → Switch", 12, DIM, wrap=False), gap=8), None, gap=0), 32, rows(*items, gap=6), None,
                   cols(2, *picks, None, gap=4), 10, cols(10, words, None, gap=0))
        box.setContentsMargins(16, 28, 16, 20)
        side.setLayout(box)
        self.pages = QStackedWidget()
        for _ in range(3):
            self.pages.addWidget(QWidget())
        middle = QWidget()
        middle.setLayout(cols(side, (self.pages, 1), gap=0))
        middle.setFocusPolicy(Qt.ClickFocus)
        self.setCentralWidget(middle)
        middle.setFocus()
        self.go(self.page)
        self.mark()

    def speak(self, code):
        if code != lang.now:
            lang.now = code
            self.keep(lang=code)
            self.links.clear()
            self.sent = self.bad = None
            self.draw()

    def go(self, i):
        self.page = i
        self.nav.button(i).setChecked(True)
        for k, key in enumerate(("game", "console", "setup")):
            self.nav.button(k).setIcon(icon(key, TEXT if k == i else DIM))
        if i == 1 and not self.sending:
            self.list_games()
        self.paint()

    def paint(self, only=None):
        """The screen shown, drawn anew; `only`: if it is this one."""
        if only is not None and only != self.page:
            return                                      # it is drawn when it is gone to
        i, self.live = self.page, {}
        old, new = self.pages.widget(i), QWidget(objectName="page")
        box = (self.paint_game, self.paint_console, self.paint_setup)[i]()
        box.setContentsMargins(40, 32, 40, 32)
        new.setLayout(box)
        self.centralWidget().setFocus()                 # not to the next button when the one pressed goes
        self.pages.removeWidget(old)
        self.pages.insertWidget(i, new)
        self.pages.setCurrentIndex(i)
        old.deleteLater()
        self.beat()

    def head(self, key, words):
        return rows(title(t(key)), text(t(words), 14, DIM), gap=6)

    def keep(self, **kw):
        self.set.update(kw)
        try:
            os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(self.set, f, ensure_ascii=False, indent=1)
        except OSError:
            pass                                                                    # not remembered, nothing worse

    def help(self):
        d = QDialog(self)
        d.setWindowTitle(t("help"))
        d.setMinimumWidth(520)
        box = rows(title(t("help"), 26), text(t("help_text"), rich=True), cols(None, button(t("close"), d.accept, "main")), gap=16)
        box.setContentsMargins(28, 24, 28, 24)
        d.setLayout(box)
        d.exec()

    def tell(self, words):
        """In the corner of the screen, when the window is not in front."""
        if not self.isActiveWindow() and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()
            self.tray.showMessage("nds-nx", words, app_icon())
            QApplication.alert(self)
            QTimer.singleShot(15000, self.tray.hide)

    # ---- the game ------------------------------------------------------------------------------------
    def paint_game(self):
        return {"empty": self.game_empty, "chosen": self.game_chosen, "building": self.game_building, "done": self.game_done,
                "error": self.game_error}[self.stage]()

    def game_empty(self):
        with open(os.path.join(HERE, "assets", "cartridge.svg"), "rb") as f:
            pic = QLabel()
            pic.setPixmap(svg(f.read(), 96, 96))
        head, sub = text(t("drop"), 22, bold=True, wrap=False), text(t("drop_sub"), 14, DIM, wrap=False)
        dash = [line(), line()]
        for d in dash:
            d.setFixedWidth(56)
        either = [cols(None, dash[0], text(t("or"), 13, DIM, wrap=False), dash[1], None)] if not self.bad else []
        box = rows(None, cols(None, pic, None), 6, cols(None, head, None), cols(None, sub, None), 4, *either, 4,
                   cols(None, button(t("pick_other" if self.bad else "pick"), self.browse, "main"), None),
                   cols(None, text("Ctrl+O", 12, DIM, wrap=False), None), None, gap=8)
        box.setContentsMargins(32, 24, 32, 24)
        zone = Drop(box)

        def over(path):
            zone.hot(bool(path))
            head.setText(t("release") if path else t("drop"))
            try:
                size = " · " + t("mb", os.path.getsize(path) >> 20) if path else ""
            except OSError:
                size = ""
            sub.setText(os.path.basename(path) + size if path else t("drop_sub"))
        zone.over.connect(over)
        zone.dropped.connect(self.choose)
        top = []
        if self.bad:
            top = [panel(cols(rows(glyph("cross", BAD, 22), None), (rows(text(t("bad"), 15, bold=True), text(self.bad, 14, DIM), gap=4), 1), gap=14),
                         (18, 16, 18, 16), radius=12, border="1px solid " + BAD)]
        own = [] if self.bad else [cols(glyph("info", DIM, 18), (text(t("own"), 13, DIM), 1), gap=10)]
        return rows(self.head("game", "game_sub"), *top, (zone, 1), *own, gap=24)

    def browse(self):
        if self.proc or self.sending:
            return
        path, _ = QFileDialog.getOpenFileName(self, t("dump"), os.path.dirname(self.rom or ""), "Nintendo DS (*.nds);;* (*)")
        if path:
            self.choose(os.path.normpath(path))

    def choose(self, path):
        if self.proc:
            return
        name = os.path.basename(path)
        try:
            info = rominfo.read(path)
        except (OSError, ValueError) as e:
            packed = path.lower().endswith((".zip", ".7z", ".rar"))
            self.bad = t("bad_read", name, e.strerror or e) if isinstance(e, OSError) else t("bad_zip" if packed else "bad_nds", name)
            self.stage = "empty"
        else:
            self.bad, self.rom, self.info, self.stage = None, path, info, "chosen"
            self.picture = raw_icon(info["icon"])
            self.file_name = build.clean(re.sub(r"\s*[\(\[].*", "", os.path.splitext(name)[0]))[:40]
            self.file_name = build.own_name(GAMES, self.file_name, info["code"])
            self.log = []
        self.go(0)

    def small(self):
        """The game being built, in a line."""
        i = self.info
        more = "%s · %s · %s" % (rich(i["maker"] or "Nintendo DS"), span(i["code"]), span(t("mb", os.path.getsize(self.rom) >> 20)))
        file = Elided(self.file_name + ".nro", 13, BLUE)
        for_ = text(t("for_switch"), 13, DIM, wrap=False)
        for w in (file, for_):
            w.setAlignment(Qt.AlignRight)
        file.setFixedWidth(220)
        return panel(cols(boxed(art(self.picture, 48), 56), (rows(Elided(i["title"], 16, bold=True), text(more, 13, DIM, rich=True, wrap=False), gap=2), 1),
                          rows(for_, file, gap=2), gap=16), (16, 14, 16, 14))

    def game_chosen(self):
        i = self.info

        def fact(name, value, color=TEXT, font=None):
            return rows(text(t(name), 12, DIM, wrap=False), Elided(value, 15, color, font=font), gap=4)
        facts = cols((fact("maker", i["maker"] or "—"), 1), (fact("code", i["code"], BLUE, "Consolas"), 1),
                     (fact("size", t("mb", os.path.getsize(self.rom) >> 20), BLUE), 1), gap=16)
        what = cols((rows(text(t("chosen"), 12, DIM, wrap=False), text(i["title"], 22 if len(i["title"]) > 30 else 24, bold=True), None, gap=4), 1),
                    rows(button(t("change"), self.browse, "small"), None), gap=16)
        card = panel(cols(boxed(art(self.picture, 128), 144, radius=10), (rows(what, None, facts, 4), 1), gap=24), (20, 20, 20, 20))
        name = QLineEdit(self.file_name, maxLength=40)
        name.setFixedWidth(400)
        go = button(t("build"), self.start, "main")
        go.setMinimumWidth(168)

        def named(s):
            self.file_name = s
            go.setEnabled(bool(re.sub(r"[^A-Za-z0-9]", "", s)) and self.ready())
        name.textEdited.connect(named)
        named(self.file_name)
        name.returnPressed.connect(lambda: go.isEnabled() and self.start())

        def best(on):
            self.best = on
            self.keep(best=on)
        options = panel(rows(text(t("file_name"), bold=True), 8, cols(name, text(".nro", 15, DIM, wrap=False), None, gap=8), 8,
                             text(t("file_help"), 13, DIM), 18, line(), 18, Check(t("best"), t("best_help"), self.best, best)))
        note = Elided("%s %s" % (t("save_to"), GAMES), 13, DIM) if self.ready() else button(t("need_setup"), lambda: self.go(2), "link")
        foot = cols((note, 1), go, gap=16) if self.ready() else cols(note, None, go)
        return rows(self.head("game", "chosen_sub"), card, options, None, foot, gap=24)

    def ready(self):
        return bool(self.tools) and all(self.tools.values())

    # ---- a build -------------------------------------------------------------------------------------
    def run(self, args, line_do, done):
        """A command of ours in the background: its lines to line_do, its exit code to done."""
        p = QProcess(self)
        e = QProcessEnvironment.systemEnvironment()
        e.insert("PYTHONIOENCODING", "utf-8")
        e.insert("NDS_GROUP", "1")
        p.setProcessEnvironment(e)
        p.setProcessChannelMode(QProcess.MergedChannels)
        rest = [b""]

        def read():
            *lines, rest[0] = (rest[0] + p.readAllStandardOutput().data()).split(b"\n")
            for b in lines:
                s = b.decode("utf-8", "replace").rstrip()
                if s:
                    line_do(s)

        def end(code, *_):
            if p.property("over"):
                return
            p.setProperty("over", True)
            read()
            if rest[0].strip():
                line_do(rest[0].decode("utf-8", "replace").rstrip())
            p.deleteLater()
            done(code)
        p.readyReadStandardOutput.connect(read)
        p.finished.connect(end)
        p.errorOccurred.connect(lambda k: k == QProcess.FailedToStart and end(-1))
        p.start(PYTHON, ["-u", *args])
        return p

    @staticmethod
    def kill(p):
        """A command and all it has started."""
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.processId())], capture_output=True, creationflags=NO_WINDOW)
        else:
            try:
                os.killpg(p.processId(), signal.SIGTERM)
            except OSError:                               # it has no group of its own
                p.terminate()

    def start(self):
        self.file_name = build.clean(self.file_name)
        self.stage, self.step, self.stopped, self.log = "building", 1, False, []
        self.t0, self.at, self.seen = time.time(), 0, set()
        with open(self.rom, "rb") as f:                              # its overlays: how much there is to do
            f.seek(0x50)
            _, n9, _, n7 = struct.unpack("<4I", f.read(16))
        self.of = (n9 + n7) // 32
        self.proc = self.run([os.path.join(ROOT, "tools", "build.py"), self.rom, self.file_name, "--out", GAMES,
                              "--opt=" + ("-O2" if self.best else "-O1")],
                             self.said, self.ended)
        self.tick.start()
        self.go(0)

    def said(self, s):
        self.log.append(s)
        if "log" in self.live:
            self.live["log"].appendPlainText(s)
        if "last" in self.live:
            self.live["last"].setText(s)
        m, o = re.match(r"\[(\d+)/(\d+)\]", s), re.match(r"overlay (\d+):", s)
        if s.startswith("== building"):
            self.step, self.took1 = 2, time.time() - self.t0
            self.at = self.of = 0
            self.paint(0)
        elif m and self.step == 2:
            self.at, self.of = int(m[1]), int(m[2])
        elif o and self.step == 1:
            self.seen.add(o[1])
            self.at = min(len(self.seen), self.of)

    def beat(self):
        """What changes with time."""
        v = self.live
        if self.stage == "building" and "bar" in v:
            known = self.of > 1
            v["bar"].set(self.at / self.of if known else None)
            s = ""
            if known:
                s = "%s · %s · " % (span("%d %%" % (100 * self.at // self.of)),
                                    t("parts_of" if self.step == 1 else "files_of", span(thousands(self.at)), span(thousands(self.of))))
            v["count"].setText(s + t("passed", clock(time.time() - self.t0)))
        if self.sending and "sbar" in v:
            (done, size), words, passed = self.sending.at, self.sending.words, time.time() - self.sending.t0
            if not size:
                v["sbar"].set(None)
                v["scount"].setText(rich(t(words, clock(passed)) if words == "usb_wait" else t(words or "checking")))
            else:
                v["sbar"].set(done / size)
                v["percent"].setText("%d %%" % (100 * done // size))
                speed = done / max(passed, 0.1)
                left = "" if passed < 1 or not speed else " · " + t("left_s", took(max(1, round((size - done) / speed))))
                v["scount"].setText("%s %s %s · %s%s" % (span(number(done / 1048576)), t("of"), span(t("mb", number(size / 1048576))),
                                                         t("speed", number(speed / 1048576)), left))
        if self.getting and "gbar" in v:
            v["gbar"].set(self.got / 100 if self.got is not None else None)
            v["gwords"].setText(self.gwords)

    def stop(self):
        self.stopped = True
        self.live["stop"].setEnabled(False)
        self.live["stop"].setText(t("stopping"))
        self.kill(self.proc)

    def ended(self, code):
        self.proc = None
        self.tick.stop()
        self.seconds = int(time.time() - self.t0)
        if self.stopped:
            self.stage = "chosen"
        elif code == 0:
            self.stage = "done"
            self.tell(t("note_done", self.info["title"]))
        else:
            self.stage, self.log_open, self.reason = "error", False, self.why()
            self.tell(t("note_bad", self.info["title"]))
        self.paint(0)

    def why(self):
        s = "\n".join(self.log[-200:])
        if re.search(r"MemoryError|out of memory|virtual memory|Cannot allocate|Killed|bad_alloc|paging file", s):
            return "memory"
        if re.search(r"No space left|not enough space|Errno 28", s):
            return "disk"
        if re.search(r"is not here|No such file.*(gcc|g\+\+|ninja)", s):
            return "tools"
        return "translate" if self.step == 1 else "compile"

    def log_view(self):
        view = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        view.setPlainText("\n".join(self.log))
        QTimer.singleShot(0, view, lambda: view.verticalScrollBar().setValue(view.verticalScrollBar().maximum()))
        self.live["log"] = view
        return view

    def copy_log(self, b):
        QApplication.clipboard().setText("\n".join(self.log))
        was = b.text()
        b.setText(t("copied"))
        QTimer.singleShot(1500, b, lambda: b.setText(was))

    def fold(self):
        self.log_open = not self.log_open
        self.paint(0)

    def log_panel(self):
        if not self.log_open:
            last = self.live["last"] = Elided(self.log[-1] if self.log else "", 12, DIM, font="Consolas")
            return panel(cols(text(t("log"), bold=True, wrap=False), (last, 1), button(t("show"), self.fold, "link", "down", BLUE, after=True), gap=16),
                         (20, 8, 12, 8))
        copy = button(t("copy"), lambda: self.copy_log(copy), "link")
        head = cols(text(t("log"), bold=True, wrap=False), None, copy, button(t("hide"), self.fold, "link", "up", BLUE, after=True), gap=4)
        return panel(rows(head, (self.log_view(), 1), gap=6), (20, 8, 12, 14))

    @staticmethod
    def digit(n, state):
        """A step's number: now, later or done."""
        w = text(str(n), 14, {"now": DARK, "later": DIM, "done": MINT}[state], font="Pixelify Sans", wrap=False)
        if state == "done":
            w.setPixmap(pixmap("check", MINT, 14, 3.2))
        w.setFixedSize(24, 24)
        w.setAlignment(Qt.AlignCenter)
        w.setStyleSheet(w.styleSheet() + " border-radius: 12px; font-weight: 700; "
                        + {"now": "background: %s;" % MINT, "later": "border: 2px solid %s;" % LINE, "done": "background: %s;" % SIDE}[state])
        return w

    def game_building(self):
        n, two = self.step, self.step == 2
        between = line()
        between.setFixedSize(48, 2)
        between.setStyleSheet("background: %s;" % (MINT if two else LINE))
        steps = cols(self.digit(1, "done" if two else "now"),
                     text(t("step1") + (" · " + clock(self.took1) if two else ""), 13, DIM if two else TEXT, bold=not two, wrap=False), 4, between, 4,
                     self.digit(2, "now" if two else "later"), text(t("step2"), 13, TEXT if two else DIM, bold=two, wrap=False), None, gap=8)
        self.live["bar"], self.live["count"] = Bar(), text("", 13, DIM, rich=True, wrap=False)
        self.live["stop"] = button(t("stopping") if self.stopped else t("stop"), self.stop, "", "stop", size=14)
        self.live["stop"].setEnabled(not self.stopped)
        work = panel(rows(steps, 16, text(t("step%d_h" % n), 20, bold=True, line=26), 4, text(t("step%d_p" % n), 13, DIM), 16, self.live["bar"], 14,
                          cols((self.live["count"], 1), self.live["stop"], gap=16)), (24, 22, 24, 20))
        log = [(self.log_panel(), 1)] if self.log_open else [self.log_panel(), None]
        return rows(self.head("game", "building_sub"), self.small(), work, *log, gap=24)

    def out(self):
        return os.path.join(GAMES, self.file_name, self.file_name + ".nro")

    def game_done(self):
        try:
            size = t("mb", number(os.path.getsize(self.out()) / 1048576))
        except OSError:
            size = "—"

        def fact(name, w):
            return rows(text(t(name), 12, DIM, wrap=False), w, gap=4)
        folder = os.path.dirname(self.out())
        facts = panel(cols((fact("file", Elided(self.file_name + ".nro", 14, BLUE, font="Consolas")), 1), (fact("size", text(size, 14, BLUE)), 1),
                           (fact("folder", Elided(folder, 14)), 1), gap=16), (18, 16, 18, 16), BODY, 10)
        head = cols(boxed(glyph("check", MINT, 28, 2.8), 52, GREEN, 14),
                    rows(title(t("done_h", took(self.seconds)), 26), text(t("done_p"), 14, DIM, wrap=False), gap=2), None, gap=18)
        result = panel(rows(head, facts, cols(button(t("to_console"), self.to_console, "main", "arrow", DARK, 18),
                                              button(t("open_folder"), lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)), "big"), None), gap=24),
                       (28, 28, 28, 28))
        log = [(panel(rows((self.log_view(), 1)), (12, 12, 12, 12)), 1)] if self.log_open else [None]

        def other():
            self.stage, self.rom = "empty", None
            self.paint(0)
        foot = cols(button(t("hide_log") if self.log_open else t("show_log", thousands(len(self.log))), self.fold, "link",
                           "up" if self.log_open else "down", BLUE, after=True), None, button(t("another"), other, "link"))
        return rows(self.head("game", "done_sub"), self.small(), result, *log, foot, gap=16 if self.log_open else 24)

    def game_error(self):
        r = self.reason
        steps = {"memory": ["e_memory_1", *(["e_memory_2"] if self.best else []), "e_memory_3"], "disk": ["e_disk_1", "e_disk_2"],
                 "tools": ["e_tools_1", "e_tools_2"]}.get(r, ["e_code_1", "e_code_2"])
        hint = next((s for s in reversed(self.log) if re.search(r"error|Error|not here|No space|out of memory", s)), self.log[-1] if self.log else "")
        code = panel(cols((Elided(hint, 12, BAD, font="Consolas"), 1)), (14, 10, 14, 10), SIDE, 10)
        copy = button(t("copy_log"), lambda: self.copy_log(copy), "big")

        def options():
            self.stage = "chosen"
            self.paint(0)
        body = panel(rows(cols(boxed(glyph("alert", BAD, 24, 2.4), 44, "#4E3E3E", 12), (text(t("error_h", self.step), 20, bold=True), 1), gap=16),
                          rows(text(t("why"), 12, DIM), text(t("e_" + r), 15), gap=4),
                          rows(text(t("what"), 12, DIM), *[text("%d.  %s" % (n, t(k))) for n, k in enumerate(steps, 1)], gap=4), code,
                          cols(button(t("again"), self.start, "main"), copy, None, button(t("options"), options, "link")), gap=18), border="1px solid " + BAD)
        return rows(self.head("game", "error_sub"), self.small(), body, None, gap=24)

    # ---- the console ----------------------------------------------------------------------------------
    def list_games(self):
        kept, found = self.game["path"] if self.game else None, []
        for d in os.scandir(GAMES) if os.path.isdir(GAMES) else ():
            for f in os.scandir(d.path) if d.is_dir() else ():
                if f.name.endswith(".nro"):
                    st = f.stat()
                    found.append({"path": f.path, "size": st.st_size, "time": st.st_mtime, **nro_info(f.path)})
        self.games = sorted(found, key=lambda g: -g["time"])
        self.game = next((g for g in self.games if g["path"] == kept), self.games[0] if self.games else None)

    def to_console(self):
        self.list_games()
        self.game = next((g for g in self.games if os.path.normcase(g["path"]) == os.path.normcase(self.out())), self.game)
        self.sent = None
        self.go(1)

    @staticmethod
    def day(when):
        d = time.localtime(when)
        months = "січ. лют. бер. квіт. трав. черв. лип. серп. вер. жовт. лист. груд." if lang.now == "uk" else "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec"
        return "%d %s" % (d.tm_mday, months.split()[d.tm_mon - 1])

    def paint_console(self):
        if not self.games:
            box = rows(None, cols(None, boxed(glyph("console", DIM, 52, 1.6), 96, CARD, 20), None), 8, cols(None, text(t("empty_h"), 22, bold=True, wrap=False), None),
                       cols(None, text(t("empty_p"), 14, DIM, wrap=False), None), 10, cols(None, button(t("go_game"), lambda: self.go(0), "main"), None), None, gap=8)
            box.setContentsMargins(32, 32, 32, 32)
            zone = Drop(box)
            zone.setAcceptDrops(False)
            return rows(self.head("console", "empty_sub"), (zone, 1), gap=24)
        busy, many = bool(self.sending), len(self.games) > 4

        def caps(key, more=None):
            return cols(text(t(key).upper(), 13, DIM, bold=True, wrap=False), *([text(more, 13, BLUE, wrap=False)] if more else []), None, gap=8)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(12)
        group = QButtonGroup(self.pages)
        for i, g in enumerate(self.games):
            name = text(g["name"], 15, bold=True)
            name.setAlignment(Qt.AlignTop)
            name.setMaximumHeight(42)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            foot = text("%s · %s" % (span(t("mb", number(g["size"] / 1048576))), self.day(g["time"])), 13, DIM, rich=True, wrap=False)
            c = Choice(rows(boxed(art(g["icon"], 48), 56), 8, name, None, foot), 164, (15, 13, 12, 13))
            c.setChecked(g is self.game)
            c.setEnabled(not busy)
            c.setAccessibleName(g["name"])
            c.setToolTip(os.path.basename(g["path"]))
            c.clicked.connect(lambda _=False, g=g: self.pick(g))
            group.addButton(c)
            grid.addWidget(c, i // 4, i % 4)
        for k in range(4):
            grid.setColumnStretch(k, 1)
        inside, shelf = QWidget(), QScrollArea(widgetResizable=True)
        inside.setLayout(rows(grid, None))
        shelf.setWidget(inside)
        shelf.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        shelf.setMinimumHeight(166)
        if not many:
            shelf.setMaximumHeight(166)
            shelf.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        at = group.checkedButton()
        QTimer.singleShot(0, shelf, lambda: at and shelf.ensureWidgetVisible(at, 0, 0))
        ways, wgroup = [], QButtonGroup(self.pages)
        for key in ("usb", "card", "ftp"):
            c = Choice(cols(glyph(key, TEXT, 24), (rows(None, text(t(key), 15, bold=True, wrap=False), text(t(key + "_sub"), 12, DIM, wrap=False), None, gap=1), 1),
                            Ring(key == self.way)), 68, (18, 0, 18, 0))
            c.setChecked(key == self.way)
            c.setEnabled(not busy)
            c.setAccessibleName(t(key))
            c.clicked.connect(lambda _=False, k=key: self.pick_way(k))
            wgroup.addButton(c)
            ways.append((c, 1))
        shelf_box = rows(caps("built", str(len(self.games))), (shelf, 1), gap=10)
        top = [(shelf_box, 1)] if many else [shelf_box]
        rest = [] if many else [None]
        way = rows(caps("way"), cols(*ways), gap=10)
        if busy:
            return rows(self.head("console", "sending_sub"), *top, rows(way, self.sending_panel(), gap=12), *rest, gap=20)
        go = button(t("send"), self.send, "main", "arrow", DARK, 18)
        go.setMinimumWidth(168)
        if self.sent:
            words, kind = self.sent
            color = MINT if kind == "good" else BAD
            foot = cols(glyph("check" if kind == "good" else "alert", color, 20, 2.4), (text(words, 13, color), 1), gap=10)
        else:
            where = {"usb": t("usb"), "card": "%s %s" % (t("card"), self.set.get("card", "")), "ftp": "FTP %s" % self.set.get("host", "")}[self.way]
            foot = text("%s → %s · %s" % (span(self.game["name"], TEXT), rich(where), span(t("mb", number(self.game["size"] / 1048576)))), 13, DIM, rich=True)
        mine = {"usb": self.usb_panel, "card": self.card_panel, "ftp": self.ftp_panel}[self.way]()
        return rows(self.head("console", "console_sub"), *top, rows(way, mine, gap=12), *rest, cols((foot, 1), go, gap=16), gap=20)

    def pick(self, g):
        self.game, self.sent = g, None
        self.paint(1)

    def pick_way(self, key):
        self.way, self.sent = key, None
        self.keep(way=key)
        self.paint(1)

    def link(self):
        """How the last check of this way went."""
        self.live["link"] = Pill(*self.links.get(self.way, (t("unchecked"), "")))
        return self.live["link"]

    def linked(self, way, words, kind=""):
        self.links[way] = (words, kind)
        if way == self.way and "link" in self.live:
            self.live["link"].show_as(words, kind)

    def usb_panel(self):
        def check():
            self.linked("usb", t("checking"))
            Task(lambda _: send.usb("", send.Job(), True),
                 lambda _, e: self.linked("usb", t("x_none") if e else t("usb_ok"), "bad" if e else "good"))
        return panel(cols((rows(text(t("usb_h"), 15, bold=True), text(t("usb_p"), 13, DIM), gap=2), 1), self.link(), button(t("check"), check), gap=16),
                     (20, 14, 14, 14), radius=12)

    def card_panel(self):
        root = QLineEdit(self.set.get("card", ""), placeholderText="E:\\")
        root.setFixedWidth(280)
        root.setAccessibleName(t("card_h"))

        def look():
            try:
                self.linked("card", t("card_ok", send.free(root.text().strip()) >> 30), "good")
            except (send.SendError, OSError) as e:
                self.linked("card", self.words(e) if root.text().strip() else t("unchecked"), "bad" if root.text().strip() else "")

        def typed(s):
            self.keep(card=s.strip())
            look()

        def browse():
            d = QFileDialog.getExistingDirectory(self, t("card_h"))
            if d:
                root.setText(os.path.normpath(d))
                typed(root.text())
        root.textEdited.connect(typed)
        pill = self.link()
        look()
        return panel(rows(text(t("card_h"), 13, bold=True), cols(root, button(t("browse"), browse), None, pill, gap=8), text(t("card_p"), 13, DIM), gap=6),
                     (20, 14, 20, 14), radius=12)

    def ftp_panel(self):
        host = QLineEdit(self.set.get("host", ""), placeholderText="192.168.0.27")
        port = QLineEdit(str(self.set.get("port", "5000")), maxLength=5)
        host.setFixedWidth(220)
        port.setFixedWidth(84)
        host.setAccessibleName(t("host"))
        port.setAccessibleName(t("port"))

        def typed(_):
            self.keep(host=host.text().strip(), port=port.text().strip())
            self.linked("ftp", t("unchecked"))
        host.textEdited.connect(typed)
        port.textEdited.connect(typed)

        def check():
            self.linked("ftp", t("checking"))
            h, p = host.text(), port.text()

            def done(ms, e):
                self.linked("ftp", t("x_ftp_short") if e else t("ftp_ok", ms), "bad" if e else "good")
                if "link" in self.live:
                    self.live["link"].setToolTip(self.words(e) if e else "")
            Task(lambda _: send.ftp_check(h, p), done)
        head = text(t("host"), 13, bold=True, wrap=False)
        head.setFixedWidth(220)
        return panel(rows(cols(head, text(t("port"), 13, bold=True, wrap=False), None, gap=8),
                          cols(host, port, 8, button(t("check"), check), None, self.link(), gap=8), text(t("ftp_p"), 13, DIM), gap=6), (20, 14, 20, 14), radius=12)

    @staticmethod
    def words(e):
        if isinstance(e, send.SendError):
            return t(*e.args)
        return t("x_other", e.strerror or e if isinstance(e, OSError) else e)

    def send(self):
        g, way, s = self.game, self.way, dict(self.set)

        def work(told):
            job.progress, job.say = lambda done, size: told((done, size)), told
            if way == "usb":
                send.usb(g["path"], job)
            elif way == "card":
                send.card(s.get("card", ""), g["path"], job)
            else:
                send.ftp(s.get("host", ""), s.get("port", "5000"), g["path"], job)

        def on(x):
            if isinstance(x, str):
                job.words, job.t0 = x, time.time()
                self.beat()
            else:
                job.at = x

        def done(_, e):
            self.sending = None
            self.tick.stop()
            if isinstance(e, send.Cancelled):
                self.sent = (t("cancelled_usb", os.path.basename(g["path"])) if way == "usb" else t("cancelled"), "bad")
            elif e:
                self.sent = (self.words(e), "bad")
            else:
                self.sent = ("%s. %s" % (t("sent", g["name"]), t("sent_p")), "good")
                self.tell(t("sent", g["name"]))
            self.paint(1)
        job = self.sending = send.Job()
        job.at, job.words, job.t0, job.game = (0, 0), "", time.time(), g
        self.sent = None
        self.tick.start()
        self.paint(1)
        Task(work, done, on)

    def sending_panel(self):
        self.live["sbar"], self.live["scount"], self.live["percent"] = Bar(), text("", 13, DIM, rich=True), text("", 15, BLUE, bold=True, wrap=False)
        return panel(rows(cols((Elided(t("sending", self.sending.game["name"], t(self.way)), 16, bold=True), 1), self.live["percent"], gap=16), self.live["sbar"],
                          cols((self.live["scount"], 1), button(t("cancel"), self.sending.cancel), gap=16), gap=12), (20, 16, 20, 14), radius=12)

    # ---- the setup ----------------------------------------------------------------------------------------
    def look(self):
        """What a build needs, and whether it is here."""
        cc = bool(build.compiler())
        self.tools = {"gcc": cc or os.path.exists(os.path.join(build.TOOLS, "gcc", "bin", "aarch64-none-elf-g++" + build.EXE)),
                      "libs": cc or os.path.exists(os.path.join(build.TOOLS, "libs", "libnx", "switch.ld")), "ninja": bool(build.ninja())}

    def mark(self):
        self.warn.setVisible(not self.ready())

    def paint_setup(self):
        cards = []
        for key in ("gcc", "libs", "ninja"):
            ok = self.tools.get(key)
            cards.append(panel(cols((rows(text(t("t_" + key), 16, bold=True), text(t("t_%s_p" % key), 13, DIM), gap=2), 1),
                                    Pill(t("have") if ok else t("have_not"), "good" if ok else "warn"), gap=16), (20, 16, 20, 16), radius=12))
        if self.getting:
            self.live["gbar"], self.live["gwords"] = Bar(), text("", 13, DIM, wrap=False)
            below = panel(rows(text(t("getting"), 16, bold=True), self.live["gbar"], cols((self.live["gwords"], 1), button(t("cancel"), self.stop_getting)), gap=14))
        elif self.ready():
            below = panel(cols(boxed(glyph("check", MINT, 28, 2.8), 52, GREEN, 14),
                               (rows(text(t("ready_h"), 18, bold=True), text(t("ready_p"), 14, DIM), gap=2), 1),
                               button(t("go_game"), lambda: self.go(0), "main"), gap=18))
        else:
            bad = [text(self.get_error, 13, BAD)] if self.get_error else []
            below = panel(rows(cols((text(t("get_p"), 14, DIM), 1), button(t("get"), self.get, "main"), gap=16), *bad, gap=12))
        return rows(self.head("setup", "setup_sub"), rows(*cards, gap=12), below, None, gap=24)

    def get(self):
        self.get_error, self.got, self.gwords, tail = "", None, "", []

        def said(s):
            m = re.match(r"\[(\d+)/100\] .*?(\d+) of (\d+)", s)
            if m:
                self.got, self.gwords = int(m[1]), "%s %% · %s %s %s" % (m[1], m[2], t("of"), t("mb", m[3]))
            elif s.startswith("unpacking"):
                self.got, self.gwords = None, t("unpacking")
            else:
                tail.append(s)
            self.beat()

        def over():
            self.getting = None
            self.look()
            self.mark()
            self.paint()

        def step(args, then):
            def done(code):
                if self.getting == "stopped":
                    over()
                elif code:
                    self.get_error = t("get_bad", tail[-1] if tail else code)
                    over()
                else:
                    then()
            self.getting = self.run(args, said, done)
        script = [os.path.join(ROOT, "tools", "get_toolchain.py")]
        if build.ninja():
            step(script, over)
        else:
            step(["-m", "pip", "install", "--disable-pip-version-check", "-q", "ninja"], lambda: step(script, over))
        self.paint(2)

    def stop_getting(self):
        p, self.getting = self.getting, "stopped"
        self.kill(p)

    def closeEvent(self, e):
        for p in (self.proc, self.getting):
            if isinstance(p, QProcess):
                p.setProperty("over", True)
                self.kill(p)
                p.waitForFinished(3000)
        if self.sending:
            self.sending.cancel()
            QThreadPool.globalInstance().waitForDone(5000)
        e.accept()


def main():
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("nds-nx")           # its own icon on the taskbar
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    load_fonts()
    app.setStyleSheet(STYLE)
    app.setWindowIcon(app_icon())
    w = Window()
    w.show()
    return app, w


if __name__ == "__main__":
    app, window = main()
    if len(sys.argv) > 1:
        window.choose(os.path.abspath(sys.argv[1]))
    sys.exit(app.exec())
