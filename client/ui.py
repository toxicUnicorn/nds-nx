"""The pieces nds-nx's window is made of: the design's colours, texts, buttons, icons, rows and columns."""
import os

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

HERE = os.path.dirname(os.path.abspath(__file__))
BODY, SIDE, CARD, RAISED, LINE = "#2D2D2D", "#242424", "#363636", "#424242", "#5A5A5A"
TEXT, DIM, MINT, BLUE, WARN, BAD, DARK, GREEN = "#FFFFFF", "#A8A8A8", "#00FFC5", "#00C3E3", "#FFB060", "#FF7A7A", "#12141A", "#213531"
ICONS = {
    "game": "M6 3h12v18H6z M9 7h6v5H9z M9 16.5h.01 M12 16.5h.01 M15 16.5h.01",
    "console": "M2 9a3 3 0 0 1 3-3h14a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3H5a3 3 0 0 1-3-3z M7 10v4 M5 12h4 M16 11h.01 M18 13h.01",
    "setup": "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z",
    "usb": "M9 2v5 M15 2v5 M6 7h12v4a6 6 0 0 1-12 0z M12 17v5",
    "card": "M8 3h7l4 4v13a1 1 0 0 1-1 1H8a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M10 7v3 M13 7v3 M16 8v2",
    "ftp": "M2 9a15 15 0 0 1 20 0 M5 12.5a10 10 0 0 1 14 0 M8.5 16a5 5 0 0 1 7 0 M12 19.5h.01",
    "check": "M5 12.5l4.5 4.5L19 7.5", "arrow": "M5 12h13 M13 6l6 6-6 6", "down": "M6 9l6 6 6-6", "up": "M6 15l6-6 6 6",
    "info": "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18z M12 11v5 M12 8h.01", "cross": "M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18z M9 9l6 6 M15 9l-6 6",
    "alert": "M12 8v5 M12 16.5h.01 M10.3 3.9L2.4 17.6A2 2 0 0 0 4.1 20.6h15.8a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
    "stop": "M7 7h10v10H7z",
}
STYLE = f"""
* {{ font-family: 'Segoe UI'; font-size: 14px; color: {TEXT}; }}
QMainWindow, QWidget#page, QDialog {{ background: {BODY}; }}
QLabel {{ background: transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QPushButton {{ border-radius: 20px; min-height: 36px; padding: 0 18px; background: {RAISED}; border: 2px solid {LINE}; }}
QPushButton:hover {{ border-color: {BLUE}; }} QPushButton:focus {{ border-color: {TEXT}; }} QPushButton:disabled {{ color: #808080; }}
QPushButton#small {{ border-radius: 18px; min-height: 32px; font-size: 13px; }}
QPushButton#big {{ border-radius: 22px; min-height: 40px; font-size: 15px; padding: 0 22px; }}
QPushButton#main {{ background: {MINT}; border-color: {MINT}; color: {DARK}; border-radius: 22px; min-height: 40px; font-size: 15px; font-weight: 600; padding: 0 26px; }}
QPushButton#main:hover {{ background: #66FFDC; border-color: #66FFDC; }} QPushButton#main:focus {{ border-color: {TEXT}; }}
QPushButton#main:disabled {{ background: {RAISED}; border-color: {RAISED}; color: #808080; }}
QPushButton#link {{ background: transparent; border: 2px solid transparent; color: {BLUE}; padding: 0 12px; }}
QPushButton#link:hover {{ color: #5FE0F5; }} QPushButton#link:focus {{ border-color: {TEXT}; }}
QPushButton#nav {{ background: transparent; border: 3px solid transparent; border-radius: 10px; min-height: 42px; max-height: 42px; padding: 0 12px; text-align: left; font-size: 15px; color: {DIM}; }}
QPushButton#nav:hover {{ background: #2F2F2F; }} QPushButton#nav:focus {{ border-color: {LINE}; }}
QPushButton#nav:checked {{ background: {CARD}; border-color: {MINT}; color: {TEXT}; font-weight: 600; }}
QPushButton#lang {{ background: transparent; border: 1px solid transparent; border-radius: 8px; min-height: 24px; padding: 0 8px; font-size: 12px; color: {DIM}; }}
QPushButton#lang:hover {{ color: {TEXT}; }} QPushButton#lang:focus {{ border-color: {TEXT}; }} QPushButton#lang:checked {{ background: {CARD}; color: {TEXT}; }}
QLineEdit {{ background: {SIDE}; border: 1px solid {LINE}; border-radius: 8px; min-height: 38px; padding: 0 12px; font-size: 15px; selection-background-color: #00827A; }}
QLineEdit:focus {{ border: 2px solid {TEXT}; padding: 0 11px; }}
QPlainTextEdit {{ background: {SIDE}; border: none; border-radius: 10px; padding: 6px 10px; font-family: Consolas, 'Cascadia Mono'; font-size: 12px; color: {DIM}; selection-background-color: #00827A; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 3px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; height: 0; }}
QToolTip {{ background: {SIDE}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px; }}
"""


