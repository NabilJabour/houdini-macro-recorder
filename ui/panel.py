"""Macro Recorder panel: Record, Stop, Run. Opened by the Macro Recorder shelf tool.

    from ui import panel
    panel.show()

Record  takes a snapshot of the whole scene (/obj, /stage, /mat, /out...).
Stop    takes the second snapshot and writes $HIP/macro_recordings/<time>.json.
Run     turns the chosen macro (the last recording, or a saved one) into a rule
        (cached next to the recording as <time>.rule.json), finds every network
        where it fits and applies it to every match in one undo step. Ambiguous
        networks are listed, not edited.
Targets the nodes the user drops in (GEOs, objects, subnets, nodes in a network):
        Run changes only those.
Save    keeps the last recording under a name in the macro library
        ($MACRO_RECORDER_LIBRARY, default $HOUDINI_USER_PREF_DIR/macro_recorder/
        library), for any scene and any later session.

The functions record(), stop(), run() and latest_recording() work without the
UI (hython), which is how tests/test_panel.py drives them.
"""

import datetime
import glob
import json
import os
import re
import shutil
import sys

import hou

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PKG not in sys.path:
    sys.path.insert(0, PKG)

from recorder import session  # noqa: E402
from rule import generalize, matcher, apply, mirror, targets as picked  # noqa: E402

RULE_SUFFIX = ".rule.json"


# ----------------------------------------------------------------- logic (no UI)

def recordings_dir():
    return session.default_out_dir()


def latest_recording():
    files = [f for f in glob.glob(os.path.join(recordings_dir(), "*.json"))
             if not f.endswith(RULE_SUFFIX) and not os.path.basename(f).startswith(".")]
    return max(files, key=os.path.getmtime) if files else None


def rule_path(recording, relative=False):
    """Cached rule next to the recording; the relative version has its own file."""
    return os.path.splitext(recording)[0] + (".relative" if relative else "") + RULE_SUFFIX


def run_mark(recording):
    """userData key set on each network a relative Run changed (undone with it),
    so a second Run does not add the change twice."""
    return "macro_recorder_" + os.path.splitext(os.path.basename(recording))[0]


def is_relative(rule):
    return any(a["action"] == "set_parm" and a.get("mode") == "add" for a in rule["actions"])


RECORD_ROOT = "/"  # the whole scene: SOP, LOP, DOP, COP, VOP networks and /obj itself


def record():
    return session.start(RECORD_ROOT)


# ----------------------------------------------------------------- macro library

def library_dir():
    """Folder of saved macros: $MACRO_RECORDER_LIBRARY (e.g. a studio share), else
    $HOUDINI_USER_PREF_DIR/macro_recorder/library."""
    d = os.environ.get("MACRO_RECORDER_LIBRARY")
    if not d:
        d = os.path.join(hou.text.expandString("$HOUDINI_USER_PREF_DIR"), "macro_recorder", "library")
    return os.path.normpath(d)


_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def macro_file(name):
    clean = _BAD_NAME.sub("_", (name or "").strip()).strip(" .")
    if not clean:
        raise ValueError("give the macro a name")
    return os.path.join(library_dir(), clean + ".json")


def list_macros():
    """Saved macros, sorted by name: [(name, path)]."""
    d = library_dir()
    files = [f for f in glob.glob(os.path.join(d, "*.json")) if not f.endswith(RULE_SUFFIX)]
    return sorted(((os.path.splitext(os.path.basename(f))[0], f) for f in files), key=lambda t: t[0].lower())


def save_macro(recording, name, overwrite=False):
    """Copy a recording (and its cached rules) into the library as `name`.
    Returns the new path. Raises FileExistsError unless overwrite."""
    dst = macro_file(name)
    if os.path.exists(dst) and not overwrite:
        raise FileExistsError("a macro called %r already exists" % os.path.splitext(os.path.basename(dst))[0])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(recording, encoding="utf-8") as fh:
        data = json.load(fh)
    data["macro"] = {"name": os.path.splitext(os.path.basename(dst))[0],
                     "saved": datetime.datetime.now().isoformat(timespec="seconds"),
                     "recording": os.path.basename(recording)}
    with open(dst, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=1, sort_keys=True, ensure_ascii=False)
    for relative in (False, True):
        for old in glob.glob(rule_path(dst, relative)):
            os.remove(old)  # an overwritten macro must not keep the old rule
        if os.path.exists(rule_path(recording, relative)):
            shutil.copy(rule_path(recording, relative), rule_path(dst, relative))
    return dst


def delete_macro(path):
    """Remove a saved macro and its cached rules."""
    if os.path.normcase(os.path.dirname(os.path.abspath(path))) != os.path.normcase(library_dir()):
        raise ValueError("%s is not in the macro library" % path)
    for f in (path, rule_path(path, False), rule_path(path, True)):
        if os.path.exists(f):
            os.remove(f)


def stop():
    """Returns (recording path, list of operation lines)."""
    path = session.stop()
    return path, describe_recording(path)


