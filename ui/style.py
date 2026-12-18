"""Look of the Macro Recorder panel: colour tokens, the style sheet, icons drawn
in code (no image files) and the 4-step progress bar."""

import html

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # older Houdini
    from PySide2 import QtCore, QtGui, QtWidgets

# colour tokens (dark, calm, one warm accent like Houdini's orange)
BG = "#222327"
SURFACE = "#2b2c31"
SURFACE_HI = "#34363c"
BORDER = "#3c3e45"
TEXT = "#e9e9ec"
MUTED = "#9a9ca6"
FAINT = "#6c6e78"
ACCENT = "#ff8a3d"
ACCENT_HI = "#ff9d5c"
ON_ACCENT = "#1c1c1f"
RED = "#ef5350"
GREEN = "#4cc38a"
AMBER = "#f2b84b"
CONSOLE = "#1a1b1e"

TONES = {None: MUTED, "rec": RED, "ok": GREEN, "warn": AMBER, "err": RED, "accent": ACCENT}

SHEET = """
#MacroPanel {{ background: {BG}; }}
#MacroPanel QLabel {{ color: {TEXT}; font-size: 13px; background: transparent; }}
#MacroPanel QLabel#title {{ font-size: 17px; font-weight: 600; }}
#MacroPanel QLabel#subtitle {{ color: {MUTED}; font-size: 12px; }}
#MacroPanel QLabel#section {{ color: {FAINT}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
#MacroPanel QLabel#hint {{ color: {MUTED}; font-size: 12px; }}
#MacroPanel QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}

#MacroPanel QPushButton {{
    color: {TEXT}; background: {SURFACE_HI}; border: 1px solid {BORDER};
    border-radius: 8px; padding: 0 14px; font-size: 13px; font-weight: 600; min-height: 40px;
}}
#MacroPanel QPushButton:hover {{ border-color: {FAINT}; }}
#MacroPanel QPushButton:pressed {{ background: {SURFACE}; }}
#MacroPanel QPushButton:disabled {{ color: {FAINT}; background: {SURFACE}; border-color: {SURFACE_HI}; }}
#MacroPanel QPushButton#run {{ background: {ACCENT}; color: {ON_ACCENT}; border: none; }}
#MacroPanel QPushButton#run:hover {{ background: {ACCENT_HI}; }}
#MacroPanel QPushButton#run:disabled {{ background: {SURFACE}; color: {FAINT}; border: 1px solid {SURFACE_HI}; }}
#MacroPanel QPushButton#record[live="true"] {{ background: {RED}; color: white; border: none; }}
#MacroPanel QPushButton#ghost {{
    background: transparent; border: none; color: {MUTED}; min-height: 26px; padding: 0 8px; font-weight: 500;
}}
#MacroPanel QPushButton#ghost:hover {{ color: {TEXT}; }}
#MacroPanel QPushButton#ghost:disabled {{ color: {FAINT}; background: transparent; }}

#MacroPanel QComboBox {{
    color: {TEXT}; background: {BG}; border: 1px solid {BORDER}; border-radius: 7px;
    padding: 0 10px; min-height: 32px; font-size: 13px;
}}
#MacroPanel QComboBox:disabled {{ color: {FAINT}; }}
#MacroPanel QComboBox::drop-down {{ border: none; width: 22px; }}
#MacroPanel QComboBox QAbstractItemView {{
    background: {SURFACE}; color: {TEXT}; selection-background-color: {SURFACE_HI}; border: 1px solid {BORDER};
}}

#MacroPanel QCheckBox {{ color: {TEXT}; font-size: 13px; spacing: 10px; }}
#MacroPanel QCheckBox:disabled {{ color: {FAINT}; }}
#MacroPanel QCheckBox::indicator {{
    width: 18px; height: 18px; border-radius: 5px; border: 1px solid {FAINT}; background: {BG};
}}
#MacroPanel QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

#MacroPanel QTreeWidget {{
    background: {BG}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 8px; padding: 4px 2px;
    font-size: 12px; outline: 0;
}}
#MacroPanel QTreeWidget[dropping="true"] {{ border: 1px dashed {ACCENT}; }}
#MacroPanel QTreeWidget:disabled {{ color: {FAINT}; }}
#MacroPanel QTreeWidget::item {{ min-height: 24px; border: none; }}
#MacroPanel QTreeWidget::item:selected {{ background: {SURFACE_HI}; color: {TEXT}; }}
#MacroPanel QTreeWidget::item:hover {{ background: {SURFACE}; }}
#MacroPanel QTreeWidget::indicator {{
    width: 14px; height: 14px; border-radius: 4px; border: 1px solid {FAINT}; background: {BG};
}}
#MacroPanel QTreeWidget::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
#MacroPanel QPushButton#seg {{
    min-height: 26px; padding: 0 12px; border-radius: 0; background: {BG}; color: {MUTED};
    font-size: 12px; font-weight: 600;
}}
#MacroPanel QPushButton#seg[pos="l"] {{ border-top-left-radius: 7px; border-bottom-left-radius: 7px; }}
#MacroPanel QPushButton#seg[pos="r"] {{
    border-top-right-radius: 7px; border-bottom-right-radius: 7px; border-left: none;
}}
#MacroPanel QPushButton#seg:checked {{ background: {SURFACE_HI}; color: {TEXT}; }}

#MacroPanel QPlainTextEdit {{
    background: {CONSOLE}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 10px;
    padding: 8px; font-family: Consolas, "DejaVu Sans Mono", Menlo, monospace; font-size: 12px;
    selection-background-color: {SURFACE_HI};
}}
""".format(**globals())


