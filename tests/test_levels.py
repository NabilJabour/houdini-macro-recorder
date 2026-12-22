"""Every network level, through the panel window (offscreen): record an edit, drop
targets, Run. OBJ nodes, OBJ subnets, nested networks, SOP edits below an OBJ
subnet, new nodes with contents, subnet inputs, /mat, /out, LOPs.

    hython tests/test_levels.py [name filter]
"""

import os
import sys
import tempfile
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import hou  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_test_scene import scene_ext  # noqa: E402

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PKG)
from ui import panel  # noqa: E402
from PySide6 import QtCore, QtWidgets  # noqa: E402

EXT = scene_ext()
FAILS = []
CASES = []
TMP = tempfile.mkdtemp(prefix="macro_levels_")
W = None


def case(fn):
    CASES.append(fn)
    return fn


def check(ok, what):
    print("  %s %s" % ("ok  " if ok else "FAIL", what))
    if not ok:
        FAILS.append(what)


def N(path):
    return hou.node(path)


def play(edit, *drops):
    """Record `edit`, drop the nodes on the panel, Run. Returns the log text."""
    W.log_box.clear()
    if panel.session.is_recording():
        panel.session.cancel()
    W.record_btn.click()
    edit()
    W.stop_btn.click()
    mime = QtCore.QMimeData()
    mime.setData(panel.NODE_MIME, QtCore.QByteArray("\t".join(drops).encode()))
    W.tree.dropped.emit(panel.dropped_paths(mime))
    W.run_btn.click()
    return W.log_box.toPlainText()


def on_input(node):
    """Number of the subnet input wired into input 0 of a node (first: 0), or None."""
    c = next((c for c in node.inputConnections() if c.inputIndex() == 0), None)
    ind = c.subnetIndirectInput() if c else None
    return ind.number() if ind is not None else None


def rows():
    return {W.tree.topLevelItem(i).data(0, QtCore.Qt.UserRole): W.tree.topLevelItem(i).text(1)
            for i in range(W.tree.topLevelItemCount())}


def subnets(n=4):
    """/obj/sub1..n: ctrl (null) -> body (geo: box > color > OUT), hat (geo), cam."""
    for i in range(1, n + 1):
        s = N("/obj").createNode("subnet", "sub%d" % i)
        ctrl = s.createNode("null", "ctrl")
        ctrl.setInput(0, s.indirectInputs()[0])
        for name in ("body", "hat"):
            g = s.createNode("geo", name)
            g.setInput(0, ctrl)
            box = g.createNode("box")
            col = g.createNode("color")
            col.setInput(0, box)
            out = g.createNode("null", "OUT")
            out.setInput(0, col)
            out.setDisplayFlag(True)
        s.createNode("cam", "cam")


@case
def subnet_own_parm():
    subnets()
    log = play(lambda: N("/obj/sub1").parm("tx").set(5), "/obj/sub2", "/obj/sub3")
    check([N("/obj/sub%d" % i).evalParm("tx") for i in (1, 2, 3, 4)] == [5, 5, 5, 0], "sub2, sub3 moved, sub4 not")
    check(list(rows()) == ["/obj/sub2", "/obj/sub3"], "one row per dropped subnet: %s" % rows())
    return log


@case
def parm_inside_subnet():
    subnets()
    log = play(lambda: N("/obj/sub1/body").parm("ty").set(2), "/obj/sub2", "/obj/sub3")
    check([N("/obj/sub%d/body" % i).evalParm("ty") for i in (1, 2, 3, 4)] == [2, 2, 2, 0], "body moved in sub2, sub3")
    check([N("/obj/sub%d/hat" % i).evalParm("ty") for i in (1, 2, 3)] == [0, 0, 0], "hat, its sibling geo, left alone")
    return log


@case
def parm_inside_subnet_other_names():
    subnets(3)
    N("/obj/sub2/body").setName("torso")
    N("/obj/sub2/hat").destroy()
    log = play(lambda: N("/obj/sub1/body").parm("ty").set(2), "/obj/sub2", "/obj/sub3/hat")
    check(N("/obj/sub2/torso").evalParm("ty") == 2, "the only geo of sub2, whatever its name")
    check(N("/obj/sub3/hat").evalParm("ty") == 2 and N("/obj/sub3/body").evalParm("ty") == 0,
          "an object dropped from inside sub3: that object only")
    return log