def describe_recording(path):
    with open(path, encoding="utf-8") as fh:
        diff = json.load(fh)["diff"]
    lines = []
    for op in diff.get("operations", []):
        kind = op["op"]
        name = lambda p: (p or "?").rsplit("/", 1)[-1]  # noqa: E731
        if kind == "create_node":
            lines.append("created %s (%s)" % (name(op["node"]), op["type"]))
        elif kind == "delete_node":
            lines.append("deleted %s (%s)" % (name(op["node"]), op["type"]))
        elif kind == "set_parm":
            if op.get("revert_to_default"):
                lines.append("reverted %s.%s to its default" % (name(op["node"]), op["parm"]))
            elif "expression" in op:
                lines.append("set %s.%s = `%s`" % (name(op["node"]), op["parm"], op["expression"]))
            else:
                lines.append("set %s.%s = %s" % (name(op["node"]), op["parm"], op.get("token", op.get("value"))))
        elif kind == "set_flag":
            lines.append("%s: %s flag %s" % (name(op["node"]), op["flag"], "on" if op["value"] else "off"))
        elif kind == "connect":
            lines.append("connected %s -> %s input %d" % (name(op["from"]), name(op["to"]), op["to_input"]))
        elif kind == "disconnect":
            lines.append("disconnected input %d of %s" % (op.get("to_input", 0), name(op.get("to") or op.get("node"))))
        elif kind == "rename":
            lines.append("renamed %s -> %s" % (name(op.get("old")), name(op.get("node"))))
        else:
            lines.append(kind)
    return lines


def get_rule(recording, log=print, relative=False):
    """Cached rule for a recording, or a new one built from it. Returns
    (rule, cached). Raises generalize.NoRule when no valid rule can be built."""
    cache = rule_path(recording, relative)
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as fh:
            cached = json.load(fh)
        if "place" in cached.get("match", {}):  # older caches are rebuilt (milliseconds)
            return cached, True
    rule, info = generalize.generalize(recording, relative=relative)
    log("  Rule built from the recording (%s s)." % info["seconds"])
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(rule, fh, indent=1)
    return rule, False