def load_fonts():
    for f in ("PixelifySans.ttf", "PressStart2P.ttf"):
        QFontDatabase.addApplicationFont(os.path.join(HERE, "fonts", f))


def text(s="", size=14, color=TEXT, bold=False, wrap=True, font=None, line=None, rich=False, select=False):
    w = QLabel()
    w.setTextFormat(Qt.RichText if rich else Qt.PlainText)
    w.setText(s)
    w.setWordWrap(wrap)
    w.setStyleSheet("font-size: %dpx; color: %s; font-weight: %d;%s" % (size, color, 600 if bold else 400, " font-family: '%s';" % font if font else ""))
    if select:
        w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    if line:
        w.setMinimumHeight(line)
    return w


def title(s, size=30):
    s = s.replace("К", "K")                    # the font draws the Cyrillic one with an accent: the Latin one looks right
    w = text(s, size, bold=True, font="Pixelify Sans", line=size * 6 // 5, wrap=False)
    w.setStyleSheet(w.styleSheet() + " font-weight: 700;")
    return w


def rich(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def span(s, color=BLUE):
    return "<span style='color:%s'>%s</span>" % (color, rich(str(s)))


class Elided(QLabel):
    """One line, cut with an ellipsis where the room ends."""
    def __init__(self, s="", size=14, color=TEXT, bold=False, font=None):
        super().__init__()
        self.full = s
        self.setStyleSheet("font-size: %dpx; color: %s; font-weight: %d;%s" % (size, color, 600 if bold else 400, " font-family: '%s';" % font if font else ""))
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumHeight(size * 4 // 3)

    def setText(self, s):
        self.full = s
        self.fit()

    def fit(self):
        super().setText(self.fontMetrics().elidedText(self.full, Qt.ElideRight, self.width()))
        self.setToolTip(self.full if self.text() != self.full else "")

    def resizeEvent(self, e):
        self.fit()


def button(s, do, kind="", glyph=None, color=TEXT, size=16, after=False):
    b = QPushButton(s, objectName=kind)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(lambda: do())
    if glyph:
        b.setIcon(icon(glyph, color, 2.4))
        b.setIconSize(QSize(size, size))
        if after:
            b.setLayoutDirection(Qt.RightToLeft)
    b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    return b


def svg(data, w, h):
    """An SVG as a picture for this screen."""
    r = QApplication.primaryScreen().devicePixelRatio()
    p = QPixmap(round(w * r), round(h * r))
    p.fill(Qt.transparent)
    q = QPainter(p)
    QSvgRenderer(QByteArray(data)).render(q, QRectF(0, 0, p.width(), p.height()))
    q.end()
    p.setDevicePixelRatio(r)
    return p


def pixmap(name, color=TEXT, size=20, width=2.0):
    fill = color if name == "stop" else "none"
    return svg(("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%s' stroke='%s' stroke-width='%s' "
                "stroke-linecap='round' stroke-linejoin='round'><path d='%s'/></svg>" % (fill, color, width, ICONS[name])).encode(), size, size)


def icon(name, color=TEXT, width=2.0):
    return QIcon(pixmap(name, color, 24, width))


def glyph(name, color=TEXT, size=20, width=2.0):
    w = QLabel()
    w.setPixmap(pixmap(name, color, size, width))
    w.setFixedSize(size, size)
    return w


def art(image, size):
    """A cartridge's 32x32 icon enlarged without blur."""
    w = QLabel()
    w.setFixedSize(size, size)
    if image is not None and not image.isNull():
        r = QApplication.primaryScreen().devicePixelRatio()
        p = QPixmap.fromImage(image.scaled(round(size * r), round(size * r), Qt.IgnoreAspectRatio, Qt.FastTransformation))
        p.setDevicePixelRatio(r)
        w.setPixmap(p)
    return w


def boxed(w, size, color=SIDE, radius=8):
    """Something in the middle of a rounded square."""
    f = QFrame(objectName="boxed")
    f.setFixedSize(size, size)
    f.setStyleSheet("QFrame#boxed { background: %s; border-radius: %dpx; }" % (color, radius))
    b = QHBoxLayout(f)
    b.setContentsMargins(0, 0, 0, 0)
    b.addWidget(w, 0, Qt.AlignCenter)
    return f


def fill(box, items):
    """Widgets, layouts; an int: that much space; None: all that is left; (item, stretch)."""
    for x in items:
        n = 0
        if isinstance(x, tuple):
            x, n = x
        if x is None:
            box.addStretch(1)
        elif isinstance(x, int):
            box.addSpacing(x)
        elif isinstance(x, QLayout):
            box.addLayout(x, n)
        else:
            box.addWidget(x, n)
    return box


def rows(*items, gap=0):
    b = QVBoxLayout()
    b.setContentsMargins(0, 0, 0, 0)
    b.setSpacing(gap)
    return fill(b, items)


def cols(*items, gap=12):
    b = QHBoxLayout()
    b.setContentsMargins(0, 0, 0, 0)
    b.setSpacing(gap)
    fill(b, items)
    for i in range(b.count()):
        w = b.itemAt(i).widget()
        if w is not None and w.sizePolicy().verticalPolicy() == QSizePolicy.Fixed:
            b.setAlignment(w, Qt.AlignVCenter)
    return b


def panel(box, pad=(24, 20, 24, 20), color=CARD, radius=14, border="none"):
    f = QFrame(objectName="panel")
    f.setStyleSheet("QFrame#panel { background: %s; border-radius: %dpx; border: %s; }" % (color, radius, border))
    f.setLayout(box)
    box.setContentsMargins(*pad)
    return f


def line():
    f = QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet("background: %s;" % LINE)
    return f


class Pill(QFrame):
    """A state in a word: a dot and the word."""
    def __init__(self, s="", kind=""):
        super().__init__(objectName="pill")
        self.setFixedHeight(28)
        self.dot, self.word = QLabel(), QLabel()
        self.dot.setFixedSize(8, 8)
        b = QHBoxLayout(self)
        b.setContentsMargins(12, 0, 12, 0)
        b.setSpacing(8)
        b.addWidget(self.dot)
        b.addWidget(self.word)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.show_as(s, kind)

    def show_as(self, s, kind=""):
        color, back = {"good": (MINT, GREEN), "bad": (BAD, "#4E3E3E"), "warn": (WARN, "#4A3E30")}.get(kind, (DIM, BODY))
        self.setStyleSheet("QFrame#pill { background: %s; border-radius: 14px; }" % back)
        self.dot.setStyleSheet("background: %s; border-radius: 4px;" % color)
        self.word.setStyleSheet("font-size: 13px; color: %s;" % color)
        self.word.setText(s)


class Bar(QWidget):
    """How far it is, from 0 to 1; None: it goes on, unknown how far."""
    def __init__(self):
        super().__init__()
        self.setFixedHeight(10)
        self.value, self.phase, self.timer = 0.0, 0.0, None

    def set(self, v):
        self.value = v
        if v is None and self.timer is None:
            self.timer = self.startTimer(33)
        elif v is not None and self.timer is not None:
            self.killTimer(self.timer)
            self.timer = None
        self.update()

    def timerEvent(self, e):
        self.phase = (self.phase + 0.012) % 1.3
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(SIDE))
        p.drawRoundedRect(self.rect(), 5, 5)
        p.setBrush(QColor(MINT))
        w = self.width()
        a, b = (max(0.0, self.phase - 0.3), min(1.0, self.phase)) if self.value is None else (0.0, self.value)
        if b > a:
            p.drawRoundedRect(QRectF(a * w, 0, max(10.0, (b - a) * w), 10), 5, 5)


class Choice(QAbstractButton):
    """A card that can be the chosen one."""
    def __init__(self, box, height, pad):
        super().__init__()
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(height)
        self.setLayout(box)
        box.setContentsMargins(*pad)
        for w in self.findChildren(QWidget):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)

    def sizeHint(self):
        return QSize(150, self.height())

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        edge = MINT if self.isChecked() else TEXT if self.hasFocus() else RAISED if self.underMouse() else CARD
        pen = p.pen()
        pen.setColor(QColor(edge))
        pen.setWidth(3)
        p.setPen(pen)
        p.setBrush(QColor(CARD))
        p.drawRoundedRect(r, 9, 9)

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()


class Ring(QWidget):
    """A radio button's mark, of the Choice it lies in."""
    def __init__(self, on):
        super().__init__()
        self.on = on
        self.setFixedSize(18, 18)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = p.pen()
        pen.setColor(QColor(MINT if self.on else DIM))
        pen.setWidth(2)
        p.setPen(pen)
        p.drawEllipse(1, 1, 16, 16)
        if self.on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(MINT))
            p.drawEllipse(5, 5, 8, 8)