@case
def obj_nodes():
    for i in range(1, 5):
        N("/obj").createNode("geo", "geo%d" % i)
    N("/obj").createNode("cam", "cam1")
    N("/obj").createNode("subnet", "sub1")
    log = play(lambda: N("/obj/geo1").parm("ty").set(3), "/obj/geo2", "/obj/cam1", "/obj/sub1")
    check([N("/obj/geo%d" % i).evalParm("ty") for i in (1, 2, 3, 4)] == [3, 3, 0, 0], "only the dropped geo2")
    check(N("/obj/cam1").evalParm("ty") == 3 and N("/obj/sub1").evalParm("ty") == 3,
          "a camera and a subnet have a ty too: moved")
    return log


@case
def insert_null_inside_subnet():
    subnets()

    def edit():
        s = N("/obj/sub1")
        n = s.createNode("null", "offset")
        n.setInput(0, s.node("ctrl"))
        s.node("body").setInput(0, n)
        n.parm("tz").set(1.5)
    log = play(edit, "/obj/sub2", "/obj/sub3")
    for i in (2, 3):
        up = N("/obj/sub%d/body" % i).inputs()[0]
        check(up.name() == "offset" and up.evalParm("tz") == 1.5 and up.inputs()[0].name() == "ctrl",
              "sub%d: ctrl > offset > body" % i)
        check(N("/obj/sub%d/hat" % i).inputs()[0].name() == "ctrl", "sub%d: hat still under ctrl" % i)
    check(len(N("/obj/sub4").children()) == 4, "sub4 left alone")
    W.run_btn.click()
    check(len(N("/obj/sub2").children()) == 5, "a second Run adds nothing")
    return log


@case
def insert_after_subnet_input():
    subnets(3)
    for i in (1, 2):  # wired from outside: Houdini then reports the outer node as the inner source
        N("/obj/sub%d" % i).setInput(0, N("/obj").createNode("null", "world%d" % i))

    def edit():
        s = N("/obj/sub1")
        n = s.createNode("null", "root")
        n.setInput(0, s.indirectInputs()[0])
        s.node("ctrl").setInput(0, n)
    log = play(edit, "/obj/sub2")
    up = N("/obj/sub2/ctrl").inputs()
    check(bool(up) and up[0] is not None and up[0].name() == "root", "sub2: root > ctrl")
    root = N("/obj/sub2/root")
    check(root is not None and root.inputConnections() and
          on_input(root) == 0, "root is wired to the first subnet input")
    return log


@case
def parent_under_new_null():
    for i in range(1, 5):
        N("/obj").createNode("geo", "geo%d" % i)

    def edit():
        n = N("/obj").createNode("null", "ctrl")
        N("/obj/geo1").setInput(0, n)
    log = play(edit, "/obj/geo2", "/obj/geo3")
    ups = [N("/obj/geo%d" % i).inputs() for i in (2, 3, 4)]
    check(all(u and u[0].type().name() == "null" for u in ups[:2]) and not ups[2], "geo2, geo3 get their own null")
    check(ups[0] and ups[1] and ups[0][0] != ups[1][0], "not the same one")
    return log


@case
def sop_edit_drop_subnet():
    subnets()

    def edit():
        g = N("/obj/sub1/body")
        m = g.createNode("mountain::2.0")
        m.setInput(0, g.node("color1"))
        g.node("OUT").setInput(0, m)
    log = play(edit, "/obj/sub2", "/obj/sub3")
    t = [N("/obj/sub%d/%s/OUT" % (i, n)).inputs()[0].type().nameComponents()[2] for i in (2, 3, 4) for n in ("body", "hat")]
    check(t == ["mountain", "color", "mountain", "color", "color", "color"], "body of sub2, sub3 only: %s" % t)
    return log