def _same_file(a, b):
    return bool(a) and bool(b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def touched_nodes(recording):
    """Paths of the nodes the recording edited by hand (as they are after the
    edit), when this is the scene it was recorded in; else an empty set (a saved
    macro run in another scene touches every match)."""
    with open(recording, encoding="utf-8") as fh:
        data = json.load(fh)
    if not _same_file(data.get("hip"), hou.hipFile.path()):
        return set()
    out = set()
    for o in data["diff"].get("operations", []):
        for k in ("node", "from", "to"):
            if isinstance(o.get(k), str):
                out.add(o[k])
    return out


def recorded_networks(recording):
    """Paths of the networks the recording edited."""
    with open(recording, encoding="utf-8") as fh:
        ops = json.load(fh)["diff"].get("operations", [])
    out = set()
    for o in ops:
        p = (o.get("context") or {}).get("parent") or o.get("parent")
        if not p:
            node = o.get("node") or o.get("to")
            p = node.rsplit("/", 1)[0] if node else None
        if p:
            out.add(p)
    return out


def get_picker(recording, relative=False, log=lambda *_: None):
    """(picker, rule or None, cached): how the picked nodes of a Run are read
    (rule/targets.py). Raises generalize.NoRule when neither a rule nor a replay
    of the recording is possible."""
    with open(recording, encoding="utf-8") as fh:
        data = json.load(fh)
    if not data["diff"].get("operations"):
        raise ValueError("the recording is empty: nothing was changed between Record and Stop")
    rule, cached, why = None, False, ""
    try:
        rule, cached = get_rule(recording, log=log, relative=relative)
    except Exception as e:  # not a pattern inside one network: replayed node by node instead
        why = str(e.args[0] if e.args else e)
    try:
        return picked.Picker(data, rule, why, relative, run_mark(recording)), rule, cached
    except mirror.Unsupported as e:
        raise generalize.NoRule(e.args[0])


def preview(recording=None, relative=False, targets=None):
    """What a Run would do, without changing the scene: the matcher result
    (see rule/matcher.match_scene), or None when there is no recording.
    Raises generalize.NoRule like run()."""
    recording = recording or latest_recording()
    if not recording:
        return None
    if targets is not None:
        picker, rule, _ = get_picker(recording, relative)
        mark = run_mark(recording) if rule and is_relative(rule) else None
        return picked.match(picker, targets, touched_nodes(recording), mark)
    rule, _ = get_rule(recording, log=lambda *_: None, relative=relative)
    mark = run_mark(recording) if is_relative(rule) else None
    return matcher.match_scene(rule, skip_nodes=touched_nodes(recording), mark=mark)


def run(recording=None, log=print, relative=False, targets=None):
    """Generalise (or reuse) the rule for `recording` (default: the latest) and
    apply it to every exact match. Returns a summary dict.

    relative: numbers changed on existing nodes are added as a difference
    (ty 0 -> 0.5 adds 0.5 to every target's ty) instead of copied.
    targets:  None (auto: every network of the scene), or the paths of the
              nodes the user picked: networks, nodes in them, objects, subnets
              (see rule/targets.py)."""
    recording = recording or latest_recording()
    if not recording:
        raise RuntimeError("No recording yet: press Record, edit one network, press Stop.")
    log("Recording: %s" % os.path.basename(recording))
    picker = None
    if targets is None:
        rule, cached = get_rule(recording, log=log, relative=relative)
    else:
        picker, rule, cached = get_picker(recording, relative, log)
    if picker is None or picker.use_rule:
        log("Rule %s%s: %s" % (rule["name"], " (cached)" if cached else "", rule["description"]))
    # the nodes the user edited by hand already have the edit (other matches in that network still get it);
    # a relative rule marks what it changed, so a second Run does not add the change twice
    edited = touched_nodes(recording)
    mark = run_mark(recording) if rule and is_relative(rule) else None
    if picker is None:
        res = matcher.match_scene(rule, skip_nodes=edited, mark=mark)
    else:
        res = picked.match(picker, targets, edited, mark)
        log("Targets: %d." % len(targets))
    for p in res["not_networks"]:
        log("  skipped %s: not in the scene" % p)
    for p in res["loose"]:
        log("  ~ %s: no %s here, added after its output node" % (p, rule["match"]["roles"][0]["node_type"]))
    for p in res["place"]:
        log("  ~ %s: built differently (no %s), edited at the same place" % (p, rule["match"]["roles"][0]["node_type"]))
    for r in res["containers"]:
        for note in r.get("notes") or []:
            log("  = %s: %s" % (r["container"], note))
    if picker is None:
        report = apply.apply_rule(rule, res[matcher.EXACT], mark=mark, skip_nodes=edited)
    else:
        report = _apply_picked(picker, res, mark, edited)
    if report["applied"]:
        log("Changed %d target(s) in one undo step (Ctrl+Z undoes all of them)." % len(report["applied"]))
    else:
        log("Nothing to change.")
    for path, lines in report["applied"].items():
        n = len({l.split("]", 1)[0] for l in lines if l.startswith("[")})
        log("  + %s%s" % (path, " (%d matches)" % n if n > 1 else ""))
    for path, reason in report["skipped"].items():
        log("  skipped %s: %s" % (path, reason))
    amb = [r for r in res["containers"] if r["status"] == matcher.AMBIGUOUS]
    if amb:
        log("Not changed, ambiguous (%d):" % len(amb))
        for r in amb:
            log("  ? %s: %s" % (r["container"], "; ".join(r["reasons"])))
    by_hand = recorded_networks(recording) if edited else set()
    no_match = [r["container"] for r in res["containers"] if r["status"] == matcher.NO_MATCH and not r.get("notes")]
    for path in sorted(p for p in no_match if p in by_hand):
        log("  = %s: edited by hand (already has it)" % path)
    others = [p for p in no_match if p not in by_hand]
    if others:
        log("No match: %d." % len(others))
        if targets is not None:
            for r in res["containers"]:
                if r["container"] in others:
                    log("  - %s: %s" % (r["container"], "; ".join(r["reasons"])))
    return {"rule": rule, "cached": cached, "result": res, "report": report, "relative": relative and (rule is None or is_relative(rule)),
            "loose": [p for p in res["loose"] if p in report["applied"]],
            "place": [p for p in res["place"] if p in report["applied"]],
            "by_hand": sorted([p for p in no_match if p in by_hand] +
                              [r["container"] for r in res["containers"] if r.get("hand")]), "no_match": others,
            "ambiguous": [r["container"] for r in amb] + sorted(report["skipped"])}


def _apply_picked(picker, res, mark, edited):
    """Apply to the picked targets that fit, rules and replays in one undo group."""
    report = {"applied": {}, "skipped": {}}
    fits = [r for r in res["containers"] if r["status"] == matcher.EXACT]
    changed = set()  # a subnet and an object in it can both be dropped: that object is changed once
    with hou.undos.group(apply.UNDO_LABEL % res["rule"]):
        for r in fits:
            job, path = r["job"], r["container"]
            if job["engine"] == "rule":
                one = apply.apply_rule(picker.rule, [path], mark=mark, skip_nodes=edited, forced=not job["node"],
                                       nodes={path: job["container"]} if job["node"] else None)
                report["applied"].update(one["applied"])
                report["skipped"].update(one["skipped"])
                continue
            node = hou.node(path)
            # planned again: an earlier target may have changed what this one is made of
            plan = picker.macro.plan(job["unit"], node) if node is not None else None
            if plan is None or plan.problems or plan.done:
                report["skipped"][path] = "; ".join(plan.problems) or plan.done if plan else "no longer in the scene"
                continue
            nodes = picker.macro.edited(plan)
            if nodes and nodes <= changed:
                report["skipped"][path] = "already changed through another target"
                continue
            changed |= nodes
            report["applied"][path] = picker.macro.apply(plan)
    return report


# ----------------------------------------------------------------- UI

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:  # older Houdini
    try:
        from PySide2 import QtCore, QtGui, QtWidgets
    except ImportError:  # no Qt (should not happen, hython ships PySide6)
        QtCore = QtGui = QtWidgets = None

if QtWidgets is not None:
    from ui import style  # noqa: E402


NODE_MIME = "application/sidefx-houdini-node.path"  # hou.qt.mimeType.nodePath (no hou.qt in hython)


def dropped_paths(mime):
    """Node paths in a drag from Houdini (Network Editor, Tree View) or plain text."""
    raw = ""
    fmt = getattr(getattr(getattr(hou, "qt", None), "mimeType", None), "nodePath", NODE_MIME)
    if mime.hasFormat(fmt):
        raw = bytes(mime.data(fmt)).decode("utf-8", "ignore")
    elif mime.hasText():
        raw = mime.text()
    return [p for p in re.split(r"[\s,]+", raw) if p.startswith("/")]


if QtWidgets is not None:
    class TargetTree(QtWidgets.QTreeWidget):
        """The networks the user dropped (one row each, x removes it); an empty
        drop zone until then. Accepts nodes dragged from Houdini."""
        dropped = QtCore.Signal(list)
        removed = QtCore.Signal(str)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setColumnCount(3)
            self.setHeaderHidden(True)
            self.setAcceptDrops(True)
            self.setDropIndicatorShown(False)
            self.setIndentation(0)
            self.setRootIsDecorated(False)
            self.setUniformRowHeights(True)
            self.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
            self.setFocusPolicy(QtCore.Qt.NoFocus)
            self.setMouseTracking(True)
            head = self.header()
            head.setStretchLastSection(False)
            head.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
            head.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
            head.setSectionResizeMode(2, QtWidgets.QHeaderView.Fixed)
            head.resizeSection(2, 26)
            self.itemClicked.connect(self._clicked)
            self._set_prop("empty", True)

        def _set_prop(self, name, on):
            if self.property(name) != on:
                self.setProperty(name, on)
                self.style().unpolish(self)
                self.style().polish(self)

        def set_rows(self, rows):
            """rows: [(path, status text, colour, tooltip)]."""
            self.clear()
            for path, text, colour, tip in rows:
                it = QtWidgets.QTreeWidgetItem([path.rsplit("/", 1)[-1], text, "\u00d7"])
                it.setData(0, QtCore.Qt.UserRole, path)
                it.setToolTip(0, path)
                it.setToolTip(1, tip or text)
                it.setToolTip(2, "Remove %s from the targets" % path)
                it.setForeground(1, QtGui.QBrush(QtGui.QColor(colour)))
                it.setForeground(2, QtGui.QBrush(QtGui.QColor(style.FAINT)))
                it.setTextAlignment(2, QtCore.Qt.AlignCenter)
                it.setFlags(QtCore.Qt.ItemIsEnabled)
                self.addTopLevelItem(it)
            self._set_prop("empty", not rows)
            self.viewport().update()

        def paths(self):
            return [self.topLevelItem(i).data(0, QtCore.Qt.UserRole) for i in range(self.topLevelItemCount())]

        def _clicked(self, item, column):
            if column == 2:
                self.removed.emit(item.data(0, QtCore.Qt.UserRole))

        def mouseMoveEvent(self, event):
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            on_x = self.columnAt(pos.x()) == 2 and self.itemAt(pos) is not None
            self.viewport().setCursor(QtCore.Qt.PointingHandCursor if on_x else QtCore.Qt.ArrowCursor)
            super().mouseMoveEvent(event)

        def paintEvent(self, event):
            super().paintEvent(event)
            if self.topLevelItemCount():
                return
            p = QtGui.QPainter(self.viewport())
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            r = self.viewport().rect()
            on = self.isEnabled()
            hot = bool(self.property("dropping"))
            font = p.font()
            font.setPixelSize(13)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QtGui.QColor(style.ACCENT if hot else (style.TEXT if on else style.FAINT)))
            p.drawText(QtCore.QRectF(r.x(), r.center().y() - 22, r.width(), 20), QtCore.Qt.AlignCenter,
                       "Drop what to change here" if on else "Targets")
            font.setPixelSize(11)
            font.setBold(False)
            p.setFont(font)
            p.setPen(QtGui.QColor(style.MUTED if on else style.FAINT))
            p.drawText(QtCore.QRectF(r.x(), r.center().y() + 2, r.width(), 18), QtCore.Qt.AlignCenter,
                       "drag GEOs, subnets, objects or nodes from the Network Editor" if on else "after Stop, drop the targets here")
            p.end()

        def dragEnterEvent(self, event):
            if dropped_paths(event.mimeData()):
                self._set_prop("dropping", True)
                self.viewport().update()
                event.acceptProposedAction()
            else:
                event.ignore()

        def dragMoveEvent(self, event):
            event.acceptProposedAction()

        def dragLeaveEvent(self, event):
            self._set_prop("dropping", False)
            self.viewport().update()

        def dropEvent(self, event):
            self._set_prop("dropping", False)
            paths = dropped_paths(event.mimeData())
            if paths:
                event.acceptProposedAction()
                self.dropped.emit(paths)