def pill_sheet(tone):
    c = TONES.get(tone, MUTED)
    return ("color: %s; background: %s; border: 1px solid %s; border-radius: 11px; "
            "padding: 2px 10px; font-size: 11px; font-weight: 700; letter-spacing: 1px;" % (c, SURFACE, c))


def chip_sheet(tone):
    c = TONES.get(tone, MUTED)
    return ("color: %s; background: %s; border: 1px solid %s; border-radius: 9px; "
            "padding: 3px 10px; font-size: 12px; font-weight: 600;" % (c, SURFACE, BORDER))


def _pixmap(draw, color, size=18):
    ratio = 2
    pm = QtGui.QPixmap(size * ratio, size * ratio)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(ratio, ratio)
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    draw(p, size)
    p.end()
    pm.setDevicePixelRatio(ratio)
    return pm


def _dot(p, s):
    p.drawEllipse(QtCore.QRectF(s * 0.22, s * 0.22, s * 0.56, s * 0.56))


def _square(p, s):
    p.drawRoundedRect(QtCore.QRectF(s * 0.26, s * 0.26, s * 0.48, s * 0.48), 2, 2)


def _play(p, s):
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(s * 0.3, s * 0.2), QtCore.QPointF(s * 0.3, s * 0.8),
                                   QtCore.QPointF(s * 0.82, s * 0.5)]))


SHAPES = {"record": _dot, "stop": _square, "run": _play}


def icon(kind, color, disabled=FAINT):
    ic = QtGui.QIcon()
    ic.addPixmap(_pixmap(SHAPES[kind], color), QtGui.QIcon.Normal)
    ic.addPixmap(_pixmap(SHAPES[kind], disabled), QtGui.QIcon.Disabled)
    return ic


def log_html(text):
    """One log line, coloured by what it says."""
    s = text.strip()
    color, weight = TEXT, 400
    if s.startswith("+ "):
        color = GREEN
    elif s.startswith("~ "):
        color = ACCENT
    elif s.startswith("= ") or s.startswith("Recording:") or s.startswith("Rule built") or s.startswith("Rule "):
        color = MUTED
    elif s.startswith("? ") or s.startswith("Not changed") or s.startswith("skipped") or s.startswith("No match"):
        color = AMBER
    elif s.startswith("No rule") or "failed" in s or s.startswith("Nothing was changed"):
        color = RED
    elif s.startswith("Changed") or s.startswith("Recorded") or s.startswith("Saved"):
        weight = 700
    return '<span style="color:%s; font-weight:%d; white-space:pre;">%s</span>' % (color, weight, html.escape(text))


class Steps(QtWidgets.QWidget):
    """Record > Edit one network > Stop > Run, with the current step lit."""

    LABELS = ("Record", "Edit one", "Stop", "Run")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current = 0
        self.tone = "accent"
        self.setMinimumHeight(48)

    def set_step(self, current, tone="accent"):
        """current: index of the step to do now (4 = all done)."""
        if (current, tone) != (self.current, self.tone):
            self.current, self.tone = current, tone
            self.update()

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        n = len(self.LABELS)
        w = self.width()
        r = 11
        xs = [r + 18 + i * (w - 2 * (r + 18)) / (n - 1) for i in range(n)]
        y = r + 3
        lit = QtGui.QColor(TONES.get(self.tone, ACCENT))
        for i in range(n - 1):
            done = i < self.current
            p.setPen(QtGui.QPen(QtGui.QColor(GREEN if done else BORDER), 2))
            p.drawLine(QtCore.QPointF(xs[i] + r + 4, y), QtCore.QPointF(xs[i + 1] - r - 4, y))
        font = p.font()
        for i, label in enumerate(self.LABELS):
            done, now = i < self.current, i == self.current
            rect = QtCore.QRectF(xs[i] - r, y - r, 2 * r, 2 * r)
            if done:
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(QtGui.QColor(GREEN))
                p.drawEllipse(rect)
                p.setPen(QtGui.QPen(QtGui.QColor(BG), 2.2, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
                p.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(xs[i] - 4.5, y + 0.5), QtCore.QPointF(xs[i] - 1, y + 4),
                                                QtCore.QPointF(xs[i] + 5, y - 3.5)]))
            else:
                p.setBrush(lit if now else QtGui.QColor(SURFACE))
                p.setPen(QtGui.QPen(lit if now else QtGui.QColor(BORDER), 1.5))
                p.drawEllipse(rect)
                font.setPixelSize(11)
                font.setBold(True)
                p.setFont(font)
                p.setPen(QtGui.QColor(ON_ACCENT if now else MUTED))
                p.drawText(rect, QtCore.Qt.AlignCenter, str(i + 1))
            font.setPixelSize(11)
            font.setBold(now)
            p.setFont(font)
            p.setPen(QtGui.QColor(TEXT if (now or done) else FAINT))
            p.drawText(QtCore.QRectF(xs[i] - 45, y + r + 3, 90, 16), QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop, label)
        p.end()