@case
def new_geo_with_contents():
    subnets(3)

    def edit():
        g = N("/obj/sub1").createNode("geo", "shoes")
        b = g.createNode("box", "sole")
        b.parm("sizex").set(0.3)
        x = g.createNode("xform", "xform1")
        x.setInput(0, b)
        x.parm("ty").setExpression("$F*2")
        x.setDisplayFlag(True)
        g.parm("tx").set(4)
    log = play(edit, "/obj/sub2", "/obj/sub1")
    g = N("/obj/sub2/shoes")
    check(g is not None and g.evalParm("tx") == 4, "sub2 gets the new geo")
    check(g is not None and sorted(c.name() for c in g.children()) == ["sole", "xform1"] and
          abs(g.node("sole").evalParm("sizex") - 0.3) < 1e-6 and g.node("xform1").parm("ty").expression() == "$F*2",
          "with the nodes, values and expressions inside it")
    check(len([c for c in N("/obj/sub1").children() if c.name().startswith("shoes")]) == 1, "sub1 not twice")
    W.run_btn.click()
    check(len(N("/obj/sub2").children()) == 5, "a second Run adds nothing: %s" % [c.name() for c in N("/obj/sub2").children()])
    return log


@case
def new_parented_cam_in_subnet():
    subnets(3)

    def edit():
        c = N("/obj/sub1").createNode("cam", "closeup")
        c.setInput(0, N("/obj/sub1/ctrl"))
        c.parm("focal").set(85)
    log = play(edit, "/obj/sub2")
    c = N("/obj/sub2/closeup")
    check(c is not None and c.evalParm("focal") == 85 and c.inputs()[0].name() == "ctrl", "camera under ctrl")
    check(all(N("/obj/sub2/" + n).inputs()[0].name() == "ctrl" for n in ("body", "hat")),
          "body and hat still under ctrl, not under the camera")
    return log


@case
def null_over_two():
    subnets(3)

    def edit():
        s = N("/obj/sub1")
        n = s.createNode("null", "offset")
        n.setInput(0, s.node("ctrl"))
        s.node("body").setInput(0, n)
        s.node("hat").setInput(0, n)
    log = play(edit, "/obj/sub2")
    ups = [N("/obj/sub2/" + n).inputs()[0] for n in ("body", "hat")]
    check(ups[0] == ups[1] and ups[0].name() == "offset" and ups[0].inputs()[0].name() == "ctrl",
          "one new null between ctrl and both geos")
    return log


@case
def unparent():
    subnets(3)
    log = play(lambda: N("/obj/sub1/hat").setInput(0, None), "/obj/sub2")
    check(not N("/obj/sub2/hat").inputConnections(), "hat unparented in sub2")
    check(bool(N("/obj/sub2/body").inputConnections()) and bool(N("/obj/sub3/hat").inputConnections()), "nothing else")
    return log


@case
def flags_delete_default():
    subnets(3)
    for i in (1, 2, 3):
        N("/obj/sub%d/hat" % i).parm("tx").set(7)

    def edit():
        s = N("/obj/sub1")
        s.node("body").setDisplayFlag(False)
        s.node("hat").parm("tx").revertToDefaults()
    log = play(edit, "/obj/sub2")
    check(not N("/obj/sub2/body").isDisplayFlagSet() and N("/obj/sub2/hat").isDisplayFlagSet(), "body hidden in sub2")
    check(N("/obj/sub2/hat").evalParm("tx") == 0 and N("/obj/sub3/hat").evalParm("tx") == 7, "hat.tx back to default")
    play(lambda: N("/obj/sub1/cam").destroy(), "/obj/sub2")
    check(N("/obj/sub2/cam") is None and N("/obj/sub3/cam") is not None, "camera deleted in sub2")
    return log


@case
def obj_and_sop_together():
    subnets()

    def edit():
        N("/obj/sub1").parm("tx").set(9)
        N("/obj/sub1/body").parm("ty").set(2)
        N("/obj/sub1/body/box1").parm("sizex").set(0.5)
    log = play(edit, "/obj/sub2", "/obj/sub3")
    got = [(N("/obj/sub%d" % i).evalParm("tx"), N("/obj/sub%d/body" % i).evalParm("ty"),
            N("/obj/sub%d/body/box1" % i).evalParm("sizex")) for i in (2, 3, 4)]
    check(got == [(9, 2, 0.5), (9, 2, 0.5), (0, 0, 1)], "three levels in one macro: %s" % got)
    check([N("/obj/sub2/hat").evalParm("ty"), N("/obj/sub2/hat/box1").evalParm("sizex")] == [0, 1], "hat left alone")
    hou.undos.performUndo()
    check(N("/obj/sub2").evalParm("tx") == 0 and N("/obj/sub3/body/box1").evalParm("sizex") == 1, "one undo for all")
    return log


