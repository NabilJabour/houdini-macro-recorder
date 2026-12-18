"""Qt smoke test of the panel window (offscreen), clicking Record / Stop / Run.

    hython macro_recorder/tests/test_panel_qt.py [--shot panel.png]

Checks the button states, Cancel during a recording, a normal Run (geo2-geo6
get geo1's edit), a second Run (nothing left to do), an edit the recorder
cannot repeat yet (the Run stops with "No rule" and changes nothing), and the
Targets list: statuses, unticking a network (Pick mode), a dropped node, Run
on the picked networks only.
"""

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import hou  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_test_scene import scene_ext  # noqa: E402

EXT = scene_ext()  # .hip / .hiplc / .hipnc, whatever this licence saves

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PKG)
from ui import panel  # noqa: E402
import test_panel as tp  # noqa: E402

from PySide6 import QtCore, QtWidgets  # noqa: E402


def main():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    tmp = tempfile.mkdtemp(prefix="macro_qt_")
    hou.hipFile.clear(suppress_save_prompt=True)
    tp.build()
    hou.hipFile.save(os.path.join(tmp, "qt_test" + EXT).replace("\\", "/"))

    w = panel.MacroPanel(None)
    w.show()
    fails = []

    def check(ok, what):
        print("  %s %s" % ("ok  " if ok else "FAIL", what))
        if not ok:
            fails.append(what)

    rec_dir = panel.recordings_dir()
    files = lambda: sorted(os.listdir(rec_dir)) if os.path.isdir(rec_dir) else []  # noqa: E731
    check(w.record_btn.isEnabled() and not w.stop_btn.isEnabled() and not w.cancel_btn.isEnabled(),
          "idle: Record on, Stop and Cancel off")

    # cancel a recording
    w.record_btn.click()
    check(w.cancel_btn.isEnabled(), "recording: Cancel on")
    w.cancel_btn.click()
    check(not panel.session.is_recording() and not [f for f in files() if f.endswith(".json")],
          "Cancel drops the recording, no file written")
    check(w.record_btn.isEnabled() and not w.stop_btn.isEnabled() and not w.cancel_btn.isEnabled(),
          "after Cancel: back to idle")

    # record, stop, run
    w.record_btn.click()
    check(not w.record_btn.isEnabled() and w.stop_btn.isEnabled() and not w.run_btn.isEnabled(),
          "recording: only Stop (and Cancel) on")
    tp.edit_by_hand("/obj/geo1")
    w.stop_btn.click()
    check(w.record_btn.isEnabled() and w.run_btn.isEnabled(), "after Stop: Record and Run on")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    print(text)
    check("Changed 5 network(s)" in text, "Run changed geo2-geo6")
    check(all(tp.state("/obj/geo%d" % i) == tp.state("/obj/geo1") for i in range(2, 7)), "same result as geo1")
    check(w.record_btn.isEnabled() and w.run_btn.isEnabled() and not w.busy, "buttons back after Run")
    if "--shot" in sys.argv:
        w.grab().save(sys.argv[sys.argv.index("--shot") + 1])
    w.log_box.clear()
    w.run_btn.click()
    check("Nothing to change." in w.log_box.toPlainText(), "a second Run has nothing left to do")

    # an edit that cannot be repeated yet: a wire removed without a replacement
    w.record_btn.click()
    hou.node("/obj/geo3/null1").setInput(0, None)
    w.stop_btn.click()
    geo4_before = tp.state("/obj/geo4")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    check("No rule:" in text and "Nothing was changed" in text, "unsupported edit: the Run says why and stops")
    check(tp.state("/obj/geo4") == geo4_before, "nothing changed in the scene")
    check(w.run_btn.isEnabled() and not w.busy, "buttons back after a refused Run")

    # targets: the tree, Pick mode, a dropped node
    hou.hipFile.clear(suppress_save_prompt=True)
    tp.build()
    hou.hipFile.save(os.path.join(tmp, "qt_pick" + EXT).replace("\\", "/"))
    w.record_btn.click()
    tp.edit_by_hand("/obj/geo1")
    w.stop_btn.click()
    rows = {}
    it = QtWidgets.QTreeWidgetItemIterator(w.tree)
    while it.value():
        item = it.value()
        if item.data(0, QtCore.Qt.UserRole):
            rows[item.data(0, QtCore.Qt.UserRole)] = item
        it += 1
    check(sorted(rows) == ["/obj/geo%d" % i for i in range(1, 7)], "the tree lists the 6 GEOs: %s" % sorted(rows))
    check(rows["/obj/geo1"].text(1) == "edited by hand" and rows["/obj/geo1"].checkState(0) == QtCore.Qt.Unchecked,
          "geo1: edited by hand, not ticked")
    check(all(rows["/obj/geo%d" % i].checkState(0) == QtCore.Qt.Checked for i in range(2, 7)),
          "Auto: geo2-geo6 ticked")
    rows["/obj/geo3"].setCheckState(0, QtCore.Qt.Unchecked)
    QtWidgets.QApplication.processEvents()
    check(w.mode == "pick" and w.picked == {"/obj/geo%d" % i for i in (2, 4, 5, 6)},
          "unticking geo3 switches to Pick: %s" % sorted(w.picked))
    w.picked.discard("/obj/geo6")
    mime = QtCore.QMimeData()
    mime.setData(panel.NODE_MIME, QtCore.QByteArray(b"/obj/geo6/blast1"))
    w.tree.dropped.emit(panel.dropped_paths(mime))
    check("/obj/geo6" in w.picked, "a Blast dropped from the Network Editor picks its GEO")
    geo3_before = tp.state("/obj/geo3")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    check("Changed 4 network(s)" in text, "Run changed the 4 picked GEOs")
    check(tp.state("/obj/geo3") == geo3_before, "geo3 (not picked) left alone")
    after = {}
    it = QtWidgets.QTreeWidgetItemIterator(w.tree)
    while it.value():
        if it.value().data(0, QtCore.Qt.UserRole):
            after[it.value().data(0, QtCore.Qt.UserRole)] = it.value().text(1)
        it += 1
    check(after.get("/obj/geo2") in ("changed by Run", "has it already") and after.get("/obj/geo3") == "fits",
          "after the Run: geo2 %r, geo3 %r" % (after.get("/obj/geo2"), after.get("/obj/geo3")))
    w.set_mode("auto")
    check(w.mode == "auto" and w.auto_btn.isChecked(), "back to Auto")

    w.close()
    hou.hipFile.clear(suppress_save_prompt=True)
    print("\n%s" % ("all checks passed" if not fails else "%d FAILED" % len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
