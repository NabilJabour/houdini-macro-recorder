"""Drive the real panel window (offscreen) on a copy of a user scene.

    hython macro_recorder/tests/try_scene_panel.py <scene.hip> <scenario> [--shot out.png]

Scenarios (on the rubber-toy scene, macro_test.hiplc):
  swap      the user's first example: in testgeometry_rubbertoy2 delete blast1,
            put a Delete (group 0-500) in its place and reconnect it
  skip      the user's own recording: wire the toy straight into null1, bypass
            blast1, template the toy, render flag on null1
  replay    Run on the user's last recording file (--recording path), no edit

Clicks Record, edits by code, clicks Stop, clicks Run, prints the log and
compares every GEO with the edited one (structure and cooked point/prim counts).
"""

import os
import shutil
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import hou  # noqa: E402

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PKG)
from ui import panel  # noqa: E402
from PySide6 import QtWidgets  # noqa: E402

EDITED = "/obj/testgeometry_rubbertoy2"


def structure(geo):
    """Wiring, flags and non-default parameters by node type (names differ: delete1 vs delete2)."""
    g = hou.node(geo)
    out = []
    for n in sorted(g.children(), key=lambda n: (n.type().name(), n.name())):
        ins = [i.type().name() if i else None for i in n.inputs()]
        parms = []
        for p in n.parms():
            if p.isAtDefault():
                continue
            try:
                expr = p.expression()
            except hou.OperationFailed:
                expr = None
            parms.append((p.name(), expr if expr is not None else p.unexpandedString()
                          if p.parmTemplate().type() == hou.parmTemplateType.String else p.eval()))
        out.append((n.type().name(), tuple(ins), n.isDisplayFlagSet(), n.isRenderFlagSet(), n.isBypassed(),
                    n.isTemplateFlagSet(), tuple(parms)))
    return out


def cooked(geo):
    g = hou.node(geo)
    d = g.displayNode()
    r = g.renderNode()
    res = []
    for n in (d, r, g.node("null1")):
        geo_ = n.geometry() if n is not None else None
        bb = geo_.boundingBox() if geo_ else None
        res.append((n.type().name() if n else None, len(geo_.points()) if geo_ else 0,
                    len(geo_.prims()) if geo_ else 0,
                    tuple(round(v, 4) for v in (tuple(bb.minvec()) + tuple(bb.maxvec()))) if bb else None))
    blast = g.node("blast1")
    feed = blast.inputs()[0] if blast is not None and blast.inputs() else None
    fg = feed.geometry() if feed is not None else None
    if fg is not None and fg.points():
        bb = fg.boundingBox()
        cd = fg.findPointAttrib("Cd") or fg.findPrimAttrib("Cd")
        res.append(("into blast1", feed.type().name(), len(fg.points()),
                    tuple(round(v, 4) for v in (tuple(bb.minvec()) + tuple(bb.maxvec()))),
                    tuple(round(v, 3) for v in (fg.point(0) if cd.type() == hou.attribType.Point else fg.prim(0))
                          .attribValue("Cd")) if cd else None))
    return res


def edit_swap():
    g = hou.node(EDITED)
    blast = g.node("blast1")
    src, outs = blast.inputs()[0], [(c.outputNode(), c.inputIndex()) for c in blast.outputConnections()]
    pos = blast.position()
    blast.destroy()
    d = g.createNode("delete")
    d.setPosition(pos)
    d.setInput(0, src)
    for node, idx in outs:
        node.setInput(idx, d)
    d.parm("group").set("0-500")


def edit_insert():
    """A Transform (uniform scale 0.5, ty 1) put between blast1 and null1."""
    g = hou.node(EDITED)
    blast, null = g.node("blast1"), g.node("null1")
    xf = g.createNode("xform")
    xf.setPosition((blast.position() + null.position()) * 0.5)
    xf.setInput(0, blast)
    null.setInput(0, xf)
    xf.parm("scale").set(0.5)
    xf.parm("ty").set(1.0)


def edit_insert2():
    """Two new nodes chained between the toy and blast1: a Color (red) then a Transform (ry 45)."""
    g = hou.node(EDITED)
    toy, blast = g.node("testgeometry_rubbertoy1"), g.node("blast1")
    col = g.createNode("color")
    col.setInput(0, toy)
    col.parmTuple("color").set((1.0, 0.0, 0.0))
    xf = g.createNode("xform")
    xf.setInput(0, col)
    xf.parm("ry").set(45.0)
    blast.setInput(0, xf)
    g.layoutChildren()