@case
def nested_subnets():
    for i in (1, 2, 3):
        a = N("/obj").createNode("subnet", "char%d" % i)
        b = a.createNode("subnet", "arm")
        b.createNode("geo", "hand")
    log = play(lambda: N("/obj/char1/arm/hand").parm("rx").set(30), "/obj/char2", "/obj/char3/arm")
    check([N("/obj/char%d/arm/hand" % i).evalParm("rx") for i in (2, 3)] == [30, 30],
          "dropped two levels up, and one level up")
    check(N("/obj/char2/arm").evalParm("rx") == 0, "the arm subnet itself not rotated")
    return log


@case
def sop_subnet_node_in_same_geo():
    g = N("/obj").createNode("geo", "geo1")
    for i in (1, 2, 3):
        b = g.createNode("box", "box%d" % i)
        x = g.createNode("xform", "xform%d" % i)
        x.setInput(0, b)
    log = play(lambda: N("/obj/geo1/xform1").parm("ty").set(4), "/obj/geo1/xform2")
    check([g.node("xform%d" % i).evalParm("ty") for i in (1, 2, 3)] == [4, 4, 0], "a node of the edited GEO: only it")
    return log


@case
def materials_and_rops():
    for i in (1, 2, 3):
        N("/mat").createNode("principledshader::2.0", "m%d" % i)
        N("/out").createNode("geometry", "rop%d" % i)
    play(lambda: N("/mat/m1").parm("rough").set(0.9), "/mat/m2")
    check([round(N("/mat/m%d" % i).evalParm("rough"), 3) for i in (1, 2, 3)][1] == 0.9 and
          N("/mat/m3").evalParm("rough") != 0.9, "/mat: the dropped shader only")
    log = play(lambda: N("/out/rop1").parm("trange").set(1), "/out/rop3")
    check([N("/out/rop%d" % i).evalParm("trange") for i in (1, 2, 3)] == [1, 0, 1], "/out: the dropped ROP only")
    return log


@case
def lop_and_dop():
    for kind, a in (("lopnet", "sphere"), ("dopnet", "gravity"), ("matnet", "principledshader::2.0"),
                    ("ropnet", "geometry"), ("chopnet", "wave"), ("topnet", "genericgenerator"), ("copnet", "fractalnoise")):
        for i in (1, 2, 3):
            net = N("/obj").createNode(kind, "%s_%d" % (kind, i))
            net.createNode(a, "thing")

        def edit():
            net = N("/obj/%s_1" % kind)
            n = net.createNode("null") if kind != "matnet" else net.createNode("principledshader::2.0", "new")
            if kind != "matnet":
                n.setInput(0, net.node("thing"))
        try:
            log = play(edit, "/obj/%s_2" % kind)
        except hou.Error as e:
            check(False, "%s: %s" % (kind, e))
            continue
        c = [len(N("/obj/%s_%d" % (kind, i)).children()) for i in (1, 2, 3)]
        check(c[1] == c[0] and c[2] == c[0] - 1, "%s: %s %s" % (kind, c, "" if c[1] == c[0] else log[-300:]))
        for i in (1, 2, 3):
            N("/obj/%s_%d" % (kind, i)).destroy()


@case
def holder_of_geos():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i) if i == 1 else None
        if g is None:
            h = N("/obj/holder") or N("/obj").createNode("subnet", "holder")
            g = h.createNode("geo", "asset%d" % i)
        c = g.createNode("color")
        c.setInput(0, g.createNode("box"))
        c.setDisplayFlag(True)

    def edit():
        g = N("/obj/geo1")
        m = g.createNode("mountain::2.0")
        m.setInput(0, g.node("color1"))
        m.setDisplayFlag(True)
    log = play(edit, "/obj/holder")
    check([N("/obj/holder/asset%d" % i).displayNode().type().nameComponents()[2] for i in (2, 3)] == ["mountain"] * 2,
          "a dropped subnet stands for the GEOs inside it")
    check(list(rows()) == ["/obj/holder"], "one row: %s" % rows())
    W.run_btn.click()
    check(len(N("/obj/holder/asset2").children()) == 3, "a second Run adds nothing")
    hou.undos.performUndo()
    check(len(N("/obj/holder/asset2").children()) == 2 and len(N("/obj/holder/asset3").children()) == 2, "one undo")
    return log


