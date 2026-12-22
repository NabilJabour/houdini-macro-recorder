"""Qt smoke test of the panel window (offscreen), clicking Record / Stop / Run.

    hython macro_recorder/tests/test_panel_qt.py [--shot panel.png]

Checks the button states, Cancel during a recording, a normal Run (geo2-geo6
get geo1's edit), a second Run (nothing left to do), an edit the recorder
cannot repeat yet (the Run stops with "No rule" and changes nothing), and the
Targets drop zone: empty after Stop (Run refuses), nodes dropped from the
Network Editor, statuses, removing a row, Run on the dropped networks only.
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


def drop(w, *paths):
    """What a drag from the Network Editor delivers to the Targets zone."""
    mime = QtCore.QMimeData()
    mime.setData(panel.NODE_MIME, QtCore.QByteArray("\t".join(paths).encode()))
    w.tree.dropped.emit(panel.dropped_paths(mime))


def rows(w):
    return {w.tree.topLevelItem(i).data(0, QtCore.Qt.UserRole): w.tree.topLevelItem(i).text(1)
            for i in range(w.tree.topLevelItemCount())}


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
    check(w.record_btn.isEnabled() and not w.run_btn.isEnabled(), "after Stop: Record on, Run off until targets")
    check(w.tree.topLevelItemCount() == 0 and w.steps.current == 3, "after Stop: Targets empty, step Drop lit")
    w.log_box.clear()
    before = [tp.state("/obj/geo%d" % i) for i in range(2, 7)]
    w.on_run()
    check("No targets" in w.log_box.toPlainText() and
          [tp.state("/obj/geo%d" % i) for i in range(2, 7)] == before, "Run without targets changes nothing")
    drop(w, *["/obj/geo%d" % i for i in (6, 4, 2, 5, 3)])  # Houdini drags the selection in its own order
    check(w.targets() == ["/obj/geo%d" % i for i in range(2, 7)] and w.steps.current == 4,
          "geo2-geo6 dropped (listed in order), step Run lit")
    check(w.run_btn.isEnabled(), "Run on once targets are dropped")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    print(text)
    check("Changed 5 target(s)" in text, "Run changed geo2-geo6")
    check(all(tp.state("/obj/geo%d" % i) == tp.state("/obj/geo1") for i in range(2, 7)), "same result as geo1")
    check(w.record_btn.isEnabled() and w.run_btn.isEnabled() and not w.busy, "buttons back after Run")
    if "--shot" in sys.argv:
        w.grab().save(sys.argv[sys.argv.index("--shot") + 1])
    w.log_box.clear()
    w.run_btn.click()
    check("Nothing to change." in w.log_box.toPlainText(), "a second Run has nothing left to do")

    # an edit that cannot be repeated yet: keyframes
    w.record_btn.click()
    for f in (1, 24):
        k = hou.Keyframe(f)
        k.setFrame(f)
        hou.node("/obj/geo3").parm("ty").setKeyframe(k)
    w.stop_btn.click()
    check(not w.targets(), "Record empties the targets")
    drop(w, "/obj/geo4")
    geo4_before = tp.state("/obj/geo4")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    check("No rule:" in text and "Nothing was changed" in text, "unsupported edit: the Run says why and stops")
    check(tp.state("/obj/geo4") == geo4_before, "nothing changed in the scene")
    check(w.run_btn.isEnabled() and not w.busy, "buttons back after a refused Run")

    # targets: drop zone, statuses, remove, Run on the dropped networks only
    hou.hipFile.clear(suppress_save_prompt=True)
    tp.build()
    hou.hipFile.save(os.path.join(tmp, "qt_pick" + EXT).replace("\\", "/"))
    w.record_btn.click()
    tp.edit_by_hand("/obj/geo1")
    w.stop_btn.click()
    drop(w, "/obj/geo1", "/obj/geo3/blast1", "/obj/geo6/blast1", "/obj/geo6", "/obj")
    r = rows(w)
    check(list(r) == ["/obj/geo1", "/obj/geo3", "/obj/geo6"], "a dropped Blast stands for its GEO, no duplicates, "
          "/obj refused: %s" % list(r))
    check(r.get("/obj/geo1") == "edited by hand" and r.get("/obj/geo3") == "fits", "statuses: %s" % r)
    w.tree.removed.emit("/obj/geo3")
    check(w.targets() == ["/obj/geo1", "/obj/geo6"], "the x removes geo3")
    w.add_targets(["/obj/geo2/null1"])
    check(w.targets() == ["/obj/geo1", "/obj/geo6", "/obj/geo2"], "Add selected adds geo2")
    geo3_before = tp.state("/obj/geo3")
    w.log_box.clear()
    w.run_btn.click()
    text = w.log_box.toPlainText()
    check("Changed 2 target(s)" in text, "Run changed geo2 and geo6 only")
    check(tp.state("/obj/geo3") == geo3_before, "geo3 (not dropped) left alone")
    r = rows(w)
    check(r.get("/obj/geo2") in ("changed by Run", "has it already"), "after the Run: geo2 %r" % r.get("/obj/geo2"))
    w.clear_pick_btn.click()
    check(not w.targets() and w.tree.topLevelItemCount() == 0, "Clear empties the targets")

    w.close()
    hou.hipFile.clear(suppress_save_prompt=True)
    print("\n%s" % ("all checks passed" if not fails else "%d FAILED" % len(fails)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