def edit_params():
    """Parameters on three nodes at once: the toy (move, turn, scale, menu), blast1 (group, negate), null1."""
    g = hou.node(EDITED)
    toy, blast, null = g.node("testgeometry_rubbertoy1"), g.node("blast1"), g.node("null1")
    toy.parm("ty").set(0.5)
    toy.parm("ry").set(90.0)
    toy.parm("uniformscale").set(2.0)
    toy.parm("difficulty").set(1)
    blast.parm("group").set("0-100")
    blast.parm("negate").set(1)
    null.parm("cacheinput").set(1)


def edit_params_expr():
    """Same, but the toy's ry is an expression and blast1's group a channel reference."""
    g = hou.node(EDITED)
    toy, blast = g.node("testgeometry_rubbertoy1"), g.node("blast1")
    toy.parm("ty").set(0.5)
    toy.parm("ry").setExpression("$F * 10")
    blast.parm("group").set("0-`ch(\"../testgeometry_rubbertoy1/ty\")*100`")


def toy_values(geo):
    t = hou.node(geo).node("testgeometry_rubbertoy1")
    return None if t is None else (round(t.parm("ty").eval(), 4), round(t.parm("ry").eval(), 4))


def prep_relative():
    """Give every toy its own ty / ry first, so a relative change is visible."""
    for i, g in enumerate(n for n in hou.node("/obj").children() if n.type().name() == "geo"):
        t = g.node("testgeometry_rubbertoy1")
        if t is not None:
            t.parm("ty").set(round(0.1 * i, 4))
            t.parm("ry").set(15.0 * i)


def edit_relative():
    """ty + 0.5 and ry + 90 on the edited toy."""
    t = hou.node(EDITED).node("testgeometry_rubbertoy1")
    t.parm("ty").set(t.parm("ty").eval() + 0.5)
    t.parm("ry").set(t.parm("ry").eval() + 90.0)


def edit_skip():
    g = hou.node(EDITED)
    toy, blast, null = g.node("testgeometry_rubbertoy1"), g.node("blast1"), g.node("null1")
    null.setInput(0, toy)
    blast.bypass(True)
    toy.setTemplateFlag(True)
    null.setRenderFlag(True)


def main():
    scene, scenario = sys.argv[1], sys.argv[2]
    shot = sys.argv[sys.argv.index("--shot") + 1] if "--shot" in sys.argv else None
    tmp = tempfile.mkdtemp(prefix="macro_scene_")
    hip = os.path.join(tmp, os.path.basename(scene)).replace("\\", "/")
    shutil.copy(scene, hip)
    hou.hipFile.load(hip, suppress_save_prompt=True, ignore_load_warnings=True)
    print("scene copy:", hip)
    geos = [n.path() for n in hou.node("/obj").children() if n.type().name() == "geo"]
    if scenario == "relative":
        prep_relative()
    before = {g: (structure(g), cooked(g)) for g in geos}
    start = {g: toy_values(g) for g in geos}

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])  # noqa: F841
    w = panel.MacroPanel(None)
    w.show()
    w.relative_box.setChecked(scenario == "relative")
    if scenario == "replay":
        rec = sys.argv[sys.argv.index("--recording") + 1]
        os.makedirs(panel.recordings_dir(), exist_ok=True)
        shutil.copy(rec, panel.recordings_dir())
        w.refresh()
    else:
        w.record_btn.click()
        {"swap": edit_swap, "skip": edit_skip, "insert": edit_insert, "insert2": edit_insert2,
         "params": edit_params, "params_expr": edit_params_expr, "relative": edit_relative}[scenario]()
        w.stop_btn.click()
    t0 = time.time()
    w.run_btn.click()
    print("Run took %.2f s" % (time.time() - t0))
    print("----- panel log -----")
    print(w.log_box.toPlainText())
    print("----- status:", w.status.text())
    if shot:
        w.grab().save(shot)

    if scenario == "relative":
        print("----- every GEO: toy (ty, ry) before -> after -----")
        for g in geos:
            print("  %-32s %s -> %s" % (g.rsplit("/", 1)[-1], start[g], toy_values(g)))
        w.close()
        return
    target = next((g for g in geos if structure(g) != before[g][0]), None) if scenario == "replay" else EDITED
    ref = (structure(target), cooked(target)) if target else None
    print("----- every GEO vs the edited one (%s) -----" % target)
    for g in geos:
        s, c = structure(g), cooked(g)
        changed = (s, c) != before[g]
        same = ref is not None and (s, c) == ref
        print("  %-32s %-10s %s  cooked %s" % (g.rsplit("/", 1)[-1], "changed" if changed else "unchanged",
                                                 "== edited" if same else "!= edited", c))
    w.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