@case
def holder_of_subnets():
    subnets(1)
    h = N("/obj").createNode("subnet", "holder")
    for i in (2, 3):
        s = h.createNode("subnet", "sub%d" % i)
        for n in ("body", "hat"):
            s.createNode("geo", n)
    log = play(lambda: N("/obj/sub1/body").parm("ty").set(2), "/obj/holder")
    check([N("/obj/holder/sub%d/%s" % (i, n)).evalParm("ty") for i in (2, 3) for n in ("body", "hat")] == [2, 0, 2, 0],
          "the subnets inside the dropped one, body only")
    return log


@case
def dropped_twice():
    subnets(2)
    W.relative_box.setChecked(True)
    try:
        log = play(lambda: N("/obj/sub1/body").parm("ty").set(2), "/obj/sub2", "/obj/sub2/body")
        check(N("/obj/sub2/body").evalParm("ty") == 2, "a subnet and its object dropped together: changed once, %s"
              % N("/obj/sub2/body").evalParm("ty"))
    finally:
        W.relative_box.setChecked(False)
    return log


@case
def relative_objects():
    for i in (1, 2, 3):
        N("/obj").createNode("geo", "geo%d" % i).parm("ty").set(i)
    N("/obj/geo3").parm("ty").setExpression("$F")
    W.relative_box.setChecked(True)
    try:
        log = play(lambda: N("/obj/geo1").parm("ty").set(1.5), "/obj/geo2", "/obj/geo3")
        check(N("/obj/geo2").evalParm("ty") == 2.5 and N("/obj/geo3").evalParm("ty") == hou.frame() + 0.5, "ty + 0.5")
        W.run_btn.click()
        check(N("/obj/geo2").evalParm("ty") == 2.5, "a second Run does not add again")
    finally:
        W.relative_box.setChecked(False)
    return log


@case
def swap_object():
    subnets(3)
    for i in (1, 2, 3):
        N("/obj/sub%d/ctrl" % i).parm("tx").set(i)

    def edit():
        s = N("/obj/sub1")
        n = s.createNode("cam", "pivot")
        n.setInput(0, s.indirectInputs()[0])
        n.parm("tx").set(1)
        for k in ("body", "hat"):
            s.node(k).setInput(0, n)
        s.node("ctrl").destroy()
    log = play(edit, "/obj/sub2")
    ups = [N("/obj/sub2/" + k).inputs()[0] for k in ("body", "hat")]
    check(N("/obj/sub2/ctrl") is None and ups[0] == ups[1] and ups[0].type().name() == "cam", "null swapped for a camera")
    check(ups[0].evalParm("tx") == 2, "it keeps sub2's own tx: %s" % ups[0].evalParm("tx"))
    return log


@case
def paths_between_objects():
    subnets(3)
    N("/obj").createNode("null", "master")

    def edit():
        s = N("/obj/sub1")
        s.node("cam").parm("tx").setExpression('ch("../body/tx") + ch("/obj/sub1/hat/ty") + ch("/obj/master/tx")')
        m = s.node("hat").createNode("object_merge", "get")
        m.parm("objpath1").set("/obj/sub1/body/OUT")
    log = play(edit, "/obj/sub2")
    e = N("/obj/sub2/cam").parm("tx").expression()
    check(e == 'ch("../body/tx") + ch("/obj/sub2/hat/ty") + ch("/obj/master/tx")', "own nodes, shared master: %s" % e)
    m = N("/obj/sub2/hat/get")
    check(m is not None and m.evalParm("objpath1") == "/obj/sub2/body/OUT", "object merge points into sub2")
    return log