class Check(QAbstractButton):
    """A checkbox with a line of explanation under its name."""
    def __init__(self, name, words, on, changed):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(on)
        self.setCursor(Qt.PointingHandCursor)
        box = cols(36, rows(text(name, bold=True, line=22, wrap=False), text(words, 13, DIM), gap=2), gap=0)
        self.setLayout(box)
        for w in self.findChildren(QWidget):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.toggled.connect(changed)

    def sizeHint(self):
        return self.layout().sizeHint()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = p.pen()
        pen.setWidth(2)
        pen.setColor(QColor(TEXT if self.hasFocus() else MINT if self.isChecked() else DIM))
        p.setPen(pen)
        p.setBrush(QColor(MINT if self.isChecked() else SIDE))
        p.drawRoundedRect(1, 1, 20, 20, 6, 6)
        if self.isChecked():
            p.drawPixmap(4, 4, pixmap("check", DARK, 14, 3.5))


class Drop(QFrame):
    """Where a file is dropped."""
    dropped = Signal(str)
    over = Signal(str)                          # a file above it; "": gone

    def __init__(self, box, hot=False):
        super().__init__(objectName="drop")
        self.setAcceptDrops(True)
        self.setLayout(box)
        self.hot(hot)

    def hot(self, on):
        self.setStyleSheet("QFrame#drop { border: %s; border-radius: 16px; background: %s; }"
                           % (("3px solid " + MINT, GREEN) if on else ("2px dashed " + LINE, SIDE)))

    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            e.acceptProposedAction()
            self.over.emit(os.path.normpath(urls[0].toLocalFile()))

    def dragLeaveEvent(self, e):
        self.over.emit("")

    def dropEvent(self, e):
        self.dropped.emit(os.path.normpath(e.mimeData().urls()[0].toLocalFile()))


def app_icon():
    """Two screens, one above the other."""
    return QIcon(svg(b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'><rect x='8' y='4' width='48' height='26' rx='6' fill='#00FFC5'/>"
                     b"<rect x='8' y='34' width='48' height='26' rx='6' fill='#00C3E3'/></svg>", 64, 64))


def raw_icon(rgba):
    return QImage(rgba, 32, 32, QImage.Format_RGBA8888).copy() if rgba else None