class MacroPanel(QtWidgets.QWidget if QtWidgets else object):
    def __init__(self, parent=None, floating=True):
        """floating: a tool window over Houdini (shelf tool); False when docked in a
        Python Panel pane tab (python_panels/macro_recorder.pypanel)."""
        super().__init__(parent)
        self.setObjectName("MacroPanel")
        self.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        self.setWindowTitle("Macro Recorder")
        if floating:
            self.setWindowFlags(self.windowFlags() | QtCore.Qt.Tool)
        self.setStyleSheet(style.SHEET)
        if floating:
            self.resize(460, 660)
        self.busy = False
        self.outcome = None  # (pill text, tone) of the last Run, until the next Record or macro change

        # header: title, one line of what it does, state pill
        title = QtWidgets.QLabel("Macro Recorder")
        title.setObjectName("title")
        subtitle = QtWidgets.QLabel("Do an edit once by hand, repeat it on every similar network.")
        subtitle.setObjectName("subtitle")
        self.pill = QtWidgets.QLabel()
        self.pill.setAlignment(QtCore.Qt.AlignCenter)
        self._blink = QtCore.QTimer(self)
        self._blink.setInterval(700)
        self._blink.timeout.connect(self._pulse)
        self._blink_on = True

        self.steps = style.Steps()

        # main actions
        self.record_btn = QtWidgets.QPushButton("Record")
        self.record_btn.setObjectName("record")
        self.record_btn.setIcon(style.icon("record", style.RED))
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.stop_btn.setObjectName("stop")
        self.stop_btn.setIcon(style.icon("stop", style.TEXT))
        self.run_btn = QtWidgets.QPushButton("Run")
        self.run_btn.setObjectName("run")
        self.run_btn.setIcon(style.icon("run", style.ON_ACCENT))
        self.run_btn.setToolTip("Repeat the chosen macro on the networks in Targets (one undo step).")
        self.cancel_btn = QtWidgets.QPushButton("Cancel recording")
        self.cancel_btn.setObjectName("ghost")
        self.cancel_btn.setToolTip("Drop the recording in progress (your edits in the scene stay).")
        for b in (self.record_btn, self.stop_btn, self.run_btn):
            b.setIconSize(QtCore.QSize(16, 16))
            b.setCursor(QtCore.Qt.PointingHandCursor)
        self.record_btn.clicked.connect(self.on_record)
        self.stop_btn.clicked.connect(self.on_stop)
        self.run_btn.clicked.connect(self.on_run)
        self.cancel_btn.clicked.connect(self.on_cancel)

        # macro card: what Run repeats, and how
        self.macro_box = QtWidgets.QComboBox()
        self.macro_box.setToolTip("What Run repeats: the last recording, or a macro you saved (any scene).")
        self.save_btn = QtWidgets.QPushButton("Save\u2026")
        self.save_btn.setObjectName("ghost")
        self.save_btn.setToolTip("Keep the last recording as a named macro in the library:\n%s" % library_dir())
        self.delete_btn = QtWidgets.QPushButton("Delete")
        self.delete_btn.setObjectName("ghost")
        self.delete_btn.setToolTip("Remove the chosen saved macro from the library.")
        self.save_btn.clicked.connect(self.on_save)
        self.delete_btn.clicked.connect(self.on_delete)
        self.macro_box.currentIndexChanged.connect(self._macro_changed)

        self.relative_box = QtWidgets.QCheckBox("Relative numbers")
        self.relative_box.setToolTip(
            "On: a number you changed on an existing node is added to each network's own value "
            "(ty + 0.5, ry + 90).\nOff: every network gets the exact value you typed.\n"
            "Menus, toggles, text, expressions and new nodes always copy the value.")
        rel_hint = QtWidgets.QLabel("Add the change to each network's own value: ty 0 \u2192 0.5 adds 0.5.")
        rel_hint.setObjectName("hint")
        rel_hint.setWordWrap(True)

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.chips = [QtWidgets.QLabel() for _ in range(4)]
        self.log_box = QtWidgets.QPlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("What was recorded and what each Run changed shows up here.")
        clear_btn = QtWidgets.QPushButton("Clear")
        clear_btn.setObjectName("ghost")
        clear_btn.clicked.connect(self.log_box.clear)

        # layout
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)
        head = QtWidgets.QHBoxLayout()
        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(title)
        titles.addWidget(subtitle)
        head.addLayout(titles, 1)
        head.addWidget(self.pill, 0, QtCore.Qt.AlignTop)
        lay.addLayout(head)
        lay.addWidget(self.steps)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.record_btn, 1)
        row.addWidget(self.stop_btn, 1)
        row.addWidget(self.run_btn, 1)
        lay.addLayout(row)
        cancel_row = QtWidgets.QHBoxLayout()
        cancel_row.addWidget(self.status, 1)
        cancel_row.addWidget(self.cancel_btn, 0, QtCore.Qt.AlignTop)
        lay.addLayout(cancel_row)

        card = QtWidgets.QFrame()
        card.setObjectName("card")
        c = QtWidgets.QVBoxLayout(card)
        c.setContentsMargins(14, 12, 14, 14)
        c.setSpacing(8)
        card_head = QtWidgets.QHBoxLayout()
        sec = QtWidgets.QLabel("MACRO")
        sec.setObjectName("section")
        card_head.addWidget(sec, 1)
        card_head.addWidget(self.save_btn)
        card_head.addWidget(self.delete_btn)
        c.addLayout(card_head)
        c.addWidget(self.macro_box)
        c.addSpacing(4)
        c.addWidget(self.relative_box)
        rel = QtWidgets.QHBoxLayout()
        rel.setContentsMargins(28, 0, 0, 0)
        rel.addWidget(rel_hint)
        c.addLayout(rel)
        lay.addWidget(card)

        # targets card: the networks the user drops here are the only ones Run changes
        self._targets = []  # dropped network paths, in order
        self.done = {}  # recording -> networks its Runs changed (this session), for the Targets status
        self.reload_btn = QtWidgets.QPushButton("↻")
        self.reload_btn.setObjectName("ghost")
        self.reload_btn.setToolTip("Check the targets again (what each one would get).")
        self.reload_btn.clicked.connect(self.refresh_targets)
        self.tree = TargetTree()
        self.tree.setMinimumHeight(120)
        self.tree.setMaximumHeight(240)
        self.tree.dropped.connect(self.add_targets)
        self.tree.removed.connect(self.remove_target)
        self.target_hint = QtWidgets.QLabel()
        self.target_hint.setObjectName("hint")
        self.target_hint.setWordWrap(True)
        self.add_sel_btn = QtWidgets.QPushButton("Add selected")
        self.add_sel_btn.setObjectName("ghost")
        self.add_sel_btn.setToolTip("Add the nodes selected in Houdini.")
        self.add_sel_btn.clicked.connect(lambda: self.add_targets([n.path() for n in hou.selectedNodes()]))
        self.clear_pick_btn = QtWidgets.QPushButton("Clear")
        self.clear_pick_btn.setObjectName("ghost")
        self.clear_pick_btn.setToolTip("Empty the targets.")
        self.clear_pick_btn.clicked.connect(self.clear_targets)
        keep = self.clear_pick_btn.sizePolicy()
        keep.setRetainSizeWhenHidden(True)  # Add selected stays put when Clear shows up
        self.clear_pick_btn.setSizePolicy(keep)

        tcard = QtWidgets.QFrame()
        tcard.setObjectName("card")
        t = QtWidgets.QVBoxLayout(tcard)
        t.setContentsMargins(14, 12, 14, 10)
        t.setSpacing(8)
        thead = QtWidgets.QHBoxLayout()
        thead.setSpacing(0)
        sec = QtWidgets.QLabel("TARGETS")
        sec.setObjectName("section")
        thead.addWidget(sec, 1)
        thead.addWidget(self.reload_btn)
        t.addLayout(thead)
        t.addWidget(self.tree)
        tfoot = QtWidgets.QHBoxLayout()
        tfoot.addWidget(self.target_hint, 1)
        tfoot.addWidget(self.add_sel_btn, 0, QtCore.Qt.AlignTop)
        tfoot.addWidget(self.clear_pick_btn, 0, QtCore.Qt.AlignTop)
        t.addLayout(tfoot)
        lay.addWidget(tcard)

        chips = QtWidgets.QHBoxLayout()
        chips.setSpacing(6)
        for ch in self.chips:
            ch.hide()
            chips.addWidget(ch)
        chips.addStretch(1)
        lay.addLayout(chips)

        log_head = QtWidgets.QHBoxLayout()
        sec = QtWidgets.QLabel("ACTIVITY")
        sec.setObjectName("section")
        log_head.addWidget(sec, 1)
        log_head.addWidget(clear_btn)
        lay.addLayout(log_head)
        lay.addWidget(self.log_box, 1)

        self.relative_box.toggled.connect(lambda _on: self.refresh_targets())
        self.fill_macros()
        self.refresh()
        self.refresh_targets()

    # -- targets
    STATUS = {"match": ("fits", "ok"), "loose": ("fits, after its output", "accent"),
              "place": ("same place (built differently)", "accent"),
              "ambiguous": ("ambiguous", "warn"), "hand": ("edited by hand", None), "has": ("has it already", None),
              "done": ("changed by Run", "ok"), "none": ("won't fit", "warn"), "gone": ("not in the scene", "faint"),
              "wait": ("", None)}

    def targets(self):
        """The dropped network paths, in the order they were added."""
        return list(self._targets)

    def add_targets(self, paths):
        """Add the networks of these nodes (dropped, or selected in Houdini)."""
        if not paths:
            self.log("Select nodes or networks in Houdini first, then press Add selected.")
            return
        added, picker, rec = [], None, self.selected_recording()
        try:
            picker = get_picker(rec, self.relative_box.isChecked())[0] if rec else None
        except Exception:
            pass  # no way to repeat this macro: Run says why
        natural = lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p)]  # noqa: E731
        for p in sorted(paths, key=natural):  # Houdini drags the selection in its own order: geo2 before geo10
            c = picker.stands_for(hou.node(p)) if picker else None if mirror.is_manager(p) else hou.node(p)
            if c is None:
                self.log("  %s is not something this macro can edit; drop the nodes to change." % p)
            elif c.path() not in self._targets:
                self._targets.append(c.path())
                added.append(c.path())
        self.refresh_targets()
        if added:
            self.log("Targets: added %s." % ", ".join(added))
        self.refresh()

    def remove_target(self, path):
        if path in self._targets:
            self._targets.remove(path)
        self.refresh_targets()
        self.refresh()

    def clear_targets(self):
        self._targets = []
        self.refresh_targets()
        self.refresh()

    def _status(self, r, by_hand, rec):
        if r is None:
            return "wait"
        if r["status"] == matcher.EXACT:
            return "loose" if r.get("loose") else "place" if r.get("place") else "match"
        if r["status"] == matcher.AMBIGUOUS:
            return "ambiguous"
        if r.get("hand") or r["container"] in by_hand:
            return "hand"
        if r["container"] in self.done.get(rec, ()):
            return "done"
        return "has" if r.get("notes") else "none"

    def refresh_targets(self):
        """One row per dropped network, with what a Run would do there."""
        self._targets = [p for p in self._targets if hou.node(p) is not None]
        rec = None if session.is_recording() else self.selected_recording()
        res, err = None, None
        if rec and self._targets:
            try:
                res = preview(rec, relative=self.relative_box.isChecked(), targets=self._targets)
            except Exception as e:  # NoRule, or an empty recording
                err = e.args[0] if e.args else str(e)
        results = res["targets"] if res else {}
        by_hand = recorded_networks(rec) if rec and res and touched_nodes(rec) else set()
        rows = []
        for path in self._targets:
            found = results.get(path) or [None]
            r = next((x for x in found if x and x["status"] == matcher.EXACT), found[0])
            st = self._status(r, by_hand, rec)
            text, tone = self.STATUS[st]
            if len(found) > 1:
                n_fit = sum(1 for x in found if x["status"] == matcher.EXACT)
                text = "%d inside fit" % n_fit if n_fit else text
            tip = "; ".join(r.get("reasons") or []) if r and st in ("none", "ambiguous") else \
                "; ".join(r.get("notes") or []) if r and st == "has" else ""
            rows.append((path, text, style.FAINT if tone == "faint" else style.TONES.get(tone, style.MUTED), tip))
        self.tree.set_rows(rows)
        n = len(self._targets)
        fit = sum(1 for rs in results.values() if any(r["status"] == matcher.EXACT for r in rs))
        ran = self.done.get(rec, ())
        is_done = lambda p: any(r["container"] in ran for r in results.get(p, []))  # noqa: E731
        if session.is_recording():
            hint = "Recording… after Stop, drop here what to change."
        elif not rec:
            hint = "Record an edit first, then drop here what to change."
        elif err:
            hint = "This macro cannot be repeated yet (see the log when you Run)."
        elif not n:
            hint = "Select nodes in the Network Editor and drag them here, or press Add selected."
        else:
            changed = sum(1 for p in self._targets if is_done(p))
            if changed and not fit:
                hint = "Run changed %d of these %d target(s); nothing left to change." % (changed, n)
            else:
                hint = "Run changes %d of these %d target(s)." % (fit, n)
        self.target_hint.setText(hint)
        self.clear_pick_btn.setVisible(bool(n))

    # -- macro list
    LAST = "Last recording"

    def fill_macros(self, select=None):
        """Last recording first, then the saved macros. select: a path to show."""
        self.macro_box.blockSignals(True)
        self.macro_box.clear()
        self.macro_box.addItem(self.LAST, None)
        for name, path in list_macros():
            self.macro_box.addItem(name, path)
        idx = self.macro_box.findData(select) if select else 0
        self.macro_box.setCurrentIndex(max(idx, 0))
        self.macro_box.blockSignals(False)

    def selected_recording(self):
        return self.macro_box.currentData() or latest_recording()

    def _macro_changed(self, _index):
        self.outcome = None
        self.show_chips(None)
        self.refresh()
        self.refresh_targets()

    def on_save(self):
        last = latest_recording()
        if not last:
            self.log("Nothing to save yet: press Record, edit one network, press Stop.")
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Save macro", "Name of the macro:")
        if not ok or not name.strip():
            return
        try:
            path = save_macro(last, name)
        except FileExistsError:
            if QtWidgets.QMessageBox.question(self, "Save macro", "A macro called %r exists. Replace it?" % name) \
                    != QtWidgets.QMessageBox.Yes:
                return
            path = save_macro(last, name, overwrite=True)
        except ValueError as e:
            self.log("Save failed: %s" % e)
            return
        self.fill_macros(select=path)
        self.log("Saved %s as macro %r in %s" % (os.path.basename(last), os.path.splitext(os.path.basename(path))[0],
                                                 library_dir()))
        self.refresh()

    def on_delete(self):
        path = self.macro_box.currentData()
        if not path:
            return
        name = self.macro_box.currentText()
        if QtWidgets.QMessageBox.question(self, "Delete macro", "Delete the macro %r?" % name) \
                != QtWidgets.QMessageBox.Yes:
            return
        delete_macro(path)
        self.fill_macros()
        self.log("Deleted macro %r." % name)
        self.refresh()

    # -- helpers
    def log(self, text):
        if text:
            self.log_box.appendHtml(style.log_html(text))
        else:
            self.log_box.appendPlainText("")
        QtWidgets.QApplication.processEvents()

    def set_status(self, text, tone=None):
        """tone: None, "rec", "ok", "warn", "err" or "accent"."""
        self.status.setText(text)
        self.status.setStyleSheet("color: %s; font-size: 12px;%s" % (
            style.TONES.get(tone, style.MUTED), " font-weight: 600;" if tone else ""))

    def set_pill(self, text, tone=None):
        self.pill.setText(text)
        self.pill.setStyleSheet(style.pill_sheet(tone))

    def _pulse(self):
        self._blink_on = not self._blink_on
        self.set_pill("\u25cf REC" if self._blink_on else "\u25cb REC", "rec")

    def show_chips(self, result):
        """Run summary: changed / by hand / not changed."""
        if not result:
            for ch in self.chips:
                ch.hide()
            return
        applied = result["report"]["applied"]
        changed = len(applied)
        matches = sum(max(1, len({l.split("]", 1)[0] for l in lines if l.startswith("[")}))
                      for lines in applied.values())
        first = "%d matches in %d networks" % (matches, changed) if matches > changed else "%d changed" % changed
        items = [(first, "ok" if changed else None),
                 ("%d by hand" % len(result["by_hand"]), None),
                 ("%d ambiguous" % len(result["ambiguous"]), "warn"),
                 ("%d no match" % len(result["no_match"]), None)]
        items = [it for k, it in enumerate(items) if k == 0 or int(it[0].split()[0])]
        for ch in self.chips:
            ch.hide()
        for ch, (text, tone) in zip(self.chips, items):
            ch.setText(text)
            ch.setStyleSheet(style.chip_sheet(tone))
            ch.show()

    def _stage(self, recording):
        """(step index, pill text, pill tone) for the stepper and the pill."""
        if recording:
            return 1, None, "rec"
        if self.busy:
            return 4, "RUNNING", "accent"
        if self.outcome:
            text, tone = self.outcome
            return (5 if tone == "ok" else 4), text, tone
        if self.selected_recording():
            return (4, "READY", "accent") if self._targets else (3, "DROP", "accent")
        return 0, "IDLE", None

    def refresh(self):
        recording = session.is_recording()
        self.record_btn.setEnabled(not recording and not self.busy)
        self.stop_btn.setEnabled(recording and not self.busy)
        self.run_btn.setEnabled(not recording and not self.busy and bool(self._targets))
        self.cancel_btn.setEnabled(recording and not self.busy)
        self.cancel_btn.setVisible(recording)
        if self.record_btn.property("live") != recording:
            self.record_btn.setProperty("live", recording)
            self.record_btn.setIcon(style.icon("record", "white", disabled="white") if recording
                                    else style.icon("record", style.RED))
            self.record_btn.style().unpolish(self.record_btn)
            self.record_btn.style().polish(self.record_btn)
        saved = bool(self.macro_box.currentData())
        self.save_btn.setEnabled(not recording and not self.busy and bool(latest_recording()))
        self.delete_btn.setEnabled(not recording and not self.busy and saved)
        self.macro_box.setEnabled(not recording and not self.busy)
        self.relative_box.setEnabled(not self.busy)
        for w in (self.tree, self.reload_btn, self.add_sel_btn, self.clear_pick_btn):
            w.setEnabled(not recording and not self.busy)

        step, pill, tone = self._stage(recording)
        self.steps.set_step(step, "rec" if recording else "accent")
        if recording:
            if not self._blink.isActive():
                self._blink_on = True
                self._blink.start()
                self._pulse()
        else:
            self._blink.stop()
            self.set_pill(pill, tone)
        if self.busy:
            return
        if recording:
            self.set_status("Recording\u2026 make the edit ONCE by hand, then press Stop.", "rec")
        elif self.outcome:
            pass  # the Run already said how it went
        elif not self.selected_recording():
            self.set_status("Press Record, make the edit once by hand, press Stop, drop what to change, Run.")
        elif not self._targets:
            self.set_status("Now drag what to change from the Network Editor into Targets.")
        elif saved:
            self.set_status("Run repeats the saved macro \u201c%s\u201d on the targets." % self.macro_box.currentText())
        else:
            self.set_status("Ready: Run repeats %s on the targets." % os.path.basename(self.selected_recording()))

    # -- buttons
    def on_record(self):
        self.outcome = None
        self.show_chips(None)
        self._targets = []  # a new edit: the user drops its targets after Stop
        try:
            record()
            self.log("Recording the scene. Make the edit once, then press Stop.")
        except Exception as e:
            self.log("Record failed: %s" % e)
        self.refresh()
        self.refresh_targets()

    def on_stop(self):
        try:
            path, lines = stop()
            self.macro_box.setCurrentIndex(0)  # Run now repeats this new recording
            if lines:
                self.log("Recorded %d change(s):" % len(lines))
                for l in lines:
                    self.log("  " + l)
                self.log("Drag what to change into Targets, then press Run.")
            else:
                self.log("Nothing changed between Record and Stop.")
        except Exception as e:
            self.log("Stop failed: %s" % e)
        self.refresh()
        self.refresh_targets()

    def on_cancel(self):
        if session.is_recording():
            session.cancel()
            self.log("Recording cancelled; nothing was saved.")
        self.refresh()

    def on_run(self):
        recording = self.selected_recording()
        if not recording:
            self.log("No recording yet: press Record, edit one network, press Stop.")
            return
        with open(recording, encoding="utf-8") as fh:
            if not json.load(fh)["diff"].get("operations"):
                self.log("The last recording is empty (nothing changed). Record again.")
                return
        targets = self.targets()
        if not targets:
            self.log("No targets: drag what to change from the Network Editor into Targets, then Run.")
            self.set_status("Drop what to change into Targets first.", "warn")
            return
        self.busy = True
        self.outcome = None
        self.show_chips(None)
        self.refresh()
        self.set_status("Running\u2026", "accent")
        self.log("")
        try:
            result = run(recording, log=self.log, relative=self.relative_box.isChecked(), targets=targets)
            self.done.setdefault(recording, set()).update(result["report"]["applied"])
            self.show_chips(result)
            n = len(result["report"]["applied"])
            self.outcome = ("DONE", "ok")
            self.set_status("Changed %d target(s). Ctrl+Z undoes the whole Run." % n if n else
                            "Nothing to change: every match already has it.", "ok")
        except generalize.NoRule as e:
            self.log("No rule: %s." % e.args[0])
            self.log("Nothing was changed. Try recording the edit in smaller steps (see Limits in the README).")
            self.outcome = ("NO RULE", "warn")
            self.set_status("This edit cannot be repeated yet (see the log). Nothing was changed.", "warn")
        except Exception as e:
            self.log("Run failed: %s: %s" % (type(e).__name__, e))
            self.outcome = ("FAILED", "err")
            self.set_status("Run failed (see the log).", "err")
        finally:
            self.busy = False
        self.refresh()
        self.refresh_targets()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()  # a Run is applying its changes; it takes a moment
            return
        self._blink.stop()
        super().closeEvent(event)


_panel = None


def show():
    """Open (or raise) the panel."""
    global _panel
    if _panel is not None:
        try:
            _panel.refresh()
            _panel.show()
            _panel.raise_()
            _panel.activateWindow()
            return _panel
        except RuntimeError:  # deleted C++ object
            _panel = None
    _panel = MacroPanel(hou.qt.mainWindow())
    _panel.show()
    return _panel