@case
def multiparm_ramp_keyframes():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i)
        c = g.createNode("color")
        c.setInput(0, g.createNode("box"))

    def edit():
        c = N("/obj/geo1/color1")
        c.parm("colortype").set(3)
        c.parm("ramp").set(hou.Ramp([hou.rampBasis.Linear] * 3, [0, 0.4, 1], [(1, 0, 0), (0, 1, 0), (0, 0, 1)]))
        g = N("/obj/geo1").createNode("groupexpression")
        g.setInput(0, c)
        g.parm("expressions").set(2)
        g.parm("groupname2").set("top")
        g.parm("snippet2").set("@P.y > 0")
    log = play(edit, "/obj/geo2")
    r = N("/obj/geo2/color1").parm("ramp").eval()
    check(len(r.keys()) == 3 and abs(r.keys()[1] - 0.4) < 1e-5, "ramp copied")
    g = N("/obj/geo2/groupexpression1")
    check(g is not None and g.evalParm("expressions") == 2 and g.evalParm("groupname2") == "top", "multiparm entries copied")

    def keys():
        for f in (1, 24):
            k = hou.Keyframe(f)
            k.setFrame(f)
            N("/obj/geo1").parm("ty").setKeyframe(k)
    log2 = play(keys, "/obj/geo2")
    check("No rule: keyframes" in log2 and not N("/obj/geo2").parm("ty").keyframes(), "keyframes refused, with the reason")
    return log


@case
def sop_wire_removed():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i)
        c = g.createNode("color")
        c.setInput(0, g.createNode("box"))
    log = play(lambda: N("/obj/geo1/color1").setInput(0, None), "/obj/geo2/box1")
    check(not N("/obj/geo2/color1").inputs() and N("/obj/geo3/color1").inputs(), "wire removed in geo2 only")
    return log


@case
def delete_twice():
    subnets(2)
    N("/obj/sub2").createNode("cam", "cam_b")
    log = play(lambda: N("/obj/sub1/cam").destroy(), "/obj/sub2")
    check(N("/obj/sub2/cam") is None and N("/obj/sub2/cam_b") is not None, "cam deleted")
    W.run_btn.click()
    check(N("/obj/sub2/cam_b") is not None, "a second Run does not take the other camera")
    return log


@case
def undo_then_run_again():
    subnets(2)
    log = play(lambda: N("/obj/sub1").createNode("geo", "extra"), "/obj/sub2")
    check(N("/obj/sub2/extra") is not None, "added")
    hou.undos.performUndo()
    check(N("/obj/sub2/extra") is None, "undone")
    W.run_btn.click()
    check(N("/obj/sub2/extra") is not None, "Run works again after an undo")
    return log


@case
def refused():
    subnets(2)
    N("/obj/sub2/body").setName("a")
    N("/obj/sub2/hat").setName("b")
    log = play(lambda: N("/obj/sub1/body").parm("ty").set(2), "/obj/sub2", "/obj")
    check([N("/obj/sub2/a").evalParm("ty"), N("/obj/sub2/b").evalParm("ty")] == [0, 0] and "several geo nodes" in log,
          "two geos could be body: left alone, said why")
    check(list(rows()) == ["/obj/sub2"], "/obj itself refused as a target")

    def two():
        N("/obj/sub1").parm("tx").set(1)
        N("/obj/sub2").parm("tx").set(3)
    s3 = N("/obj").createNode("subnet", "sub3")
    log2 = play(two, "/obj/sub3")
    check("No rule: the recording edits several nodes of /obj" in log2 and s3.evalParm("tx") == 0,
          "edits on two objects of /obj: refused with the reason")
    log3 = play(lambda: N("/obj").createNode("geo", "alone"), "/obj/sub3")
    check("not wired to anything" in log3, "a lone new object in /obj: refused with the reason")
    return log + log2 + log3


@case
def saved_macro_other_scene():
    subnets(2)
    play(lambda: N("/obj/sub1").createNode("cam", "wide"), "/obj/sub2")
    rec = panel.latest_recording()
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.save(os.path.join(TMP, "other" + EXT).replace("\\", "/"))
    subnets(2)
    panel.run(rec, log=lambda *_: None, targets=["/obj/sub1", "/obj/sub2"])
    check([N("/obj/sub%d/wide" % i) is not None for i in (1, 2)] == [True, True],
          "in another scene, sub1 gets it too")


