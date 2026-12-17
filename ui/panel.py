"""Macro Recorder panel: Record, Stop, Run. Opened by the Macro Recorder shelf tool.

    from ui import panel
    panel.show()

Record  takes a snapshot of the whole scene (/obj, /stage, /mat, /out...).
Stop    takes the second snapshot and writes $HIP/macro_recordings/<time>.json.
Run     turns the chosen macro (the last recording, or a saved one) into a rule
        (cached next to the recording as <time>.rule.json), finds every network
        where it fits and applies it to every match in one undo step. Ambiguous
        networks are listed, not edited.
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
            return json.load(fh), True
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


def run(recording=None, log=print, relative=False):
    """Generalise (or reuse) the rule for `recording` (default: the latest) and
    apply it to every exact match. Returns a summary dict.

    relative: numbers changed on existing nodes are added as a difference
    (ty 0 -> 0.5 adds 0.5 to every target's ty) instead of copied."""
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
    res = matcher.match_scene(rule, skip_nodes=edited, mark=mark)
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
    return {"rule": rule, "cached": cached, "result": res, "report": report, "relative": is_relative(rule)}


# ----------------------------------------------------------------- UI

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:  # older Houdini
    try:
        from PySide2 import QtCore, QtWidgets
    except ImportError:  # no Qt (should not happen, hython ships PySide6)
        QtCore = QtWidgets = None

class MacroPanel(QtWidgets.QWidget if QtWidgets else object):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Macro Recorder")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.Tool)
        self.resize(560, 420)
        self.busy = False

        self.record_btn = QtWidgets.QPushButton("Record")
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.run_btn = QtWidgets.QPushButton("Run")
        self.cancel_btn = QtWidgets.QPushButton("Cancel")
        self.cancel_btn.setToolTip("Drop the recording in progress (your edits in the scene stay).")
        for b in (self.record_btn, self.stop_btn, self.run_btn, self.cancel_btn):
            b.setMinimumHeight(36)
        self.record_btn.clicked.connect(self.on_record)
        self.stop_btn.clicked.connect(self.on_stop)
        self.run_btn.clicked.connect(self.on_run)
        self.cancel_btn.clicked.connect(self.on_cancel)

        self.macro_box = QtWidgets.QComboBox()
        self.macro_box.setToolTip("What Run repeats: the last recording, or a macro you saved (any scene).")
        self.save_btn = QtWidgets.QPushButton("Save...")
        self.save_btn.setToolTip("Keep the last recording as a named macro in the library:\n%s" % library_dir())
        self.delete_btn = QtWidgets.QPushButton("Delete")
        self.delete_btn.setToolTip("Remove the chosen saved macro from the library.")
        self.save_btn.clicked.connect(self.on_save)
        self.delete_btn.clicked.connect(self.on_delete)
        self.macro_box.currentIndexChanged.connect(lambda _i: self.refresh())

        self.relative_box = QtWidgets.QCheckBox("Relative numbers (add the change: ty 0 \u2192 0.5 adds 0.5)")
        self.relative_box.setToolTip(
            "On: a number you changed on an existing node is added to each network's own value "
            "(ty + 0.5, ry + 90).\nOff: every network gets the exact value you typed.\n"
            "Menus, toggles, text, expressions and new nodes always copy the value.")

        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.log_box = QtWidgets.QPlainTextEdit()
        self.log_box.setReadOnly(True)

        row = QtWidgets.QHBoxLayout()
        for b in (self.record_btn, self.stop_btn, self.run_btn):
            row.addWidget(b)
        row.addSpacing(12)
        row.addWidget(self.cancel_btn)
        macro_row = QtWidgets.QHBoxLayout()
        macro_row.addWidget(QtWidgets.QLabel("Macro:"))
        macro_row.addWidget(self.macro_box, 1)
        macro_row.addWidget(self.save_btn)
        macro_row.addWidget(self.delete_btn)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(macro_row)
        lay.addLayout(row)
        lay.addWidget(self.relative_box)
        lay.addWidget(self.status)
        lay.addWidget(self.log_box, 1)
        self.fill_macros()
        self.refresh()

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
        self.log_box.appendPlainText(text)
        QtWidgets.QApplication.processEvents()

    def set_status(self, text, color=None):
        self.status.setText(text)
        self.status.setStyleSheet("color: %s; font-weight: bold;" % color if color else "")

    def refresh(self):
        recording = session.is_recording()
        self.record_btn.setEnabled(not recording and not self.busy)
        self.stop_btn.setEnabled(recording and not self.busy)
        self.run_btn.setEnabled(not recording and not self.busy)
        self.cancel_btn.setEnabled(recording and not self.busy)
        self.record_btn.setStyleSheet("background: #a33; color: white;" if recording else "")
        saved = bool(self.macro_box.currentData())
        self.save_btn.setEnabled(not recording and not self.busy and bool(latest_recording()))
        self.delete_btn.setEnabled(not recording and not self.busy and saved)
        self.macro_box.setEnabled(not recording and not self.busy)
        self.relative_box.setEnabled(not self.busy)
        if self.busy:
            return
        if recording:
            self.set_status("Recording... edit ONE network, then press Stop.", "#e55")
        elif saved:
            self.set_status("Run repeats the saved macro %r." % self.macro_box.currentText())
        else:
            last = latest_recording()
            self.set_status("Last recording: %s" % os.path.basename(last) if last else
                            "Press Record, edit one network by hand, press Stop, then Run.")

    # -- buttons
    def on_record(self):
        try:
            record()
            self.log("Recording the scene. Edit one network, then press Stop.")
        except Exception as e:
            self.log("Record failed: %s" % e)
        self.refresh()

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
        self.busy = True
        self.refresh()
        self.log("")
        try:
            run(recording, log=self.log, relative=self.relative_box.isChecked())
            self.set_status("Done. Ctrl+Z undoes the whole run.", "#5b5")
        except generalize.NoRule as e:
            self.log("No rule: %s." % e.args[0])
            self.log("Nothing was changed. Try recording the edit in smaller steps (see Limits in the README).")
            self.set_status("No rule (see log).", "#da3")
        except Exception as e:
            self.log("Run failed: %s: %s" % (type(e).__name__, e))
            self.set_status("Run failed (see log).", "#e55")
        finally:
            self.busy = False
        self.refresh_buttons_only()

    def refresh_buttons_only(self):
        recording = session.is_recording()
        self.record_btn.setEnabled(not recording)
        self.stop_btn.setEnabled(recording)
        self.run_btn.setEnabled(not recording)
        self.cancel_btn.setEnabled(recording)
        self.macro_box.setEnabled(not recording)
        self.relative_box.setEnabled(True)
        self.save_btn.setEnabled(not recording and bool(latest_recording()))
        self.delete_btn.setEnabled(not recording and bool(self.macro_box.currentData()))

    def closeEvent(self, event):
        if self.busy:
            event.ignore()  # a Run is applying its changes; it takes a moment
            return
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
