"""Macro Recorder panel: Record, Stop, Run. Opened by the Macro Recorder shelf tool.

    from ui import panel
    panel.show()

Record  takes a snapshot of the whole scene (/obj, /stage, /mat, /out...).
Stop    takes the second snapshot and writes $HIP/macro_recordings/<time>.json.
Run     turns the chosen macro (the last recording, or a saved one) into a rule
        (cached next to the recording as <time>.rule.json), finds every network
        where it fits and applies it to every match in one undo step. Ambiguous
        networks are listed, not edited.
Targets Auto: every network where the macro fits (the tree shows each one's
        status). Pick: only the networks ticked in the tree, dropped on it from
        the Network Editor, or added with "Add selected".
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
from rule import generalize, matcher, apply  # noqa: E402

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
        if "loose_anchor" in cached.get("match", {}):  # older caches are rebuilt (milliseconds)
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


def preview(recording=None, relative=False, targets=None):
    """What a Run would do, without changing the scene: the matcher result
    (see rule/matcher.match_scene), or None when there is no recording.
    Raises generalize.NoRule like run()."""
    recording = recording or latest_recording()
    if not recording:
        return None
    rule, _ = get_rule(recording, log=lambda *_: None, relative=relative)
    mark = run_mark(recording) if is_relative(rule) else None
    return matcher.match_scene(rule, skip_nodes=touched_nodes(recording), mark=mark, only=targets)


def run(recording=None, log=print, relative=False, targets=None):
    """Generalise (or reuse) the rule for `recording` (default: the latest) and
    apply it to every exact match. Returns a summary dict.

    relative: numbers changed on existing nodes are added as a difference
    (ty 0 -> 0.5 adds 0.5 to every target's ty) instead of copied.
    targets:  None (auto: every network of the scene), or the paths of the
              networks (or of nodes in them) the user picked."""
    recording = recording or latest_recording()
    if not recording:
        raise RuntimeError("No recording yet: press Record, edit one network, press Stop.")
    log("Recording: %s" % os.path.basename(recording))
    rule, cached = get_rule(recording, log=log, relative=relative)
    log("Rule %s%s: %s" % (rule["name"], " (cached)" if cached else "", rule["description"]))
    # the nodes the user edited by hand already have the edit (other matches in that network still get it);
    # a relative rule marks what it changed, so a second Run does not add the change twice
    edited = touched_nodes(recording)
    mark = run_mark(recording) if is_relative(rule) else None
    res = matcher.match_scene(rule, skip_nodes=edited, mark=mark, only=targets)
    if targets is not None:
        log("Picked networks: %d." % len(res["containers"]))
    for p in res["not_networks"]:
        log("  skipped %s: not in a network this macro edits" % p)
    for p in res["loose"]:
        log("  ~ %s: no %s here, added after its output node" % (p, rule["match"]["roles"][0]["node_type"]))
    for r in res["containers"]:
        for note in r.get("notes") or []:
            log("  = %s: %s" % (r["container"], note))
    targets = res[matcher.EXACT]
    report = apply.apply_rule(rule, targets, mark=mark, skip_nodes=edited)
    if report["applied"]:
        log("Changed %d network(s) in one undo step (Ctrl+Z undoes all of them)." % len(report["applied"]))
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
        log("No match: %d network(s)." % len(others))
        if targets is not None:
            for r in res["containers"]:
                if r["container"] in others:
                    log("  - %s: %s" % (r["container"], "; ".join(r["reasons"])))
    return {"rule": rule, "cached": cached, "result": res, "report": report, "relative": is_relative(rule),
            "loose": [p for p in res["loose"] if p in report["applied"]],
            "by_hand": sorted(p for p in no_match if p in by_hand), "no_match": others,
            "ambiguous": [r["container"] for r in amb] + sorted(report["skipped"])}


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
        """Networks of the scene with a checkbox each; accepts nodes dropped from Houdini."""
        dropped = QtCore.Signal(list)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.setColumnCount(2)
            self.setHeaderHidden(True)
            self.setAcceptDrops(True)
            self.setDropIndicatorShown(False)
            self.setIndentation(14)
            self.setRootIsDecorated(True)
            self.setUniformRowHeights(True)
            self.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
            self.setFocusPolicy(QtCore.Qt.NoFocus)
            head = self.header()
            head.setStretchLastSection(False)
            head.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
            head.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)

        def _dropping(self, on):
            self.setProperty("dropping", on)
            self.style().unpolish(self)
            self.style().polish(self)

        def dragEnterEvent(self, event):
            if dropped_paths(event.mimeData()):
                self._dropping(True)
                event.acceptProposedAction()
            else:
                event.ignore()

        def dragMoveEvent(self, event):
            event.acceptProposedAction()

        def dragLeaveEvent(self, event):
            self._dropping(False)

        def dropEvent(self, event):
            self._dropping(False)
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
        self.run_btn.setToolTip("Repeat the chosen macro on every network where it fits (one undo step).")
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

        # targets card: Auto (every network where it fits) or Pick (the ticked ones)
        self.mode = "auto"
        self.picked = set()
        self.done = {}  # recording -> networks its Runs changed (this session), for the Targets status
        self._cat = "Sop"
        self._filling = False
        self.auto_btn = QtWidgets.QPushButton("Auto")
        self.pick_btn = QtWidgets.QPushButton("Pick")
        for b, pos in ((self.auto_btn, "l"), (self.pick_btn, "r")):
            b.setObjectName("seg")
            b.setProperty("pos", pos)
            b.setCheckable(True)
            b.setCursor(QtCore.Qt.PointingHandCursor)
        self.auto_btn.setChecked(True)
        self.auto_btn.setToolTip("Run changes every network where the macro fits.")
        self.pick_btn.setToolTip("Run changes only the networks you tick, drop here or add from the selection.")
        self.auto_btn.clicked.connect(lambda: self.set_mode("auto"))
        self.pick_btn.clicked.connect(lambda: self.set_mode("pick"))
        self.reload_btn = QtWidgets.QPushButton("\u21bb")
        self.reload_btn.setObjectName("ghost")
        self.reload_btn.setToolTip("Look at the scene again (new networks, what each one would get).")
        self.reload_btn.clicked.connect(self.refresh_targets)
        self.tree = TargetTree()
        self.tree.setMinimumHeight(120)
        self.tree.setMaximumHeight(240)
        self.tree.itemChanged.connect(self._tree_changed)
        self.tree.dropped.connect(self.pick_paths)
        self.target_hint = QtWidgets.QLabel()
        self.target_hint.setObjectName("hint")
        self.target_hint.setWordWrap(True)
        self.add_sel_btn = QtWidgets.QPushButton("Add selected")
        self.add_sel_btn.setObjectName("ghost")
        self.add_sel_btn.setToolTip("Pick the networks of the nodes selected in Houdini.")
        self.add_sel_btn.clicked.connect(lambda: self.pick_paths([n.path() for n in hou.selectedNodes()]))
        self.clear_pick_btn = QtWidgets.QPushButton("Clear")
        self.clear_pick_btn.setObjectName("ghost")
        self.clear_pick_btn.clicked.connect(self.clear_picks)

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
        thead.addWidget(self.auto_btn)
        thead.addWidget(self.pick_btn)
        thead.addSpacing(4)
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
              "ambiguous": ("ambiguous", "warn"), "hand": ("edited by hand", None), "has": ("has it already", None),
              "done": ("changed by Run", "ok"),
              "none": ("no match", "faint")}

    def set_mode(self, mode):
        if mode == "pick" and self.mode == "auto" and not self.picked:
            self.picked = set(self._auto)  # start from what Auto would change
        self.mode = mode
        self.auto_btn.setChecked(mode == "auto")
        self.pick_btn.setChecked(mode == "pick")
        self.refresh_targets()

    def clear_picks(self):
        self.picked = set()
        self.refresh_targets()

    def pick_paths(self, paths):
        """Add the networks of these nodes (dropped, or selected in Houdini) to the picks."""
        added = []
        for p in paths:
            c = matcher.container_of(hou.node(p), self._cat)
            if c is None:
                self.log("  %s is not in a network this macro can edit." % p)
            elif c.path() not in self.picked:
                self.picked.add(c.path())
                added.append(c.path())
        if not paths:
            self.log("Select nodes or networks in Houdini first, then press Add selected.")
        if self.mode != "pick":
            self.mode = "pick"
            self.auto_btn.setChecked(False)
            self.pick_btn.setChecked(True)
        self.refresh_targets()
        if added:
            self.log("Picked %s." % ", ".join(added))

    def targets(self):
        """None in Auto, else the picked network paths."""
        return sorted(self.picked) if self.mode == "pick" else None

    def _status(self, r, by_hand):
        if r is None:
            return None
        if r["status"] == matcher.EXACT:
            return "loose" if r.get("loose") else "match"
        if r["status"] == matcher.AMBIGUOUS:
            return "ambiguous"
        if r["container"] in by_hand:
            return "hand"
        if r.get("notes"):
            return "has"
        # the rule no longer fits where a Run already put the edit (e.g. the Color no longer feeds OUT)
        return "done" if r["container"] in self.done.get(self.selected_recording(), ()) else "none"

    def refresh_targets(self):
        """Fill the tree: every network of the macro's kind, its status and its box."""
        rec = None if session.is_recording() else self.selected_recording()
        res, err = None, None
        if rec:
            try:
                res = preview(rec, relative=self.relative_box.isChecked())
            except Exception as e:  # NoRule, or an empty recording
                err = e.args[0] if e.args else str(e)
        self._cat = res["category"] if res else "Sop"
        rows = {r["container"]: r for r in (res["containers"] if res else [])}
        by_hand = recorded_networks(rec) if rec and res and touched_nodes(rec) else set()
        self._auto = {p for p, r in rows.items() if r["status"] == matcher.EXACT}
        self.picked = {p for p in self.picked if hou.node(p) is not None}
        try:
            conts = [c.path() for c in matcher.iter_containers("/", "*", self._cat)]
        except Exception:
            conts = []
        self._filling = True
        self.tree.clear()
        items = {}

        def item_for(path):
            if path in items:
                return items[path]
            parent_path = path.rsplit("/", 1)[0]
            it = QtWidgets.QTreeWidgetItem([path.rsplit("/", 1)[-1] or "/", ""])
            it.setToolTip(0, path)
            it.setData(0, QtCore.Qt.UserRole, None)
            it.setFlags(QtCore.Qt.ItemIsEnabled)
            if parent_path:
                item_for(parent_path).addChild(it)
            else:
                self.tree.addTopLevelItem(it)
            items[path] = it
            return it

        for path in conts:
            it = item_for(path)
            it.setData(0, QtCore.Qt.UserRole, path)
            it.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
            on = path in self._auto if self.mode == "auto" else path in self.picked
            it.setCheckState(0, QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)
            st = self._status(rows.get(path), by_hand)
            if st:
                text, tone = self.STATUS[st]
                it.setText(1, text)
                it.setForeground(1, QtGui.QBrush(QtGui.QColor(style.FAINT if tone == "faint" else
                                                              style.TONES.get(tone, style.MUTED))))
        self.tree.expandAll()
        self._filling = False
        n_on = len(self._auto) if self.mode == "auto" else len(self.picked)
        if session.is_recording():
            hint = "Recording\u2026 the networks the edit fits show here after Stop."
        elif err:
            hint = "This macro cannot be repeated yet (see the log when you Run)."
        elif not rec:
            hint = "Record an edit first; the networks it fits show here."
        elif self.mode == "auto":
            hint = "Auto: %d network(s) get it. Tick a box or drop nodes here to pick by hand." % n_on
        else:
            hint = "Pick: Run changes the %d ticked network(s). Drop nodes here from the Network Editor." % n_on
        self.target_hint.setText(hint)
        self.clear_pick_btn.setVisible(self.mode == "pick")

    def _tree_changed(self, item, column):
        if self._filling or column != 0 or item.data(0, QtCore.Qt.UserRole) is None:
            return
        checked = set()
        it = QtWidgets.QTreeWidgetItemIterator(self.tree)
        while it.value():
            node = it.value()
            path = node.data(0, QtCore.Qt.UserRole)
            if path and node.checkState(0) == QtCore.Qt.Checked:
                checked.add(path)
            it += 1
        self.picked = checked
        if self.mode != "pick":
            self.mode = "pick"
            self.auto_btn.setChecked(False)
            self.pick_btn.setChecked(True)
            QtCore.QTimer.singleShot(0, self.refresh_targets)  # not while Qt is still handling the click
        else:
            n = len(self.picked)
            self.target_hint.setText("Pick: Run changes the %d ticked network(s). Drop nodes here from the "
                                     "Network Editor." % n)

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
            return 3, "RUNNING", "accent"
        if self.outcome:
            text, tone = self.outcome
            return (4 if tone == "ok" else 3), text, tone
        if self.selected_recording():
            return 3, "READY", "accent"
        return 0, "IDLE", None

    def refresh(self):
        recording = session.is_recording()
        self.record_btn.setEnabled(not recording and not self.busy)
        self.stop_btn.setEnabled(recording and not self.busy)
        self.run_btn.setEnabled(not recording and not self.busy)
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
        for w in (self.tree, self.auto_btn, self.pick_btn, self.reload_btn, self.add_sel_btn, self.clear_pick_btn):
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
            self.set_status("Recording\u2026 edit ONE network by hand, then press Stop.", "rec")
        elif self.outcome:
            pass  # the Run already said how it went
        elif saved:
            self.set_status("Run repeats the saved macro \u201c%s\u201d." % self.macro_box.currentText())
        else:
            last = latest_recording()
            self.set_status("Ready: Run repeats %s." % os.path.basename(last) if last else
                            "Press Record, edit one network by hand, press Stop, then Run.")

    # -- buttons
    def on_record(self):
        self.outcome = None
        self.show_chips(None)
        try:
            record()
            self.log("Recording the scene. Edit one network, then press Stop.")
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
                self.log("Press Run to repeat it on the other networks.")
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
        if targets is not None and not targets:
            self.log("Pick: no network ticked. Tick some, drop nodes on the list, or switch to Auto.")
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
            self.set_status("Changed %d network(s). Ctrl+Z undoes the whole Run." % n if n else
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