@case
def nested_sop_subnets():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i)
        s = g.createNode("subnet", "build")
        s.createNode("box", "box1")
        s.createNode("sphere", "sphere1")
    log = play(lambda: N("/obj/geo1/build/box1").parm("sizex").set(3), "/obj/geo2", "/obj/geo3/build")
    check([N("/obj/geo%d/build/box1" % i).evalParm("sizex") for i in (2, 3)] == [3, 3],
          "a SOP subnet, dropped as itself or as its GEO")
    return log


@case
def new_sop_subnet_with_contents():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i)
        c = g.createNode("color")
        c.setInput(0, g.createNode("box"))
        c.setDisplayFlag(True)

    def edit():
        g = N("/obj/geo1")
        s = g.createNode("subnet", "fx")
        s.setInput(0, g.node("color1"))
        m = s.createNode("mountain::2.0")
        m.setInput(0, s.indirectInputs()[0])
        m.setDisplayFlag(True)
        s.setDisplayFlag(True)
    log = play(edit, "/obj/geo2")
    s = N("/obj/geo2/fx")
    check(s is not None and s.isDisplayFlagSet() and s.inputs()[0].name() == "color1" and
          s.displayNode().type().nameComponents()[2] == "mountain" and
          on_input(s.displayNode()) == 0, "subnet, contents, inner wire, flag")
    check(s is not None and len(s.geometry().points()) == len(N("/obj/geo1/fx").geometry().points()), "it cooks the same")
    return log


@case
def swap_first_node_of_wired_sop_subnet():
    for i in (1, 2, 3):
        g = N("/obj").createNode("geo", "geo%d" % i)
        s = g.createNode("subnet", "build")
        s.setInput(0, g.createNode("box"))
        a = s.createNode("color", "first")
        a.setInput(0, s.indirectInputs()[0])
        b = s.createNode("null", "end")
        b.setInput(0, a)

    def edit():
        s = N("/obj/geo1/build")
        n = s.createNode("normal")
        n.setInput(0, s.indirectInputs()[0])
        s.node("end").setInput(0, n)
        s.node("first").destroy()
    log = play(edit, "/obj/geo2/build", "/obj/geo3")
    for i in (2, 3):
        up = N("/obj/geo%d/build/end" % i).inputs()[0]
        check(up is not None and up.type().name() == "normal" and up.inputConnections() and
              on_input(up) == 0, "geo%d: swapped, still on the subnet input" % i)
    return log


@case
def target_that_cannot_hold_it():
    subnets(2)
    N("/obj").createNode("null", "plain")  # holds SOPs, not objects
    n = len(N("/obj/plain").children())
    log = play(lambda: N("/obj/sub1").createNode("cam", "wide"), "/obj/plain", "/obj/sub2")
    check(len(N("/obj/plain").children()) == n and N("/obj/sub2/wide") is not None, "nothing added where it cannot go")
    return log


@case
def stage_nodes():
    st = N("/stage")
    for i in (1, 2, 3):
        st.createNode("sphere", "s%d" % i)
    log = play(lambda: N("/stage/s1").parm("radius").set(4), "/stage/s2")
    check([N("/stage/s%d" % i).evalParm("radius") for i in (2, 3)] == [4, 1], "/stage: the dropped LOP only")
    return log


def main():
    global W
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    W = panel.MacroPanel(None)
    W.show()
    pick = sys.argv[1] if len(sys.argv) > 1 else ""
    for fn in CASES:
        if pick not in fn.__name__:
            continue
        print(fn.__name__)
        hou.hipFile.clear(suppress_save_prompt=True)
        hou.hipFile.save(os.path.join(TMP, fn.__name__ + EXT).replace("\\", "/"))
        n, log = len(FAILS), None
        try:
            log = fn()
        except Exception:
            check(False, "%s raised\n%s" % (fn.__name__, traceback.format_exc()))
            log = W.log_box.toPlainText()
        if len(FAILS) > n and log:
            print("    | " + "\n    | ".join(log.strip().splitlines()[-9:]))
    hou.hipFile.clear(suppress_save_prompt=True)
    print("\n%s" % ("all checks passed" if not FAILS else "%d check(s) FAILED" % len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
